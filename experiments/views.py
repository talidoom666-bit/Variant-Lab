import csv
import os
from collections import defaultdict
from math import ceil

from django.db import connection, transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_http_methods, require_POST

from .analysis import (
    BINARY, KINDS, ROLES, Snapshot, allocation, infer_decisions,
    observations, sample_size, score_metric, trend_data,
)
from .forms import ExperimentForm, MetricForm, PlanForm
from .models import Experiment
from .sources import FIELDS, as_datetime, csv_rows, limited_text, postgres_rows, replace_snapshot

TABS = [("summary", "Сводка"), ("funnel", "Воронка"), ("trends", "Динамика"), ("retention", "Удержание"),
        ("segments", "Сегменты"), ("quality", "Диагностика")]
DECISIONS = {"launch": "Внедрить", "keep": "Оставить контроль", "repeat": "Повторить", "inconclusive": "Без решения"}
DIAGNOSTICS = [
    ("overlap", "Пользователи в нескольких группах", "Исключены из расчётов. Итоговый вывод заблокирован."),
    ("unknown_variant", "Пользователи в неизвестной группе", "Сверьте список вариантов с источником. Итоговый вывод заблокирован."),
    ("event_conflict", "Один ID с разным содержимым", "Обе версии исключены. Итоговый вывод заблокирован."),
    ("duplicate_events", "Повторные строки событий", "Точные дубли учитываются один раз."),
    ("duplicate_assignments", "Повторные попадания в тот же вариант", "Используется первое попадание."),
    ("before_exposure", "События до попадания в тест", "Не учитываются в метриках."),
    ("unassigned_events", "События без группы", "Не учитываются в метриках. Проверьте полноту выгрузки."),
    ("future_rows", "Строки после границы данных", "Эти строки не участвуют в расчёте."),
]
PRESET_LABELS = [
    ("conversion", "Конверсия", "purchase"), ("count", "Частота действия", "purchase"),
    ("sum", "Выручка на пользователя", "purchase"), ("ratio", "Средний чек", "purchase"),
    ("funnel", "Воронка оплаты", "product_view, add_to_cart, begin_checkout, purchase"),
    ("retention", "Удержание D1", "return_visit"), ("retention", "Удержание D7", "return_visit"),
]


def index(request):
    experiments = Experiment.objects.order_by("-created", "-id")
    tab = request.GET.get("show", "")
    if tab == "demo":
        experiments = experiments.filter(demo_key__isnull=False)
    if tab == "own":
        experiments = experiments.filter(demo_key__isnull=True)
    query = request.GET.get("q", "").strip()[:100]
    if query:
        experiments = experiments.filter(title__icontains=query)
    demo_ids = dict(Experiment.objects.filter(demo_key__in=("checkout", "srm", "guardrail")).values_list("demo_key", "id"))
    return render(request, "experiments/index.html", {
        "experiments": experiments, "q": query, "show": tab, "nav": "index", "demo_ids": demo_ids,
    })


def configure(request, pk=None):
    experiment = get_object_or_404(Experiment, pk=pk) if pk else None
    if experiment and experiment.demo_key:
        return redirect("report", pk)
    form = ExperimentForm(request.POST if request.method == "POST" else None, instance=experiment)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        return redirect("report" if pk else "metrics", saved.pk)
    return render(request, "experiments/configure.html", {"form": form, "experiment": experiment, "nav": "index"})


def planning(request):
    form = PlanForm(request.POST if request.method == "POST" else None)
    result, error = None, None
    if request.method == "POST" and form.is_valid():
        c = form.cleaned_data
        try:
            size = sample_size(c["baseline"] / 100, c["min_effect"] / 100, c["power"], variants=c["variants"])
            total = size * (c["variants"] + 1)
            enrollment = ceil(total / c["daily_users"])
            result = {"size": size, "total": total, "enrollment": enrollment, "days": enrollment + ceil(c["window"] / 24)}
        except ValueError as exc:
            error = str(exc)
    return render(request, "experiments/planning.html", {"form": form, "result": result, "error": error, "nav": "planning"})


def guide(request):
    return render(request, "experiments/guide.html", {"nav": "guide"})


def health(request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return HttpResponse("ok", content_type="text/plain")


def optional_date(raw):
    try:
        return parse_date(raw) if raw else None
    except ValueError:
        return None


def report_options(request, snapshot):
    available = {dim: sorted({getattr(row, dim) for row in snapshot.users.values() if getattr(row, dim)})
                 for dim in ("device", "channel")}
    options = {k: optional_date(request.GET.get(k)) for k in ("start", "end")}
    for dim, values in available.items():
        value = request.GET.get(dim, "")
        options[dim] = value if value in values else ""
    return options, available


def format_value(value, kind):
    if value is None:
        return "—"
    if kind in BINARY:
        return f"{100 * value:.2f}%"
    precision = 3 if kind == "count" else 2
    return f"{value:,.{precision}f}".replace(",", " ")


def format_delta(value, kind, unit=True):
    if value is None:
        return "—"
    if kind in BINARY:
        return f"{value * 100:+.2f}" + (" п.п." if unit else "")
    return f"{value:+.3f}" if kind == "count" else f"{value:+.2f}"


def scored_view(scores, selected_variants):
    items = []
    for score in sorted(scores, key=lambda x: ("primary", "guardrail", "secondary", "explore").index(x["metric"].role)):
        metric = score["metric"]
        for v in selected_variants[1:]:
            p = score["comparisons"][v]
            groups = [score["groups"][group] for group in (selected_variants[0], v)]
            items.append({
                "title": metric.title, "role": ROLES[metric.role], "kind": KINDS[metric.kind], "variant": v,
                "values": [format_value(group["mean"], metric.kind) for group in groups],
                "sizes": [group["n"] for group in groups], "effect": format_delta(p["delta"], metric.kind),
                "relative": "—" if p["relative"] is None else f"{p['relative']:+.1%}",
                "interval": "—" if p["low"] is None else f"{format_delta(p['low'], metric.kind, False)} … {format_delta(p['high'], metric.kind)}",
                "p": "—" if p["p"] is None else ("< 0,001" if p["p"] < 0.001 else f"{p['p']:.3f}"),
                "signal": ("positive" if (p["delta"] > 0) == (metric.direction == "higher") else "negative")
                if p["p"] is not None and p["p"] < 0.05 and p["low"] is not None and (p["low"] > 0 or p["high"] < 0) else "",
                "missing": sum(score["missing"].values()),
            })
    return items


def chart_funnel(score, variants):
    data = {}
    for variant in variants:
        n = score["groups"][variant]["n"]
        previous = n
        data[variant] = []
        for i in range(len(score["metric"].events)):
            count = score["progress"][variant][i]
            data[variant].append({
                "count": count, "percent": 100 * count / n if n else None,
                "transition": 100 * count / previous if previous else None,
            })
            previous = count
    return {"steps": score["metric"].events, "groups": data}


def retention_views(snapshot, cohort, scores, variants):
    result = []
    for score in scores:
        if score["metric"].kind != "retention":
            continue
        data = defaultdict(list)
        for group in variants:
            for day, y, d in score["samples"][group]:
                data[(day, group)].append(y)
        grid = []
        for day in sorted({row.at.date() for row in cohort.values()}, reverse=True)[:60]:
            cells = []
            for group in variants:
                values = data.get((day, group), [])
                rate = 100 * sum(values) / len(values) if values else None
                cells.append({"rate": rate, "n": len(values)})
            grid.append({"day": day, "cells": cells})
        result.append({"title": score["metric"].title, "grid": grid})
    return result


def segment_views(snapshot, cohort, experiment, score, variants, dimension):
    if not score:
        return []
    slices = defaultdict(dict)
    for subject, row in cohort.items():
        slices[getattr(row, dimension) or "Не указано"][subject] = row
    result = []
    metric = score["metric"]
    for title, subcohort in sorted(slices.items(), key=lambda item: (-len(item[1]), item[0]))[:30]:
        values = score_metric(snapshot, subcohort, experiment, metric)
        result.append({"title": title, "rows": scored_view([values], variants)})
    return result


def analysis_state(request, experiment):
    with transaction.atomic():
        experiment.refresh_from_db(from_queryset=Experiment.objects.select_for_update())
        snapshot = Snapshot(experiment)
    options, available = report_options(request, snapshot)
    cohort = snapshot.cohort(experiment, options)
    show = request.GET.getlist("variant")
    variants = [experiment.control] + [v for v in experiment.variants[1:] if not show or v in show]
    if len(variants) == 1:
        variants = experiment.variants
    return snapshot, cohort, options, available, variants


def report(request, pk):
    experiment = get_object_or_404(Experiment, pk=pk)
    snapshot, cohort, options, available, variants = analysis_state(request, experiment)
    metric_list = list(experiment.metrics.all())
    tab = request.GET.get("tab", "summary")
    if tab not in dict(TABS):
        tab = "summary"
    metric_id = request.GET.get("metric")
    selected = next((m for m in metric_list if str(m.pk) == metric_id), None)
    if tab == "funnel" and (not selected or selected.kind != "funnel"):
        selected = next((m for m in metric_list if m.kind == "funnel"), None)
    elif tab != "funnel" and selected is None:
        selected = next((m for m in metric_list if m.role == "primary"), metric_list[0] if metric_list else None)
    scores = [score_metric(snapshot, cohort, experiment, metric) for metric in metric_list]
    main_score = next((s for s in scores if s["metric"] == selected), None)
    allocations, srm = allocation(cohort, experiment)
    filtered = any(options.values())
    notices = infer_decisions(scores, snapshot, cohort, experiment, srm, filtered)
    notices = [notice for notice in notices if notice["variant"] in variants]
    query = request.GET.copy()
    query.pop("tab", None)
    export_query = query.urlencode()
    controls = [
        {"code": v, "selected": v in variants, "control": v == experiment.control,
         "color": ("#527DAA", "#449E91", "#C6A15B", "#9383B8")[i]}
        for i, v in enumerate(experiment.variants)
    ]
    ctx = {
        "nav": "index", "experiment": experiment, "tab": tab, "tabs": TABS, "controls": controls,
        "options": options, "available": available, "variants": variants, "selected": selected,
        "metrics": metric_list, "metrics_tab": ([m for m in metric_list if m.kind == "funnel"] if tab == "funnel" else metric_list),
        "allocations": allocations, "srm": srm, "srm_warning": srm is not None and srm < 0.01,
        "diagnostics": [{"name": title, "note": note, "count": snapshot.diagnostics[key]} for key, title, note in DIAGNOSTICS],
        "total": len(cohort), "notices": notices, "query": export_query, "filtered": filtered,
        "decision_label": DECISIONS.get(experiment.resolution), "decision_choices": DECISIONS.items(),
        "metric_rows": scored_view(scores, variants),
        "missing_event_names": sorted({e for metric in metric_list for e in metric.events if e not in snapshot.names}) if snapshot.through else [],
    }
    if tab == "trends":
        series = trend_data(main_score, cohort, variants, experiment.control) if main_score else None
        ctx["chart"] = {"data": series, "groups": [x for x in controls if x["selected"]],
                        "binary": selected and selected.kind in BINARY}
    if tab == "funnel" and main_score:
        funnel = chart_funnel(main_score, variants)
        ctx["funnel"] = [{"name": k, "groups": [
            {"code": g["code"], "color": g["color"], **funnel["groups"][g["code"]][i]} for g in controls if g["selected"]
        ]} for i, k in enumerate(funnel["steps"])]
    if tab == "retention":
        ctx["retention"] = retention_views(snapshot, cohort, scores, variants)
    if tab == "segments":
        dimension = "channel" if request.GET.get("dimension") == "channel" else "device"
        ctx.update(dimension=dimension, segments=segment_views(snapshot, cohort, experiment, main_score, variants, dimension))
    return render(request, "experiments/report.html", ctx)


def data(request, pk):
    experiment = get_object_or_404(Experiment, pk=pk)
    if experiment.demo_key:
        return redirect("report", pk)
    error = None
    mode = "postgres" if request.GET.get("mode") == "postgres" or request.POST.get("mode") == "postgres" else "csv"
    if request.method == "POST":
        try:
            through = as_datetime(request.POST.get("through"))
            if through > timezone.now():
                raise ValueError("Граница данных не может быть в будущем.")
            if experiment.data_through and not request.POST.get("replace"):
                raise ValueError("Подтвердите замену текущего снимка.")
            if mode == "csv":
                batch = {}
                for kind, (required, optional) in FIELDS.items():
                    mapping = {field: request.POST.get(f"{kind}_{field}") for field in required + optional}
                    batch[kind] = csv_rows(request.FILES.get(kind), kind, mapping)
                source = "Импорт CSV"
            else:
                key = limited_text(request.POST.get("source_key"), 120)
                source = f"PostgreSQL · {key}"[:120]
                batch = postgres_rows(key, through)
            replace_snapshot(experiment, batch["assignments"], batch["events"], through, source)
            return redirect("report", pk)
        except (ValueError, OverflowError) as exc:
            error = str(exc)
    return render(request, "experiments/data.html", {
        "experiment": experiment, "error": error, "mode": mode, "postgres_ready": bool(os.getenv("VARIANTLAB_SOURCE_DSN")),
        "through": request.POST.get("through") or timezone.now().strftime("%Y-%m-%dT%H:%M"),
        "key": request.POST.get("source_key", ""), "nav": "index",
    })


def metrics(request, pk):
    experiment = get_object_or_404(Experiment, pk=pk)
    if experiment.demo_key:
        return redirect("report", pk)
    form = MetricForm(request.POST if request.method == "POST" else None, experiment=experiment)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            locked = Experiment.objects.select_for_update().get(pk=pk)
            if locked.data_through and form.cleaned_data["role"] != "explore":
                form.add_error("role", "Данные уже загружены. Доступны только разведочные метрики.")
            else:
                metric = form.save(commit=False)
                metric.experiment = locked
                metric.events = form.cleaned_data["events"]
                metric.exploratory = bool(locked.data_through or metric.role == "explore")
                if metric.role == "primary" and locked.metrics.filter(role="primary").exists():
                    form.add_error("role", "Главную метрику уже выбрали.")
                else:
                    metric.save()
                    return redirect("metrics", pk)
    names = list(experiment.events.order_by("name").values_list("name", flat=True).distinct()[:100])
    return render(request, "experiments/metrics.html", {
        "experiment": experiment, "form": form, "metrics": experiment.metrics.all(),
        "presets": PRESET_LABELS, "names": names, "nav": "index",
    })


@require_POST
def decision(request, pk):
    experiment = get_object_or_404(Experiment, pk=pk)
    choice = request.POST.get("resolution", "")
    if not experiment.demo_key and (choice in DECISIONS or not choice):
        experiment.resolution = choice
        experiment.decision_note = request.POST.get("note", "")[:3000]
        experiment.save(update_fields=["resolution", "decision_note"])
    return redirect("report", pk)


def csv_text(value):
    value = str(value)
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) or value[:1] in ("\r", "\t", "\n") else value


@require_http_methods(["GET"])
def export(request, pk):
    experiment = get_object_or_404(Experiment, pk=pk)
    snapshot, cohort, _, _, variants = analysis_state(request, experiment)
    response = HttpResponse("\ufeff", content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="experiment-{pk}.csv"'
    writer = csv.writer(response)
    writer.writerow(["metric", "kind", "role", "control", "variant", "control_n", "variant_n", "control_value", "variant_value",
                     "absolute_delta", "relative_delta", "ci_low", "ci_high", "p_adjusted", "data_through_utc"])
    for metric in experiment.metrics.all():
        values = score_metric(snapshot, cohort, experiment, metric)
        base = values["groups"][experiment.control]
        for v in variants[1:]:
            group, p = values["groups"][v], values["comparisons"][v]
            writer.writerow([csv_text(metric.title), metric.kind, metric.role, csv_text(experiment.control), csv_text(v),
                base["n"], group["n"], base["mean"], group["mean"], p["delta"], p["relative"], p["low"], p["high"], p["p"],
                experiment.data_through.isoformat() if experiment.data_through else ""])
    return response
