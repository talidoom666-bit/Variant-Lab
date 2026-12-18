from collections import Counter
from datetime import UTC, datetime, timedelta
from random import Random

from django.core.management.base import BaseCommand
from django.db import transaction

from experiments.models import Assignment, Event, Experiment, Metric
from experiments.sources import replace_snapshot

SCENARIOS = (
    ("checkout", "Новый экран оплаты", "Упрощённая форма повышает конверсию в оплату.", 0.50, 0.66, 0.04, 0.04),
    ("aa", "A/A · проверка распределения", "Одинаковые варианты не должны давать устойчивый эффект.", 0.56, 0.56, 0.04, 0.04),
    ("guardrail", "Оплата в один тап", "Оплата ускоряется, но возвраты не должны расти.", 0.50, 0.70, 0.035, 0.20),
    ("srm", "Промо · перекос трафика", "Заявлено 50/50, но логирование распределено неравномерно.", 0.50, 0.64, 0.04, 0.04),
    ("duplicates", "Корзина · дубли событий", "Повторная доставка событий не должна удваивать выручку.", 0.56, 0.56, 0.04, 0.04),
)
PRESETS = (
    ("Конверсия в оплату", "conversion", "primary", ["purchase"], 48, 0, "higher", 0),
    ("Доля с возвратом", "conversion", "guardrail", ["refund"], 168, 0, "lower", 0.015),
    ("Выручка на пользователя", "sum", "secondary", ["purchase"], 48, 0, "higher", 0),
    ("Средний чек", "ratio", "secondary", ["purchase"], 48, 0, "higher", 0),
    ("Заказов на пользователя", "count", "secondary", ["purchase"], 48, 0, "higher", 0),
    ("Ошибки оплаты", "conversion", "secondary", ["payment_error"], 48, 0, "lower", 0),
    ("Воронка оплаты", "funnel", "explore", ["product_view", "add_to_cart", "begin_checkout", "purchase"], 48, 0, "higher", 0),
    ("Удержание D1", "retention", "secondary", ["return_visit"], 48, 24, "higher", 0),
    ("Удержание D7", "retention", "secondary", ["return_visit"], 192, 168, "higher", 0),
)


class Command(BaseCommand):
    def handle(self, *args, **options):
        for number, (key, title, hypothesis, pa, pb, ra, rb) in enumerate(SCENARIOS):
            with transaction.atomic():
                experiment, created = Experiment.objects.get_or_create(demo_key=key, defaults={
                    "title": title, "hypothesis": hypothesis, "traffic": {"A": 50, "B": 50},
                    "enrollment_end": datetime(2026, 11, 16, tzinfo=UTC).date(), "min_users": 700,
                })
                if not created:
                    continue
                groups, events = [], []
                random = Random(621 + number)
                start = datetime(2026, 11, 1, tzinfo=UTC)
                for i in range(2200):
                    variant = "A" if i < (1500 if key == "srm" else 1100) else "B"
                    at = start + timedelta(days=random.randrange(16), minutes=random.randrange(1440))
                    user = f"u-{i + 1:05d}"
                    group = Assignment(subject=user, at=at, variant=variant, device=random.choice(["iOS", "Android", "Web"]), channel=random.choice(["Поиск", "Реклама", "Прямой"]))
                    groups.append(group)
                    counter = Counter()

                    def add(name, hours, value=None):
                        counter[name] += 1
                        events.append(Event(event_id=f"{user}-{name}-{counter[name]}", subject=user, name=name, at=at + timedelta(hours=hours), value=value))

                    add("product_view", 0.25)
                    if random.random() < 0.77:
                        add("add_to_cart", 0.8)
                        if random.random() < 0.75:
                            add("begin_checkout", 1.25)
                            if random.random() < (pa if variant == "A" else pb):
                                add("purchase", 1.8, round(random.lognormvariate(7.5, 0.45), 2))
                                if random.random() < 0.08:
                                    add("purchase", 26, round(random.lognormvariate(7.5, 0.45), 2))
                                if random.random() < (ra if variant == "A" else rb):
                                    add("refund", 51)
                            elif random.random() < 0.30:
                                add("payment_error", 1.5)
                    if random.random() < 0.44:
                        add("return_visit", 30)
                    if random.random() < 0.19:
                        add("return_visit", 175)
                if key == "duplicates":
                    for event in [e for e in events if e.name == "purchase"][:110]:
                        events.append(Event(event_id=event.event_id, subject=event.subject, name=event.name, at=event.at, value=event.value))
                replace_snapshot(experiment, groups, events, start + timedelta(days=27), "Синтетическое демо")
                Metric.objects.bulk_create([
                    Metric(experiment=experiment, title=t, kind=k, role=r, events=e, window=w, delay=d, direction=dr, tolerance=0.03 if r == "guardrail" and key == "checkout" else tol)
                    for t, k, r, e, w, d, dr, tol in PRESETS
                ])
        self.stdout.write("Демонстрационные эксперименты готовы.")
