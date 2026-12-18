import csv
import io
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest import skipUnless

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from .analysis import Snapshot, allocation, comparison, estimate, funnel_progress, infer_decisions, sample_size, score_metric
from .models import Assignment, Event, Experiment, Metric
from .sources import csv_rows, postgres_rows, relation, replace_snapshot

OUT = datetime(2026, 11, 12, tzinfo=UTC)
AT = datetime(2026, 11, 1, tzinfo=UTC)
OPTIONS = {"start": None, "end": None, "device": "", "channel": ""}
ROOT = Path(__file__).resolve().parents[1]


def subject(name, group, at=AT):
    return Assignment(subject=name, variant=group, at=at, device="Web", channel="Direct")


def event(id, user, name, hours, value=None):
    return Event(event_id=id, subject=user, name=name, at=AT + timedelta(hours=hours), value=value)


def metric(kind="conversion", role="primary", events=None, **kw):
    return Metric(title=kind, kind=kind, role=role, events=events or ["purchase"], **kw)


def upload(name, data=None):
    return SimpleUploadedFile(name, data if data is not None else (ROOT / "examples" / name).read_bytes(), content_type="text/csv")


class MathTests(SimpleTestCase):
    def setUp(self):
        self.exp = Experiment(title="Test", control="A", traffic={"A": 50, "B": 50},
                              data_through=OUT, min_users=30, enrollment_end=date(2026, 11, 3))

    def test_planning(self):
        self.assertEqual(sample_size(.12, .02), 4438)
        self.assertGreater(sample_size(.12, .02, variants=3), 4438)
        with self.assertRaises(ValueError):
            sample_size(.99, .02)

    def test_users_not_purchases(self):
        rows = [subject("u1", "A"), subject("u2", "A"), subject("u3", "B")]
        logs = [event("1", "u1", "purchase", 1, 200), event("2", "u1", "purchase", 3, 300),
                event("3", "u3", "purchase", 1, 800), event("4", "u2", "purchase", -1, 300)]
        snap = Snapshot(self.exp, rows, logs)
        cohort = snap.cohort(self.exp, OPTIONS)
        result = score_metric(snap, cohort, self.exp, metric())
        self.assertEqual(result["groups"]["A"]["mean"], .5)
        self.assertEqual(result["groups"]["B"]["mean"], 1.)
        self.assertEqual(snap.diagnostics["before_exposure"], 1)
        self.assertEqual(score_metric(snap, cohort, self.exp, metric("sum"))["groups"]["A"]["mean"], 250.)
        self.assertEqual(score_metric(snap, cohort, self.exp, metric("ratio"))["groups"]["A"]["mean"], 250.)

    def test_ratio_is_ratio_of_totals(self):
        rows = [(AT.date(), 200, 1), (AT.date(), 90, 3), (AT.date(), 0, 0)]
        self.assertEqual(estimate(rows, "ratio")["mean"], 72.5)

    def test_unknown_amount_is_not_zero(self):
        snap = Snapshot(self.exp, [subject("u1", "A")], [event("1", "u1", "purchase", 1)])
        result = score_metric(snap, snap.cohort(self.exp, OPTIONS), self.exp, metric("sum"))
        self.assertIsNone(result["groups"]["A"]["mean"])

    def test_funnel_order_and_ties(self):
        data = [event("1", "u1", "view", 1), event("2", "u1", "purchase", 1),
                event("3", "u1", "cart", 2), event("4", "u1", "purchase", 3)]
        self.assertEqual(funnel_progress(data[:3], ["view", "cart", "purchase"]), 2)
        self.assertEqual(funnel_progress(data, ["view", "cart", "purchase"]), 3)
        self.assertEqual(funnel_progress(data[:2], ["view", "purchase"]), 1)

    def test_not_mature_is_not_zero(self):
        self.exp.enrollment_end = None
        rows = [subject("old", "A"), subject("new", "A", OUT - timedelta(hours=6)),
                subject("later", "B", OUT - timedelta(days=5))]
        logs = [event("1", "old", "return_visit", 168), event("2", "old", "return_visit", 192)]
        snap = Snapshot(self.exp, rows, logs)
        result = score_metric(snap, snap.cohort(self.exp, OPTIONS), self.exp,
                              metric("retention", events=["return_visit"], delay=168, window=192))
        self.assertEqual(result["groups"]["A"]["n"], 1)
        self.assertEqual(result["groups"]["A"]["mean"], 1.)
        self.assertIsNone(result["groups"]["B"]["mean"])

    def test_dedup_and_conflict(self):
        buy = event("1", "u1", "purchase", 1, 12)
        items = [buy, buy, event("2", "u1", "purchase", 1, 17), event("2", "u1", "purchase", 2, 17)]
        snap = Snapshot(self.exp, [subject("u1", "A"), subject("u2", "A"), subject("u2", "B")], items)
        self.assertEqual(snap.diagnostics["duplicate_events"], 1)
        self.assertEqual(snap.diagnostics["event_conflict"], 1)
        self.assertEqual(snap.diagnostics["overlap"], 1)
        result = score_metric(snap, snap.cohort(self.exp, OPTIONS), self.exp, metric("sum"))
        self.assertEqual(result["groups"]["A"]["mean"], 12.)

    def test_srm_blocks_decision(self):
        rows = [subject(str(i), "A" if i < 80 else "B") for i in range(100)]
        snap = Snapshot(self.exp, rows, [])
        cohort = snap.cohort(self.exp, OPTIONS)
        _, p = allocation(cohort, self.exp)
        score = score_metric(snap, cohort, self.exp, metric())
        self.assertLess(p, .01)
        self.assertEqual(infer_decisions([score], snap, cohort, self.exp, p, False)[0]["status"], "warning")

    def test_filter_is_exploratory(self):
        snap = Snapshot(self.exp, [subject("u1", "A")], [])
        cohort = snap.cohort(self.exp, OPTIONS)
        res = infer_decisions([score_metric(snap, cohort, self.exp, metric())], snap, cohort, self.exp, .5, True)
        self.assertIn("Разведочный", res[0]["message"])

    def test_ci_and_adjustment(self):
        base = estimate([(AT.date(), i < 50, 1) for i in range(100)], "conversion")
        test = estimate([(AT.date(), i < 70, 1) for i in range(100)], "conversion")
        one = comparison(base, test, "conversion")
        many = comparison(base, test, "conversion", 3)
        self.assertAlmostEqual(one["delta"], .2)
        self.assertLess(one["p"], .05)
        self.assertLess(many["low"], one["low"])
        self.assertGreater(many["p"], one["p"])

    def test_zero_baseline_relative_is_missing(self):
        zero = estimate([(AT.date(), 0, 1)] * 100, "conversion")
        val = estimate([(AT.date(), 1, 1)] * 15 + [(AT.date(), 0, 1)] * 85, "conversion")
        self.assertIsNone(comparison(zero, val, "conversion")["relative"])

    def test_csv_aliases_bom_and_mapping(self):
        file = upload("custom.csv", "\ufeffid клиента;group;время_группы\nu1;A;2026-11-01T10:00:00Z\n".encode())
        groups = csv_rows(file, "assignments", {"user_id": "id клиента"})
        self.assertEqual((groups[0].subject, groups[0].variant), ("u1", "A"))

    def test_required_column(self):
        with self.assertRaisesMessage(ValueError, "exposed_at"):
            csv_rows(upload("wrong.csv", b"user_id,variant\nu1,A"), "assignments")

    def test_strict_relation_name(self):
        with self.assertRaises(ValueError):
            relation("my_view")
        self.assertEqual(relation("public.ab_events").as_string(), '"public"."ab_events"')


class LocalWorkflowTests(TestCase):
    def setUp(self):
        self.experiment = Experiment.objects.create(title="Checkout", traffic={"A": 50, "B": 50}, min_users=30,
                                                    enrollment_end=date(2026, 11, 2))

    def test_create_metric_import_and_report(self):
        c = self.client
        url = reverse("metrics", args=[self.experiment.pk])
        response = c.post(url, {
            "title": "Покупки", "kind": "conversion", "role": "primary", "event_list": "purchase",
            "window": 48, "delay": 0, "direction": "higher", "tolerance": 0,
        })
        self.assertEqual(response.status_code, 302)
        response = c.post(reverse("data", args=[self.experiment.pk]), {
            "mode": "csv", "through": OUT.isoformat(),
            "assignments": upload("assignments.csv"), "events": upload("events.csv"),
        })
        self.assertEqual(response.status_code, 302)
        for tab in ("summary", "trends", "segments", "retention", "funnel", "quality"):
            r = c.get(reverse("report", args=[self.experiment.pk]), {"tab": tab})
            self.assertContains(r, "Checkout")
        export = c.get(reverse("export", args=[self.experiment.pk]))
        rows = list(csv.DictReader(io.StringIO(export.content.decode("utf-8-sig"))))
        self.assertEqual(rows[0]["control_value"], "0.5")
        self.assertEqual(rows[0]["variant_value"], "1.0")
        self.assertEqual(rows[0]["p_adjusted"], "")

    def test_created_experiment_with_multi_variants(self):
        res = self.client.post(reverse("new"), {"title": "A/B/C", "control": "A", "variant_spec": "A:34, B:33, C:33",
                              "min_users": 100, "practical_effect": 0.02})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(Experiment.objects.get(title="A/B/C").traffic, {"A": 34, "B": 33, "C": 33})

    def test_csrf_required(self):
        strict = Client(enforce_csrf_checks=True)
        self.assertEqual(strict.post(reverse("new")).status_code, 403)

    def test_snapshot_replacement_rejects_empty_before_deleting(self):
        replace_snapshot(self.experiment, [subject("u1", "A")], [], OUT, "Demo")
        with self.assertRaises(ValueError):
            replace_snapshot(self.experiment, [], [], OUT, "Empty")
        self.assertEqual(self.experiment.assignments.count(), 1)

    def test_import_requires_overwrite_confirmation(self):
        replace_snapshot(self.experiment, [subject("u1", "A")], [], OUT, "Demo")
        response = self.client.post(reverse("data", args=[self.experiment.pk]), {
            "mode": "csv", "through": OUT.isoformat(), "assignments": upload("assignments.csv"), "events": upload("events.csv"),
        })
        self.assertContains(response, "Подтвердите замену")
        self.assertEqual(self.experiment.assignments.count(), 1)

    def test_no_posthoc_primary(self):
        replace_snapshot(self.experiment, [subject("u1", "A")], [], OUT, "Demo")
        response = self.client.post(reverse("metrics", args=[self.experiment.pk]), {
            "title": "Secret metric", "kind": "conversion", "role": "primary", "event_list": "purchase",
            "window": 48, "delay": 0, "direction": "higher", "tolerance": 0,
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.experiment.metrics.filter(role="primary").exists())

    def test_immutable_demo(self):
        self.experiment.demo_key = "locked"
        self.experiment.save()
        self.assertEqual(self.client.get(reverse("edit", args=[self.experiment.pk])).status_code, 302)
        self.assertEqual(self.client.get(reverse("data", args=[self.experiment.pk])).status_code, 302)

    def test_demos_have_expected_conclusions(self):
        call_command("seed_demo", stdout=io.StringIO())
        call_command("seed_demo", stdout=io.StringIO())
        self.assertEqual(Experiment.objects.filter(demo_key__isnull=False).count(), 5)
        expectations = {
            "checkout": "Главная метрика улучшилась", "aa": "Убедительной разницы не видно",
            "guardrail": "защитная метрика ухудшилась", "srm": "Сначала проверьте качество данных",
        }
        for key, message in expectations.items():
            experiment = Experiment.objects.get(demo_key=key)
            self.assertContains(self.client.get(reverse("report", args=[experiment.pk])), message)
        experiment = Experiment.objects.get(demo_key="duplicates")
        report = self.client.get(reverse("report", args=[experiment.pk]), {"tab": "quality"})
        self.assertContains(report, "110")


@skipUnless(os.getenv("VARIANTLAB_RUN_SOURCE_TEST") == "1", "Requires configured example PostgreSQL source")
class SourcePostgresTests(SimpleTestCase):
    def test_sample_pg_matches_csv(self):
        actual = postgres_rows("checkout_example", OUT)
        expected = {kind: csv_rows(upload(kind + ".csv"), kind) for kind in ("assignments", "events")}
        for kind in expected:
            cols = ("subject", "at", "variant", "device", "channel") if kind == "assignments" else ("subject", "at", "event_id", "name", "value")
            serialize = lambda rows: sorted(tuple(getattr(r, col) for col in cols) for r in rows)
            self.assertEqual(serialize(actual[kind]), serialize(expected[kind]))
        self.assertEqual(postgres_rows("absent", OUT), {"assignments": [], "events": []})


class BeginnerGuideTests(TestCase):
    def test_home_includes_working_demo_links(self):
        tryouts = {
            key: Experiment.objects.create(title=key, demo_key=key, traffic={"A": 50, "B": 50})
            for key in ("checkout", "srm", "guardrail")
        }
        page = self.client.get(reverse("index"), {"show": "own"})
        self.assertContains(page, 'id="about"')
        checkout = reverse("report", args=[tryouts["checkout"].pk])
        quality = reverse("report", args=[tryouts["srm"].pk]) + "?tab=quality"
        for link in (checkout, checkout + "?tab=funnel", quality, reverse("report", args=[tryouts["guardrail"].pk])):
            self.assertContains(page, f'href="{link}"')
        self.assertContains(page, 'class="page-mascot"', count=1)

    def test_empty_database_still_renders_and_explains_metrics(self):
        self.assertContains(self.client.get(reverse("index")), "О платформе")
        response = self.client.get(reverse("guide"))
        self.assertContains(response, 'id="choose-metric"')
        self.assertContains(response, "0,4 заказа")
        self.assertContains(response, "1 500 ₽")
        self.assertContains(response, "разведочными")
