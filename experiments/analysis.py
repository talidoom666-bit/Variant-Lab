from collections import Counter, defaultdict
from datetime import timedelta
from math import ceil, sqrt

import numpy as np
from scipy import stats

BINARY = {"conversion", "retention", "funnel"}
KINDS = {
    "conversion": "Конверсия", "count": "События на пользователя",
    "sum": "Сумма на пользователя", "ratio": "Среднее значение события",
    "retention": "Удержание", "funnel": "Воронка",
}
ROLES = {"primary": "Главная", "guardrail": "Защитная", "secondary": "Дополнительная", "explore": "Разведочная"}


def sample_size(baseline, effect, power=0.8, alpha=0.05, variants=1):
    target = baseline + effect
    if not 0 < baseline < 1 or not 0 < target < 1 or effect == 0:
        raise ValueError("Исходная и ожидаемая конверсии должны быть между 0 и 100%.")
    z = stats.norm.ppf(1 - alpha / (2 * variants))
    pooled = (baseline + target) / 2
    return ceil((z * sqrt(2 * pooled * (1 - pooled)) + stats.norm.ppf(power) *
                 sqrt(baseline * (1 - baseline) + target * (1 - target))) ** 2 / effect ** 2)


class Snapshot:
    def __init__(self, experiment, rows=None, events=None):
        through = experiment.data_through
        self.through = through
        self.diagnostics = Counter()
        self.users = {}
        self.assigned = {}
        self.events = defaultdict(list)
        self.names = set()
        self.unknown_values = Counter()
        if through is None:
            return

        by_user = defaultdict(list)
        for row in rows if rows is not None else experiment.assignments.order_by("at", "id").iterator():
            if row.at > through:
                self.diagnostics["future_rows"] += 1
            else:
                by_user[row.subject].append(row)
        for subject, items in by_user.items():
            items.sort(key=lambda x: x.at)
            row = items[0]
            self.assigned[subject] = row
            self.diagnostics["duplicate_assignments"] += len(items) - len({x.variant for x in items})
            if len({x.variant for x in items}) > 1:
                self.diagnostics["overlap"] += 1
            elif row.variant not in experiment.traffic:
                self.diagnostics["unknown_variant"] += 1
            else:
                self.users[subject] = row

        signatures = {}
        conflicting = set()
        unique_events = []
        for event in events if events is not None else experiment.events.order_by("at", "id").iterator():
            if event.at > through:
                self.diagnostics["future_rows"] += 1
                continue
            signature = (event.subject, event.name, event.at, event.value)
            if event.event_id in signatures:
                if signatures[event.event_id] != signature:
                    if event.event_id not in conflicting:
                        self.diagnostics["event_conflict"] += 1
                    conflicting.add(event.event_id)
                else:
                    self.diagnostics["duplicate_events"] += 1
                continue
            signatures[event.event_id] = signature
            unique_events.append(event)
        for event in unique_events:
            if event.event_id in conflicting:
                continue
            row = self.assigned.get(event.subject)
            if row is None:
                self.diagnostics["unassigned_events"] += 1
            elif event.at < row.at:
                self.diagnostics["before_exposure"] += 1
            elif event.subject in self.users:
                self.events[event.subject].append(event)
                self.names.add(event.name)
                if event.value is None:
                    self.unknown_values[event.name] += 1
        for items in self.events.values():
            items.sort(key=lambda x: x.at)

    def cohort(self, experiment, options):
        return {
            subject: entry for subject, entry in self.users.items()
            if (not experiment.enrollment_end or entry.at.date() <= experiment.enrollment_end)
            and (not options["start"] or entry.at.date() >= options["start"])
            and (not options["end"] or entry.at.date() <= options["end"])
            and (not options["device"] or entry.device == options["device"])
            and (not options["channel"] or entry.channel == options["channel"])
        }


def funnel_progress(items, steps):
    reached = 0
    last = None
    for event in items:
        if reached < len(steps) and event.name == steps[reached] and (last is None or event.at > last):
            reached += 1
            last = event.at
    return reached


def observations(snapshot, cohort, metric):
    groups = defaultdict(list)
    progress = defaultdict(Counter)
    missing = Counter()
    end = timedelta(hours=metric.window)
    start = timedelta(hours=metric.delay)
    for subject, row in cohort.items():
        if row.at + end > snapshot.through:
            continue
        items = [e for e in snapshot.events.get(subject, ()) if row.at + start <= e.at < row.at + end and e.name in metric.events]
        denominator = 1
        if metric.kind == "funnel":
            reached = funnel_progress(items, metric.events)
            for i in range(reached):
                progress[row.variant][i] += 1
            numerator = int(reached == len(metric.events))
        elif metric.kind in BINARY:
            numerator = int(bool(items))
        elif metric.kind == "count":
            numerator = len(items)
        else:
            missing[row.variant] += sum(e.value is None for e in items)
            numerator = sum(float(e.value) for e in items if e.value is not None)
            if metric.kind == "ratio":
                denominator = len(items)
        groups[row.variant].append((row.at.date(), numerator, denominator))
    return groups, progress, missing


def estimate(rows, kind):
    n = len(rows)
    if not n:
        return {"n": 0, "mean": None, "variance": None, "hits": 0}
    numbers = np.asarray([(row[1], row[2]) for row in rows], dtype=float)
    a, b = numbers.T
    avg_b = float(np.mean(b))
    if avg_b == 0:
        return {"n": n, "mean": None, "variance": None, "hits": 0}
    mean = float(np.sum(a)) / float(np.sum(b))
    residual = (a - mean * b) / avg_b
    variance = float(np.var(residual, ddof=1)) / n if n > 1 else None
    return {"n": n, "mean": mean, "variance": variance, "hits": int(np.sum(a)) if kind in BINARY else 0}


def wilson(p, n, z):
    z2 = z * z
    center = (p + z2 / (2 * n)) / (1 + z2 / n)
    radius = z * sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return max(0, center - radius), min(1, center + radius)


def comparison(base, test, kind, comparisons=1):
    a, b = base["mean"], test["mean"]
    if a is None or b is None:
        return {"delta": None, "relative": None, "low": None, "high": None, "p": None}
    na, nb = base["n"], test["n"]
    delta = b - a
    result = {"delta": delta, "relative": delta / a if a != 0 else None, "low": None, "high": None, "p": None}
    if min(na, nb) < 30:
        return result
    alpha = 0.05 / comparisons
    if kind in BINARY:
        z = stats.norm.ppf(1 - alpha / 2)
        al, ah = wilson(a, na, z)
        bl, bh = wilson(b, nb, z)
        result["low"] = delta - sqrt((b - bl) ** 2 + (ah - a) ** 2)
        result["high"] = delta + sqrt((bh - b) ** 2 + (a - al) ** 2)
        pooled = (base["hits"] + test["hits"]) / (na + nb)
        variance = pooled * (1 - pooled) * (1 / na + 1 / nb)
        if variance > 0 and min(na * pooled, na * (1 - pooled), nb * pooled, nb * (1 - pooled)) >= 5:
            result["p"] = min(1., float(2 * stats.norm.sf(abs(delta) / sqrt(variance)) * comparisons))
        elif variance > 0:
            table = [[test["hits"], nb - test["hits"]], [base["hits"], na - base["hits"]]]
            result["p"] = min(1., float(stats.fisher_exact(table).pvalue * comparisons))
        else:
            result["p"] = 1.
    else:
        va, vb = base["variance"], test["variance"]
        if va is None or vb is None or va + vb <= 0:
            return result
        dof = (va + vb) ** 2 / (va * va / (na - 1) + vb * vb / (nb - 1))
        se = sqrt(va + vb)
        half = float(stats.t.ppf(1 - alpha / 2, dof)) * se
        result.update(low=delta - half, high=delta + half, p=min(1., float(2 * stats.t.sf(abs(delta) / se, dof) * comparisons)))
    return result


def score_metric(snapshot, cohort, experiment, metric):
    samples, progress, missing = observations(snapshot, cohort, metric)
    summaries, comparisons = {}, {}
    for variant in experiment.variants:
        summaries[variant] = estimate(samples[variant], metric.kind)
        if missing[variant]:
            summaries[variant]["mean"] = None
            summaries[variant]["variance"] = None
    for variant in experiment.variants[1:]:
        comparisons[variant] = comparison(summaries[experiment.control], summaries[variant], metric.kind, len(experiment.variants) - 1)
    return {
        "metric": metric, "groups": summaries, "comparisons": comparisons, "samples": samples,
        "progress": progress, "missing": dict(missing),
    }


def allocation(cohort, experiment):
    counts = Counter(user.variant for user in cohort.values())
    n = sum(counts.values())
    expected = [n * experiment.traffic[k] / 100 for k in experiment.variants]
    p = float(stats.chisquare([counts[k] for k in experiment.variants], expected).pvalue) if min(expected, default=0) >= 5 else None
    return [
        {"variant": k, "n": counts[k], "plan": experiment.traffic[k], "fact": counts[k] * 100 / n if n else None}
        for k in experiment.variants
    ], p


def infer_decisions(scores, snapshot, cohort, experiment, srm, filtered):
    primary = next((s for s in scores if s["metric"].role == "primary"), None)
    guardrails = [s for s in scores if s["metric"].role == "guardrail"]
    blocked = any(snapshot.diagnostics[k] for k in ("overlap", "unknown_variant", "event_conflict"))
    result = []
    for variant in experiment.variants[1:]:
        if not cohort or not primary:
            message, status = "Нет данных или главной метрики", "muted"
        elif filtered:
            message, status = "Разведочный срез, не итог эксперимента", "muted"
        elif blocked or (srm is not None and srm < 0.01):
            message, status = "Сначала проверьте качество данных", "warning"
        else:
            metric = primary["metric"]
            enrolled = max((x.at for x in cohort.values()), default=None)
            cutoff = experiment.enrollment_end
            ready = (
                cutoff is not None and snapshot.through.date() > cutoff and enrolled is not None
                and enrolled + timedelta(hours=max([metric.window] + [s["metric"].window for s in guardrails])) <= snapshot.through
                and min(primary["groups"][experiment.control]["n"], primary["groups"][variant]["n"]) >= experiment.min_users
            )
            p = primary["comparisons"][variant]
            if primary["missing"].get(variant) or primary["missing"].get(experiment.control):
                message, status = "Не хватает значений главной метрики", "warning"
            elif not ready or primary["metric"].exploratory:
                message, status = "Промежуточный результат, не решение", "muted"
            elif p["low"] is None or p["high"] is None:
                message, status = "Недостаточно данных для оценки эффекта", "muted"
            else:
                lo, hi = oriented(p, metric.direction)
                if hi < 0 and p["p"] is not None and p["p"] < 0.05:
                    message, status = "Главная метрика ухудшилась", "negative"
                elif lo > 0 and p["p"] is not None and p["p"] < 0.05:
                    if lo < experiment.practical_effect:
                        result.append({"variant": variant, "message": "Рост есть, минимальный полезный эффект не подтверждён", "status": "warning"})
                        continue
                    signals = []
                    for g in guardrails:
                        gm = g["metric"]
                        rg = g["comparisons"][variant]
                        gl, gh = oriented(rg, gm.direction)
                        if gm.exploratory or gl is None or gh is None:
                            signals.append("unknown")
                        elif gh < -gm.tolerance:
                            signals.append("harm")
                        elif gl < -gm.tolerance:
                            signals.append("unknown")
                    if "harm" in signals:
                        message, status = "Рост есть, защитная метрика ухудшилась", "negative"
                    elif "unknown" in signals:
                        message, status = "Рост есть, безопасность не подтверждена", "warning"
                    else:
                        message, status = "Главная метрика улучшилась", "positive"
                else:
                    message, status = "Убедительной разницы не видно", "muted"
        result.append({"variant": variant, "message": message, "status": status})
    return result


def oriented(comparison_row, direction):
    low, high = comparison_row["low"], comparison_row["high"]
    if low is None or high is None or direction == "higher":
        return low, high
    return -high, -low


def day_bins(days):
    if not days:
        return []
    start, end = min(days), max(days)
    span = (end - start).days + 1
    stride = ceil(span / 60)
    return [(start + timedelta(days=i), min(end, start + timedelta(days=i + stride - 1))) for i in range(0, span, stride)]


def trend_data(score, cohort, variants, control):
    bins = day_bins([entry.at.date() for entry in cohort.values()])
    exposures = defaultdict(Counter)
    for row in cohort.values():
        exposures[row.variant][row.at.date()] += 1
    series = {}
    kind = score["metric"].kind
    for v in variants:
        rows = sorted(score["samples"][v])
        series[v] = {"daily": [], "cumulative": [], "traffic": [], "effect": [], "low": [], "high": []}
        exposure_dates = sorted(exposures[v].items())
        j = i = rolling_traffic = running_numerator = running_denominator = running_n = running_square = running_cross = running_denom_square = 0
        for _, end in bins:
            start_i = i
            while i < len(rows) and rows[i][0] <= end:
                _, numerator, denominator = rows[i]
                running_numerator += numerator
                running_denominator += denominator
                running_square += numerator ** 2
                running_cross += numerator * denominator
                running_denom_square += denominator ** 2
                running_n += 1
                i += 1
            while j < len(exposure_dates) and exposure_dates[j][0] <= end:
                rolling_traffic += exposure_dates[j][1]
                j += 1
            available = not score["missing"].get(v)
            series[v]["traffic"].append(rolling_traffic)
            series[v]["daily"].append(estimate(rows[start_i:i], kind)["mean"] if available and i > start_i else None)
            mean = running_numerator / running_denominator if available and running_denominator else None
            variance = None
            if mean is not None and running_n > 1:
                variance = max(0, running_square - 2 * mean * running_cross + mean ** 2 * running_denom_square)
                variance *= running_n / (running_n - 1) / running_denominator ** 2
            series[v]["cumulative"].append({"mean": mean, "n": running_n, "variance": variance, "hits": int(running_numerator) if kind in BINARY else 0})
    for v in variants:
        for i in range(len(bins)):
            b = series[control]["cumulative"][i]
            a = series[v]["cumulative"][i]
            result = comparison(b, a, kind, len(variants) - 1)
            for key, src in (("effect", "delta"), ("low", "low"), ("high", "high")):
                series[v][key].append(result[src])
    for v in variants:
        series[v]["cumulative"] = [s["mean"] for s in series[v]["cumulative"]]
    return {"labels": [a.strftime("%d.%m") if a == b else f"{a:%d.%m}–{b:%d.%m}" for a, b in bins], "series": series}
