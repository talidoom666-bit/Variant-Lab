import csv
import io
import os
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import psycopg
from django.db import transaction
from django.utils.dateparse import parse_datetime
from psycopg import sql

from .models import Assignment, Event, Experiment

LIMITS = {"assignments": 60000, "events": 250000}
SIZE_LIMIT = 25 * 1024 * 1024
FIELDS = {
    "assignments": (("user_id", "variant", "exposed_at"), ("device", "channel")),
    "events": (("event_id", "user_id", "event_name", "event_at"), ("value",)),
}
ALIASES = {
    "user_id": ("subject_id", "subject", "client_id", "пользователь"),
    "variant": ("group", "group_name", "группа"),
    "exposed_at": ("assigned_at", "exposure_at", "время_группы"),
    "event_id": ("id", "ид_события"),
    "event_name": ("name", "event", "событие"),
    "event_at": ("timestamp", "occurred_at", "время_события"),
    "device": ("platform", "устройство"),
    "channel": ("traffic_source", "канал"),
    "value": ("amount", "сумма"),
}


def as_datetime(value):
    if isinstance(value, datetime):
        result = value
    else:
        result = parse_datetime(str(value or "").strip())
    if not result:
        raise ValueError("Укажите дату и время в формате ISO 8601.")
    if not result.tzinfo:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def limited_text(value, size, required=True):
    result = str(value if value is not None else "").strip()
    if (required and not result) or len(result) > size or "\x00" in result:
        raise ValueError(f"Недопустимый текст: максимум {size} символов.")
    return result


def numeric(value):
    if value is None or value == "":
        return None
    try:
        result = Decimal(str(value).strip().replace(",", "."))
        if not result.is_finite() or abs(result) >= Decimal("100000000000000"):
            raise ValueError("Недопустимое значение суммы.")
        result = result.quantize(Decimal("0.0001"))
        if abs(result) >= Decimal("100000000000000"):
            raise ValueError("Слишком большая сумма.")
        return result
    except InvalidOperation as exc:
        raise ValueError("Недопустимое значение суммы.") from exc


def convert(kind, row):
    subject = limited_text(row.get("user_id"), 160)
    if kind == "assignments":
        return Assignment(
            subject=subject, variant=limited_text(row.get("variant"), 30),
            at=as_datetime(row.get("exposed_at")),
            device=limited_text(row.get("device"), 60, False),
            channel=limited_text(row.get("channel"), 60, False),
        )
    return Event(
        subject=subject, event_id=limited_text(row.get("event_id"), 160),
        name=limited_text(row.get("event_name"), 80), at=as_datetime(row.get("event_at")),
        value=numeric(row.get("value")),
    )


def parse_rows(kind, rows):
    result = []
    for line, row in enumerate(rows, start=2):
        if line - 1 > LIMITS[kind]:
            raise ValueError(f"Превышен лимит строк: {LIMITS[kind]:,}.")
        try:
            result.append(convert(kind, row))
        except (ValueError, OverflowError) as exc:
            subject = "Группы" if kind == "assignments" else "События"
            raise ValueError(f"{subject}, строка {line}: {exc}") from exc
    return result


def csv_rows(file, kind, mapping=None):
    if not file or file.size > SIZE_LIMIT:
        raise ValueError("Выберите два CSV-файла размером до 25 МиБ каждый.")
    try:
        stream = io.StringIO(file.read().decode("utf-8-sig"), newline="")
        sample = stream.readline()
        stream.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(stream, dialect=dialect, strict=True)
        headers = reader.fieldnames or []
        if len(set(headers)) != len(headers):
            raise ValueError("Заголовки CSV должны быть уникальными.")
        names = {name.strip().casefold(): name for name in headers}
        required, optional = FIELDS[kind]
        selected = {}
        for field in required + optional:
            chosen = (mapping or {}).get(field)
            if chosen and chosen not in headers:
                raise ValueError(f"Выбранная колонка отсутствует: {chosen}.")
            source = chosen or next((names[x] for x in (field,) + ALIASES.get(field, ()) if x in names), None)
            if field in required and not source:
                raise ValueError(f"Не найдена колонка {field}. Выберите её при сопоставлении.")
            if source:
                selected[field] = source
        if len(set(selected.values())) != len(selected):
            raise ValueError("Одна колонка назначена нескольким полям.")
        return parse_rows(kind, ({k: row[v] for k, v in selected.items()} for row in reader))
    except UnicodeError as exc:
        raise ValueError("Сохраните CSV в кодировке UTF-8.") from exc
    except csv.Error as exc:
        raise ValueError("Не удалось прочитать CSV. Проверьте разделители и кавычки.") from exc


def relation(name):
    parts = name.split(".")
    if len(parts) != 2 or not all(re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,62}", x) for x in parts):
        raise ValueError("Имя представления задаётся как schema.view.")
    return sql.Identifier(*parts)


def postgres_rows(key, through):
    dsn = os.getenv("VARIANTLAB_SOURCE_DSN", "")
    if not dsn:
        raise ValueError("Источник PostgreSQL не настроен. См. инструкцию в README.")
    try:
        with psycopg.connect(dsn, connect_timeout=5, row_factory=psycopg.rows.dict_row) as conn:
            conn.read_only = True
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            conn.execute("SET LOCAL statement_timeout = '15s'")
            batch = {}
            time_cols = {"assignments": "exposed_at", "events": "event_at"}
            for kind, default in (("assignments", "public.ab_assignments"), ("events", "public.ab_events")):
                view = relation(os.getenv(f"VARIANTLAB_{kind.upper()}_VIEW") or default)
                columns = sql.SQL(", ").join(map(sql.Identifier, sum(FIELDS[kind], ())))
                timestamp = sql.Identifier(time_cols[kind])
                query = sql.SQL("SELECT {} FROM {} WHERE experiment_key = %s AND ({} <= %s OR {} IS NULL) LIMIT %s").format(
                    columns, view, timestamp, timestamp,
                )
                batch[kind] = parse_rows(kind, conn.execute(query, (key, through, LIMITS[kind] + 1)))
            return batch
    except psycopg.Error as exc:
        raise ValueError("Не удалось прочитать PostgreSQL. Проверьте сеть, права, поля и имена двух представлений.") from exc


@transaction.atomic
def replace_snapshot(experiment, groups, events, through, label):
    if not groups:
        raise ValueError("В источнике нет строк с распределением по группам.")
    experiment = Experiment.objects.select_for_update().get(pk=experiment.pk)
    experiment.assignments.all().delete()
    experiment.events.all().delete()
    for obj in groups:
        obj.experiment_id = experiment.pk
    for obj in events:
        obj.experiment_id = experiment.pk
    Assignment.objects.bulk_create(groups, batch_size=2000)
    Event.objects.bulk_create(events, batch_size=2000)
    experiment.source = label
    experiment.data_through = through
    experiment.save(update_fields=["source", "data_through"])
