#!/usr/bin/env python3
"""Read App Store download and subscription totals. Prints no secrets.

Reuses the ES256 JWT in scripts/app_store_connect.py. The only App Store
Connect write is creating an ONGOING analyticsReportRequest when the app
does not already have one. Sales and finance calls are GET only.

The temp API key file is deleted on the way out. Aggregates only: raw
report rows, offer-code names and values, subscriber ids, the key, and
the JWT are never printed.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import app_store_connect as asc

APP_UNIT_TYPES = frozenset({"1", "1-B", "1E", "1EP", "1EU", "1F", "1T", "F1", "F1-B"})
REDOWNLOAD_TYPES = frozenset({"3", "3F"})
UPDATE_TYPES = frozenset({"7", "7F", "7T", "F7"})
IAP_TYPES = frozenset({"FI1", "IA1", "IA1-M", "IA3", "IA9", "IA9-M", "IAY", "IAY-M"})

# Apple's product-type table calls 3 and 3F "Re-download". Types 1/1F/1T/F1
# are "Free or paid app" and do not split a first-time download from a
# redownload. First-time downloads come from the Analytics App Downloads report.

SENSITIVE_HEADER = re.compile(
    r"(offer\s*code|offer\s*reference|promotional\s*offer|subscriber\s*id|"
    r"promo\s*code|offer\s*name)",
    re.I,
)
SECRET_TEXT = re.compile(
    r"(Bearer\s+\S+|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|"
    r"-----BEGIN [^-]+-----.*?-----END [^-]+-----)",
    re.I | re.S,
)
EIGHT_DIGITS = re.compile(r"(?<!\d)(\d{8})(?!\d)")
FILENAME_VENDOR = re.compile(r"[A-Za-z]_[DMWY]_(\d{8})_")

SALES_VERSIONS = {
    "SALES": ("1_0",),
    "SUBSCRIPTION": ("1_3", "1_4", "1_2"),
    "SUBSCRIPTION_EVENT": ("1_3", "1_4", "1_2"),
    "SUBSCRIBER": ("1_3", "1_4", "1_2"),
    "SUBSCRIPTION_OFFER_CODE_REDEMPTION": ("1_0", "1_1"),
}
SALES_SUBTYPE = {
    "SALES": "SUMMARY",
    "SUBSCRIPTION": "SUMMARY",
    "SUBSCRIPTION_EVENT": "SUMMARY",
    "SUBSCRIBER": "DETAILED",
    "SUBSCRIPTION_OFFER_CODE_REDEMPTION": "SUMMARY",
}

TRIAL_EVENTS = frozenset(
    {
        "start introductory offer",
        "start introductory price",
        "reactivate to introductory offer",
        "reactivate with crossgrade to introductory offer",
        "reactivate with downgrade to introductory offer",
        "reactivate with upgrade to introductory offer",
    }
)

ACTIVE_COLUMNS = (
    "active standard price subscriptions",
    "active free trial introductory offer subscriptions",
    "active pay up front introductory offer subscriptions",
    "active pay as you go introductory offer subscriptions",
    "free trial promotional offer subscriptions",
    "pay up front promotional offer subscriptions",
    "pay as you go promotional offer subscriptions",
    "free trial offer code subscriptions",
    "pay up front offer code subscriptions",
    "pay as you go offer code subscriptions",
    "marketing opt-ins",
    "billing retry",
    "grace period",
    "subscribers",
)

ANALYTICS_GROUP_COLUMNS = (
    "download type",
    "purchase type",
    "content name",
    "subscription name",
    "event",
    "event sub type",
    "event grouping",
    "product type identifier",
    "title",
    "sku",
)
ANALYTICS_COUNT_COLUMNS = ("counts", "quantity", "units", "redemptions")
ANALYTICS_DATE_COLUMNS = ("date", "event date", "begin date", "end date")
NAME_COLUMNS = frozenset(
    {"title", "sku", "subscription name", "content name", "app name"}
)


def sanitize(text: str) -> str:
    text = SECRET_TEXT.sub("[redacted]", text)
    text = re.sub(r"https://\S+", lambda match: match.group(0).split("?", 1)[0], text)
    return text


def norm_header(key: str) -> str:
    return re.sub(r"\s+", " ", key.replace("\ufeff", "").strip().lower())


def is_sensitive_header(name: str) -> bool:
    return bool(SENSITIVE_HEADER.search(name))


def safe_label(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()[:120]


def is_yyyymmdd(value: str) -> bool:
    if not re.fullmatch(r"\d{8}", value):
        return False
    year, month, day = int(value[:4]), int(value[4:6]), int(value[6:])
    if not (1990 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31):
        return False
    try:
        datetime(year, month, day)
    except ValueError:
        return False
    return True


def parse_decimal(value: str) -> Decimal:
    text = (value or "").strip().replace(" ", "")
    if not text:
        return Decimal(0)
    if "," in text and "." in text:
        text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    return Decimal(text)


def parse_report_date(value: str) -> date | None:
    text = (value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y%m%d", "%Y-%m", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def norm_id(value: str) -> str:
    text = (value or "").strip()
    if re.fullmatch(r"\d+\.0+", text):
        return text.split(".", 1)[0]
    return text


def number_text(value: Decimal | int) -> str:
    if not isinstance(value, Decimal):
        value = Decimal(value)
    if value == value.to_integral():
        return str(value.to_integral())
    return format(value, "f")


def apple_error(status: int, body: str) -> str:
    text = body[:2000]
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        snippet = sanitize(text).strip().replace("\n", " ")[:500]
        if snippet:
            return f"status={status} body={snippet}"
        return f"status={status}"
    errors = payload.get("errors") if isinstance(payload, dict) else None
    if not isinstance(errors, list) or not errors:
        return sanitize(f"status={status} body={text[:500]}")
    parts: list[str] = []
    for err in errors:
        if not isinstance(err, dict):
            continue
        parts.append(
            "status={status} code={code} title={title} detail={detail}".format(
                status=err.get("status") or status,
                code=err.get("code") or "",
                title=err.get("title") or "",
                detail=err.get("detail") or "",
            )
        )
    rendered = " | ".join(parts) if parts else f"status={status}"
    return sanitize(rendered)


def error_details(status: int, body: str) -> list[dict]:
    try:
        payload = json.loads(body[:2000])
    except json.JSONDecodeError:
        return []
    errors = payload.get("errors") if isinstance(payload, dict) else None
    if not isinstance(errors, list):
        return []
    return [err for err in errors if isinstance(err, dict)]


def is_version_error(status: int, body: str) -> bool:
    for err in error_details(status, body):
        source = ((err.get("source") or {}).get("parameter") or "")
        detail = (err.get("detail") or "")
        if "version" in source.lower() or "version" in detail.lower():
            return True
    return False


def is_auth_error(status: int, body: str) -> bool:
    if status in (401, 403):
        return True
    for err in error_details(status, body):
        code = str(err.get("code") or "")
        if code.startswith("FORBIDDEN") or code.startswith("NOT_AUTHORIZED"):
            return True
    return False


def is_vendor_error(status: int, body: str) -> bool:
    if status not in (400, 401, 403, 500):
        return False
    blob = body.lower()
    return "vendor" in blob and ("invalid" in blob or "required" in blob)


def is_unavailable(status: int, body: str) -> bool:
    if status == 404:
        return True
    blob = body.lower()
    return any(
        phrase in blob
        for phrase in (
            "no sales",
            "not available",
            "no report",
            "there were no",
            "report is not available",
            "invalid date",
        )
    )


def is_skippable_report_day(status: int, body: str) -> bool:
    """A missing or not-yet-published day must not abort the rest of the range."""
    return is_unavailable(status, body) or is_date_format_error(status, body)


def is_date_format_error(status: int, body: str) -> bool:
    if status != 400:
        return False
    for err in error_details(status, body):
        source = ((err.get("source") or {}).get("parameter") or "").lower()
        detail = (err.get("detail") or "").lower()
        if "reportdate" in source or "report date" in detail or "reportdate" in detail:
            if "invalid" in detail or "not a valid" in detail or err.get("code"):
                return True
    return False


class NameGuard:
    """Drops a name when it is the same string as an offer code or similar cell."""

    def __init__(self) -> None:
        self._secrets: set[str] = set()

    def see_row(self, row: dict[str, str]) -> None:
        for key, value in row.items():
            if is_sensitive_header(key):
                text = value.strip()
                if text:
                    self._secrets.add(text)

    def name(self, value: str) -> str:
        text = safe_label(value)
        if text and text in self._secrets:
            return "[redacted]"
        return text


def mapped_row(raw: dict[str | None, str | None]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in raw.items():
        if key is None:
            continue
        out[norm_header(key)] = (value or "").strip()
    return out


def iter_tsv(text: str):
    if not text.strip():
        return
    sample = text.splitlines()[0]
    delimiter = "\t" if "\t" in sample else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    for raw in reader:
        yield mapped_row(raw)


def decode_report_body(body: bytes) -> str:
    raw = body
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return raw.decode("utf-8-sig")


def cell(row: dict[str, str], *names: str) -> str:
    for name in names:
        if name in row and row[name] != "":
            return row[name]
    return ""


def vendor_candidates_from_text(text: str, rejected: set[str]) -> list[str]:
    if "vendor" not in text.lower():
        return []
    labeled: list[str] = []
    for match in re.finditer(r"vendor(?:\s+numbers?)?.{0,80}", text, re.I | re.S):
        labeled.extend(EIGHT_DIGITS.findall(match.group(0)))
    pool = labeled or EIGHT_DIGITS.findall(text)
    found: list[str] = []
    for number in pool:
        if number in rejected or number in found or is_yyyymmdd(number):
            continue
        if number.strip("0") == "":
            continue
        found.append(number)
    return found


def vendors_in_filename(name: str) -> list[str]:
    found: list[str] = []
    for number in FILENAME_VENDOR.findall(name or ""):
        if number not in found and not is_yyyymmdd(number):
            found.append(number)
    if found:
        return found
    for number in EIGHT_DIGITS.findall(name or ""):
        if number not in found and not is_yyyymmdd(number) and number.strip("0"):
            found.append(number)
    return found


def report_dates(start: date, end: date) -> list[date]:
    if end < start:
        return []
    days: list[date] = []
    cursor = end
    while cursor >= start:
        days.append(cursor)
        cursor -= timedelta(days=1)
    return days


def newest_dates(days: list[date], count: int) -> list[date]:
    return sorted(days, reverse=True)[:count]


def date_variants(frequency: str, day: date) -> list[str]:
    if frequency == "DAILY":
        return [day.isoformat()]
    if frequency == "MONTHLY":
        return [f"{day.year:04d}-{day.month:02d}", day.replace(day=1).isoformat()]
    if frequency == "YEARLY":
        return [f"{day.year:04d}", date(day.year, 1, 1).isoformat()]
    raise ValueError(f"unknown frequency {frequency}")


def months_in_range(start: date, end: date) -> list[date]:
    found: list[date] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        found.append(date(year, month, 1))
        month += 1
        if month == 13:
            month = 1
            year += 1
    return found


def years_in_range(start: date, end: date) -> list[date]:
    return [date(year, 1, 1) for year in range(start.year, end.year + 1)]


def new_iap() -> dict:
    return {
        "units": Decimal(0),
        "proceeds": {},
        "promo_code_units": Decimal(0),
        "zero_price_units": Decimal(0),
        "paid_units": Decimal(0),
        "redemption_like_units": Decimal(0),
        # (customer currency, price per unit, proceeds currency, proceeds per unit, classification) -> units
        "prices": {},
    }


@dataclass
class SalesBucket:
    app_units: dict[str, int] = field(default_factory=dict)
    redownloads: dict[str, int] = field(default_factory=dict)
    updates: dict[str, int] = field(default_factory=dict)
    other_types: dict[str, int] = field(default_factory=dict)
    iap: dict[tuple[str, str, str], dict] = field(default_factory=dict)
    proceeds: dict[str, Decimal] = field(default_factory=dict)
    matched: int = 0
    skipped: int = 0
    unparsed: int = 0
    dates: set[date] = field(default_factory=set)

    def add_units(self, bucket: dict[str, int], product_type: str, units: int) -> None:
        bucket[product_type] = bucket.get(product_type, 0) + units


def sales_row_matches(row: dict[str, str], app_identifier: str, bundle: str) -> bool:
    apple = norm_id(cell(row, "apple identifier"))
    parent = norm_id(cell(row, "parent identifier"))
    sku = cell(row, "sku")
    if apple == app_identifier or parent == app_identifier:
        return True
    return sku == bundle or sku.startswith(bundle + ".")


def add_sales_row(
    bucket: SalesBucket,
    row: dict[str, str],
    app_identifier: str,
    bundle: str,
    names: NameGuard,
) -> None:
    names.see_row(row)
    if not sales_row_matches(row, app_identifier, bundle):
        bucket.skipped += 1
        return
    # True/false only. The Promo Code cell itself is never stored or printed.
    promo_present = any(
        value.strip() != ""
        for key, value in row.items()
        if "promo" in key and "code" in key
    )
    has_customer_price = "customer price" in row
    try:
        units = int(parse_decimal(cell(row, "units")))
        proceeds_each = parse_decimal(cell(row, "developer proceeds"))
        customer_price = parse_decimal(row["customer price"]) if has_customer_price else None
    except (InvalidOperation, ValueError):
        bucket.unparsed += 1
        return
    product_type = cell(row, "product type identifier").upper()
    currency = cell(row, "currency of proceeds") or "UNKNOWN"
    customer_currency = cell(row, "customer currency") or "UNKNOWN"
    amount = proceeds_each * units
    bucket.proceeds[currency] = bucket.proceeds.get(currency, Decimal(0)) + amount
    for raw_day in (cell(row, "end date"), cell(row, "begin date")):
        parsed = parse_report_date(raw_day)
        if parsed:
            bucket.dates.add(parsed)
            break
    bucket.matched += 1
    if product_type in IAP_TYPES:
        sku = names.name(cell(row, "sku"))
        title = names.name(cell(row, "title"))
        key = (sku, title, product_type)
        current = bucket.iap.setdefault(key, new_iap())
        current["units"] += units
        current["proceeds"][currency] = current["proceeds"].get(currency, Decimal(0)) + amount
        if promo_present:
            current["promo_code_units"] += units
        if has_customer_price and customer_price == 0:
            current["zero_price_units"] += units
        if promo_present or (has_customer_price and customer_price == 0):
            current["redemption_like_units"] += units
            classification = "promo_code_column" if promo_present else "zero_price"
        elif has_customer_price and customer_price is not None and customer_price > 0:
            current["paid_units"] += units
            classification = "paid"
        else:
            classification = "price_unknown"
        price_key = (
            customer_currency,
            number_text(customer_price) if customer_price is not None else "unknown",
            currency,
            number_text(proceeds_each),
            classification,
        )
        current["prices"][price_key] = current["prices"].get(price_key, Decimal(0)) + units
        return
    if product_type in APP_UNIT_TYPES:
        bucket.add_units(bucket.app_units, product_type, units)
    elif product_type in REDOWNLOAD_TYPES:
        bucket.add_units(bucket.redownloads, product_type, units)
    elif product_type in UPDATE_TYPES:
        bucket.add_units(bucket.updates, product_type, units)
    else:
        bucket.add_units(bucket.other_types, product_type or "BLANK", units)


def combine_sales(buckets: list[SalesBucket]) -> SalesBucket:
    total = SalesBucket()
    for bucket in buckets:
        for product_type, units in bucket.app_units.items():
            total.add_units(total.app_units, product_type, units)
        for product_type, units in bucket.redownloads.items():
            total.add_units(total.redownloads, product_type, units)
        for product_type, units in bucket.updates.items():
            total.add_units(total.updates, product_type, units)
        for product_type, units in bucket.other_types.items():
            total.add_units(total.other_types, product_type, units)
        for key, payload in bucket.iap.items():
            current = total.iap.setdefault(key, new_iap())
            current["units"] += payload["units"]
            current["promo_code_units"] += payload["promo_code_units"]
            current["zero_price_units"] += payload["zero_price_units"]
            current["paid_units"] += payload["paid_units"]
            current["redemption_like_units"] += payload["redemption_like_units"]
            for currency, amount in payload["proceeds"].items():
                current["proceeds"][currency] = (
                    current["proceeds"].get(currency, Decimal(0)) + amount
                )
            for price_key, units in payload["prices"].items():
                current["prices"][price_key] = (
                    current["prices"].get(price_key, Decimal(0)) + units
                )
        for currency, amount in bucket.proceeds.items():
            total.proceeds[currency] = total.proceeds.get(currency, Decimal(0)) + amount
        total.matched += bucket.matched
        total.skipped += bucket.skipped
        total.unparsed += bucket.unparsed
        total.dates.update(bucket.dates)
    return total


def app_row_matches(row: dict[str, str], app_identifier: str) -> bool:
    apple = norm_id(
        cell(row, "app apple id", "app apple identifier")
    )
    if not apple:
        return False
    return apple == app_identifier


@dataclass
class SubscriptionSnapshot:
    by_product: dict[str, dict[str, int]] = field(default_factory=dict)
    date: date | None = None
    matched: int = 0
    skipped: int = 0


def add_subscription_snapshot_row(
    snapshot: SubscriptionSnapshot,
    row: dict[str, str],
    app_identifier: str,
    names: NameGuard,
    row_date: date | None,
) -> None:
    names.see_row(row)
    if not app_row_matches(row, app_identifier):
        snapshot.skipped += 1
        return
    product = names.name(cell(row, "subscription name")) or "(unnamed subscription)"
    counts = snapshot.by_product.setdefault(product, {})
    for column in ACTIVE_COLUMNS:
        if column not in row:
            continue
        try:
            counts[column] = counts.get(column, 0) + int(parse_decimal(row[column]))
        except (InvalidOperation, ValueError):
            snapshot.skipped += 1
            return
    snapshot.matched += 1
    if row_date and (snapshot.date is None or row_date > snapshot.date):
        snapshot.date = row_date


@dataclass
class EventTotals:
    counts: dict[tuple[str, str, str], int] = field(default_factory=dict)
    dates: set[date] = field(default_factory=set)
    matched: int = 0
    skipped: int = 0


def add_event_row(
    totals: EventTotals,
    row: dict[str, str],
    app_identifier: str,
    names: NameGuard,
) -> None:
    names.see_row(row)
    if not app_row_matches(row, app_identifier):
        totals.skipped += 1
        return
    try:
        quantity = int(parse_decimal(cell(row, "quantity", "counts")))
    except (InvalidOperation, ValueError):
        totals.skipped += 1
        return
    product = names.name(cell(row, "subscription name")) or "(unnamed subscription)"
    event = safe_label(cell(row, "event", "event sub type")) or "(blank event)"
    offer_type = safe_label(cell(row, "subscription offer type")) or ""
    key = (product, event, offer_type)
    totals.counts[key] = totals.counts.get(key, 0) + quantity
    parsed = parse_report_date(cell(row, "event date", "date"))
    if parsed:
        totals.dates.add(parsed)
    totals.matched += 1


def trials_started(totals: EventTotals) -> list[tuple[str, str, str, int]]:
    found: list[tuple[str, str, str, int]] = []
    for (product, event, offer_type), quantity in sorted(totals.counts.items()):
        if event.lower() not in TRIAL_EVENTS:
            continue
        if offer_type.lower() in {"pay up front", "pay as you go"}:
            continue
        found.append((product, event, offer_type, quantity))
    return found


@dataclass
class RedemptionTotals:
    by_product: dict[str, int] = field(default_factory=dict)
    dates: set[date] = field(default_factory=set)
    matched: int = 0
    skipped: int = 0

    @property
    def total(self) -> int:
        return sum(self.by_product.values())


def add_redemption_row(
    totals: RedemptionTotals,
    row: dict[str, str],
    app_identifier: str,
    names: NameGuard,
) -> None:
    names.see_row(row)
    if not app_row_matches(row, app_identifier):
        totals.skipped += 1
        return
    try:
        count = int(parse_decimal(cell(row, "redemptions", "quantity", "counts")))
    except (InvalidOperation, ValueError):
        totals.skipped += 1
        return
    product = names.name(cell(row, "subscription name")) or "(unnamed subscription)"
    totals.by_product[product] = totals.by_product.get(product, 0) + count
    parsed = parse_report_date(cell(row, "date", "event date"))
    if parsed:
        totals.dates.add(parsed)
    totals.matched += 1


@dataclass
class SubscriberTotals:
    counts: dict[tuple[str, str], int] = field(default_factory=dict)
    date: date | None = None
    matched: int = 0
    skipped: int = 0


def aggregate_subscribers(
    rows: list[dict[str, str]],
    app_identifier: str,
    names: NameGuard,
) -> SubscriberTotals:
    dated: list[tuple[date | None, dict[str, str]]] = []
    for row in rows:
        names.see_row(row)
        dated.append((parse_report_date(cell(row, "event date", "date")), row))
    known = [item for item in dated if item[0] is not None]
    latest = max((item[0] for item in known), default=None)
    chosen = [row for day, row in dated if latest is None or day == latest]
    totals = SubscriberTotals(date=latest)
    seen_ids: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in chosen:
        if not app_row_matches(row, app_identifier):
            totals.skipped += 1
            continue
        product = names.name(cell(row, "subscription name")) or "(unnamed subscription)"
        offer_type = safe_label(cell(row, "subscription offer type")) or ""
        key = (product, offer_type)
        subscriber = cell(row, "subscriber id")
        if subscriber:
            if subscriber in seen_ids[key]:
                continue
            seen_ids[key].add(subscriber)
        totals.counts[key] = totals.counts.get(key, 0) + 1
        totals.matched += 1
    return totals


@dataclass
class FinanceTotals:
    proceeds: dict[str, Decimal] = field(default_factory=dict)
    dates: set[date] = field(default_factory=set)
    matched: int = 0
    skipped: int = 0
    unparsed: int = 0
    headers: tuple[str, ...] = ()


def add_finance_row(
    totals: FinanceTotals,
    row: dict[str, str],
    app_identifier: str,
    bundle: str,
    names: NameGuard,
) -> None:
    names.see_row(row)
    if not sales_row_matches(row, app_identifier, bundle) and not app_row_matches(
        row, app_identifier
    ):
        sku = cell(row, "vendor identifier", "sku")
        if not (sku == bundle or sku.startswith(bundle + ".")):
            totals.skipped += 1
            return
    currency = (
        cell(row, "partner share currency", "currency of proceeds", "currency")
        or "UNKNOWN"
    )
    try:
        if "extended partner share" in row and row["extended partner share"] != "":
            amount = parse_decimal(row["extended partner share"])
        else:
            amount = parse_decimal(cell(row, "partner share")) * parse_decimal(
                cell(row, "quantity", "units")
            )
    except (InvalidOperation, ValueError):
        totals.unparsed += 1
        return
    totals.proceeds[currency] = totals.proceeds.get(currency, Decimal(0)) + amount
    for raw_day in (cell(row, "end date"), cell(row, "start date"), cell(row, "begin date")):
        parsed = parse_report_date(raw_day)
        if parsed:
            totals.dates.add(parsed)
            break
    totals.matched += 1


def report_interest(name: str) -> str | None:
    low = name.lower()
    if "download" in low and "pre-order" not in low and "deletion" not in low:
        return "downloads"
    if "purchase" in low or "proceed" in low:
        return "purchases"
    if "subscription" in low or "subscriber" in low:
        return "subscriptions"
    return None


def prefer_standard(reports: list[dict]) -> list[dict]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for report in reports:
        kind = report_interest(str((report.get("attributes") or {}).get("name") or report.get("name") or ""))
        if kind:
            grouped[kind].append(report)
    chosen: list[dict] = []
    for group in grouped.values():
        standard = [
            report
            for report in group
            if "detailed" not in str((report.get("attributes") or {}).get("name") or report.get("name") or "").lower()
        ]
        chosen.extend(standard or group)
    return chosen


def report_name(report: dict) -> str:
    return str((report.get("attributes") or {}).get("name") or report.get("name") or "")


def is_snapshot_report(name: str) -> bool:
    low = name.lower()
    return "state" in low or low.startswith("subscription summary")


@dataclass
class AnalyticsTotals:
    groups: dict[tuple[str, ...], Decimal] = field(default_factory=dict)
    group_headers: tuple[str, ...] = ()
    proceeds: dict[str, Decimal] = field(default_factory=dict)
    proceeds_columns: tuple[str, ...] = ()
    dates: set[date] = field(default_factory=set)
    matched: int = 0
    skipped_sensitive_columns: tuple[str, ...] = ()
    headers: tuple[str, ...] = ()
    snapshot: bool = False


def aggregate_analytics(name: str, rows: list[dict[str, str]], names: NameGuard) -> AnalyticsTotals:
    totals = AnalyticsTotals(snapshot=is_snapshot_report(name))
    if not rows:
        return totals
    headers = tuple(rows[0].keys())
    totals.headers = headers
    totals.skipped_sensitive_columns = tuple(
        header for header in headers if is_sensitive_header(header)
    )
    group_headers = tuple(header for header in ANALYTICS_GROUP_COLUMNS if header in rows[0])
    # Name-like group columns go through the guard. Enums do not.
    count_header = next((header for header in ANALYTICS_COUNT_COLUMNS if header in rows[0]), "")
    date_header = next((header for header in ANALYTICS_DATE_COLUMNS if header in rows[0]), "")
    proceeds_columns = tuple(
        header for header in headers if "proceed" in header and not is_sensitive_header(header)
    )
    currency_header = next(
        (
            header
            for header in headers
            if header in {"currency", "proceeds currency", "currency of proceeds"}
        ),
        "",
    )
    totals.group_headers = group_headers
    totals.proceeds_columns = proceeds_columns
    usable = rows
    if totals.snapshot and date_header:
        parsed_dates = [parse_report_date(row.get(date_header, "")) for row in rows]
        known = [item for item in parsed_dates if item is not None]
        latest = max(known) if known else None
        if latest is not None:
            usable = [
                row
                for row, row_date in zip(rows, parsed_dates)
                if row_date == latest
            ]
            totals.dates.add(latest)
    for row in usable:
        names.see_row(row)
        if date_header and not totals.snapshot:
            parsed = parse_report_date(row.get(date_header, ""))
            if parsed:
                totals.dates.add(parsed)
        if not count_header:
            continue
        try:
            count = parse_decimal(row.get(count_header, ""))
        except InvalidOperation:
            continue
        labels: list[str] = []
        for header in group_headers:
            raw = row.get(header, "")
            if header in NAME_COLUMNS:
                labels.append(names.name(raw))
            else:
                labels.append(safe_label(raw))
        key = tuple(labels)
        totals.groups[key] = totals.groups.get(key, Decimal(0)) + count
        for header in proceeds_columns:
            try:
                amount = parse_decimal(row.get(header, ""))
            except InvalidOperation:
                continue
            currency = row.get(currency_header, "") if currency_header else ""
            label = f"{header}" + (f" {currency}" if currency else "")
            totals.proceeds[label] = totals.proceeds.get(label, Decimal(0)) + amount
        totals.matched += 1
    return totals


def type_breakdown(counts: dict[str, int]) -> str:
    if not counts:
        return "0"
    total = sum(counts.values())
    parts = ",".join(f"{key}:{counts[key]}" for key in sorted(counts))
    return f"{total} by_product_type={parts}"


def latest_date(dates: set[date]) -> str:
    if not dates:
        return "none"
    return max(dates).isoformat()


def render_sales(heading: str, source: str, bucket: SalesBucket, extra: list[str]) -> list[str]:
    lines = [f"{heading} source={source} latest_data_date={latest_date(bucket.dates)}"]
    lines.extend(extra)
    lines.append(
        "app_units="
        + type_breakdown(bucket.app_units)
        + " note=sales summary free-or-paid app units; this report does not split first-time downloads from redownloads"
    )
    lines.append("redownloads=" + type_breakdown(bucket.redownloads))
    lines.append("updates=" + type_breakdown(bucket.updates))
    lines.append(
        "download_counts "
        f"app_units={sum(bucket.app_units.values())} "
        f"redownloads={sum(bucket.redownloads.values())} "
        f"updates={sum(bucket.updates.values())} "
        "first_time_downloads=not_separated_in_SALES_SUMMARY"
    )
    if bucket.other_types:
        lines.append("other_product_types=" + type_breakdown(bucket.other_types))
    for sku, title, product_type in sorted(bucket.iap):
        payload = bucket.iap[(sku, title, product_type)]
        proceeds = " ".join(
            f"extended_proceeds_{currency}={number_text(amount)}"
            for currency, amount in sorted(payload["proceeds"].items())
        )
        lines.append(
            f"iap sku={sku} title={title} product_type={product_type} "
            f"units={number_text(payload['units'])} "
            f"promo_code_column_units={number_text(payload['promo_code_units'])} "
            f"zero_price_units={number_text(payload['zero_price_units'])} "
            f"paid_units={number_text(payload['paid_units'])} "
            f"redemption_like_units={number_text(payload['redemption_like_units'])} "
            f"{proceeds}".rstrip()
        )
        for price_key, units in sorted(payload["prices"].items()):
            customer_currency, price, proceeds_currency, proceeds_each, classification = price_key
            unit_count = Decimal(units)
            if price == "unknown":
                extended_price = "unknown"
            else:
                extended_price = number_text(Decimal(price) * unit_count)
            lines.append(
                f"iap_price sku={sku} title={title} product_type={product_type} "
                f"units={number_text(unit_count)} classification={classification} "
                f"customer_price_per_unit={price} customer_currency={customer_currency} "
                f"developer_proceeds_per_unit={proceeds_each} proceeds_currency={proceeds_currency} "
                f"extended_customer_price={extended_price} "
                f"extended_developer_proceeds={number_text(Decimal(proceeds_each) * unit_count)}"
            )
    if bucket.proceeds:
        for currency, amount in sorted(bucket.proceeds.items()):
            lines.append(f"proceeds_{currency}={number_text(amount)}")
    else:
        lines.append("proceeds_GBP=0")
    lines.append(
        f"rows_matched={bucket.matched} rows_other_apps={bucket.skipped} rows_unparsed={bucket.unparsed}"
    )
    return lines


def active_total(counts: dict[str, int]) -> int:
    return sum(
        value
        for key, value in counts.items()
        if key != "subscribers" and "billing retry" not in key and "grace period" not in key
    )


def render_snapshot(source: str, snapshot: SubscriptionSnapshot) -> list[str]:
    lines = [
        f"SUBSCRIPTION snapshot source={source} latest_data_date="
        f"{snapshot.date.isoformat() if snapshot.date else 'none'} "
        "note=latest day only; active counts are not summed across days"
    ]
    if not snapshot.by_product:
        lines.append("active_subscriptions=0")
    for product in sorted(snapshot.by_product):
        counts = snapshot.by_product[product]
        parts = " ".join(f"{key.replace(' ', '_')}={counts[key]}" for key in sorted(counts))
        lines.append(
            f"subscription={product} active_subscriptions={active_total(counts)} {parts}".rstrip()
        )
    lines.append(f"rows_matched={snapshot.matched} rows_other_apps={snapshot.skipped}")
    return lines


def render_events(source: str, totals: EventTotals) -> list[str]:
    lines = [
        f"SUBSCRIPTION_EVENT source={source} latest_data_date={latest_date(totals.dates)}"
    ]
    trial_rows = trials_started(totals)
    if not trial_rows:
        lines.append("trials_started=0")
    for product, event, offer_type, quantity in trial_rows:
        offer = f" offer_type={offer_type}" if offer_type else ""
        lines.append(
            f"trials_started={quantity} subscription={product} event={event}{offer}"
        )
    for (product, event, offer_type), quantity in sorted(totals.counts.items()):
        offer = f" offer_type={offer_type}" if offer_type else ""
        lines.append(f"event subscription={product} event={event}{offer} quantity={quantity}")
    lines.append(f"rows_matched={totals.matched} rows_other_apps={totals.skipped}")
    return lines


def render_redemptions(source: str, totals: RedemptionTotals) -> list[str]:
    redemption_dates = ",".join(day.isoformat() for day in sorted(totals.dates)) or "none"
    lines = [
        f"SUBSCRIPTION_OFFER_CODE_REDEMPTION source={source} "
        f"latest_data_date={latest_date(totals.dates)} redemption_dates={redemption_dates} "
        f"redemption_count={totals.total}"
    ]
    for product in sorted(totals.by_product):
        lines.append(
            f"redemption_count={totals.by_product[product]} subscription={product}"
        )
    lines.append(f"rows_matched={totals.matched} rows_other_apps={totals.skipped}")
    return lines


def render_subscribers(source: str, totals: SubscriberTotals) -> list[str]:
    lines = [
        "SUBSCRIBER source="
        f"{source} latest_data_date={totals.date.isoformat() if totals.date else 'none'} "
        "note=latest day only; subscriber ids are not printed"
    ]
    if not totals.counts:
        lines.append("subscribers=0")
    for product, offer_type in sorted(totals.counts):
        offer = f" offer_type={offer_type}" if offer_type else ""
        lines.append(
            f"subscribers={totals.counts[(product, offer_type)]} subscription={product}{offer}"
        )
    lines.append(f"rows_matched={totals.matched} rows_other_apps={totals.skipped}")
    return lines


def render_finance(source: str, totals: FinanceTotals) -> list[str]:
    lines = [f"FINANCE source={source} latest_data_date={latest_date(totals.dates)}"]
    if totals.proceeds:
        for currency, amount in sorted(totals.proceeds.items()):
            lines.append(f"proceeds_{currency}={number_text(amount)}")
    else:
        lines.append("proceeds_GBP=0")
    lines.append(
        f"rows_matched={totals.matched} rows_other_apps={totals.skipped} rows_unparsed={totals.unparsed}"
    )
    return lines


def render_analytics(name: str, category: str, granularity: str, totals: AnalyticsTotals, instances: int) -> list[str]:
    lines = [
        f"ANALYTICS report={name} category={category} granularity={granularity} "
        f"instances={instances} latest_data_date={latest_date(totals.dates)} "
        f"snapshot={str(totals.snapshot).lower()}"
    ]
    if totals.skipped_sensitive_columns:
        lines.append(
            "skipped_columns=" + ",".join(totals.skipped_sensitive_columns)
        )
    if not totals.groups and not totals.proceeds:
        lines.append("rows_matched=0")
        if totals.headers:
            lines.append("columns=" + ",".join(totals.headers))
        return lines
    header = ",".join(totals.group_headers) if totals.group_headers else "total"
    for key in sorted(totals.groups):
        label = " ".join(
            f"{totals.group_headers[index]}={key[index]}"
            for index in range(len(key))
            if key[index]
        )
        lines.append(f"count={number_text(totals.groups[key])} {label}".rstrip() + f" grouped_by={header}")
    for label, amount in sorted(totals.proceeds.items()):
        lines.append(f"proceeds {label}={number_text(amount)}")
    lines.append(f"rows_matched={totals.matched}")
    return lines


@dataclass
class HttpResult:
    status: int
    headers: dict[str, str]
    body: bytes
    network_error: str = ""

    def text(self, limit: int = 2000) -> str:
        raw = self.body
        if raw[:2] == b"\x1f\x8b" and len(raw) < 200_000:
            try:
                raw = gzip.decompress(raw)
            except OSError:
                return ""
        return raw.decode("utf-8", errors="replace")[:limit]

    def error(self) -> str:
        if self.network_error:
            return sanitize(f"status={self.status} network={self.network_error}")
        if self.body[:2] == b"\x1f\x8b":
            text = self.text()
            if text:
                return apple_error(self.status, text)
            return f"status={self.status} gzip_bytes={len(self.body)}"
        return apple_error(self.status, self.text())

    @property
    def ok(self) -> bool:
        return self.status == 200 and not self.network_error


class Client:
    def __init__(self) -> None:
        self.token = asc.fresh_token()
        self.issued = time.time()

    def refresh(self) -> None:
        self.token = asc.fresh_token()
        self.issued = time.time()

    def _headers(self, accept: str) -> dict[str, str]:
        if time.time() - self.issued > 8 * 60:
            self.refresh()
        return {"authorization": f"Bearer {self.token}", "accept": accept}

    def request(
        self,
        path: str,
        params: dict[str, str] | None = None,
        method: str = "GET",
        body: dict | None = None,
        accept: str = "application/json",
        retries: int = 2,
    ) -> HttpResult:
        result = self._once(path, params, method, body, accept)
        attempts = 0
        while attempts < retries and (
            result.status in (429, 500, 401) or result.network_error
        ):
            if result.status == 401:
                self.refresh()
            else:
                time.sleep(min(2**attempts, 8))
            result = self._once(path, params, method, body, accept)
            attempts += 1
        return result

    def _once(
        self,
        path: str,
        params: dict[str, str] | None,
        method: str,
        body: dict | None,
        accept: str,
    ) -> HttpResult:
        if path.startswith("https://"):
            url = path
        else:
            url = f"{asc.ASC_BASE}{path}"
            if params:
                url += "?" + urllib.parse.urlencode(params)
        data = None
        headers = self._headers(accept)
        if body is not None:
            data = json.dumps(body).encode()
            headers["content-type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                payload = response.read()
                header_map = {key.lower(): value for key, value in response.headers.items()}
                return HttpResult(response.status, header_map, payload)
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            header_map = {key.lower(): value for key, value in exc.headers.items()}
            return HttpResult(exc.code, header_map, payload)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            return HttpResult(0, {}, b"", network_error=f"{type(exc).__name__}: {reason}")

    def download_segment(self, url: str) -> HttpResult:
        request = urllib.request.Request(url, headers={"accept": "*/*"}, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                payload = response.read()
                header_map = {key.lower(): value for key, value in response.headers.items()}
                return HttpResult(response.status, header_map, payload)
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            if exc.code in (401, 403) and _apple_host(url):
                return self.request(url, accept="*/*", retries=1)
            header_map = {key.lower(): value for key, value in exc.headers.items()}
            return HttpResult(exc.code, header_map, payload)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            return HttpResult(0, {}, b"", network_error=f"{type(exc).__name__}: {reason}")


def _apple_host(url: str) -> bool:
    host = urllib.parse.urlparse(url).hostname or ""
    return host == "api.appstoreconnect.apple.com" or host.endswith(".apple.com")


def content_disposition(headers: dict[str, str]) -> str:
    return headers.get("content-disposition", "")


def delete_temp_key() -> None:
    raw = os.environ.get("APP_STORE_CONNECT_API_KEY_PATH", "").strip()
    if not raw:
        return
    path = Path(raw)
    if not path.is_absolute():
        path = asc.ROOT / path
    try:
        if path.is_file() and path.suffix == ".p8":
            path.unlink()
            print(f"deleted temp key file {path.name}", flush=True)
    except OSError as exc:
        print(f"could not delete temp key file {path.name}: {exc}", file=sys.stderr)


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set")
    return value


def load_rows(result: HttpResult) -> list[dict[str, str]]:
    if not result.ok:
        return []
    text = decode_report_body(result.body)
    if text.lstrip().startswith("{"):
        return []
    return list(iter_tsv(text))


def distinct_errors(errors: list[str]) -> list[str]:
    counts: dict[str, int] = {}
    for error in errors:
        counts[error] = counts.get(error, 0) + 1
    return [f"{error} days={count}" for error, count in counts.items()]


@dataclass
class ReportFetch:
    source: str
    version: str
    days: dict[date, list[dict[str, str]]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    stopped: str = ""
    filenames: list[str] = field(default_factory=list)


def sales_params(
    report_type: str,
    frequency: str,
    vendor: str,
    version: str,
    report_date: str | None,
) -> dict[str, str]:
    params = {
        "filter[frequency]": frequency,
        "filter[reportType]": report_type,
        "filter[reportSubType]": SALES_SUBTYPE[report_type],
        "filter[vendorNumber]": vendor,
        "filter[version]": version,
    }
    if report_date:
        params["filter[reportDate]"] = report_date
    return params


def fetch_family(
    client: Client,
    report_type: str,
    frequency: str,
    vendor: str,
    days: list[date],
) -> ReportFetch:
    versions = list(SALES_VERSIONS[report_type])
    version_index = 0
    base = f"{report_type}/{SALES_SUBTYPE[report_type]}/{frequency}"
    fetch = ReportFetch(source=base, version=versions[0])
    # Apple answers "Invalid vendor number" for a subscription report on a
    # day that is not published yet. That is not a wrong vendor once SALES
    # for the same number has succeeded, so try the other accepted versions
    # and keep walking days. Stop only if two days in a row reject every version.
    consecutive_vendor_days = 0

    def finish() -> ReportFetch:
        fetch.source = f"{base}/{fetch.version}"
        return fetch

    for day in days:
        variants = date_variants(frequency, day)
        variant_index = 0
        while True:
            version = versions[version_index]
            report_date = variants[variant_index]
            result = client.request(
                "/v1/salesReports",
                sales_params(report_type, frequency, vendor, version, report_date),
                accept="application/a-gzip",
            )
            fetch.version = version
            disposition = content_disposition(result.headers)
            if disposition:
                fetch.filenames.append(disposition)
            if result.ok:
                consecutive_vendor_days = 0
                try:
                    rows = load_rows(result)
                except (OSError, UnicodeError, gzip.BadGzipFile) as exc:
                    fetch.errors.append(f"{report_date} decode {type(exc).__name__}")
                    break
                if not rows and result.text().lstrip().startswith("{"):
                    fetch.errors.append(f"{report_date} {result.error()}")
                    break
                fetch.days[day] = rows
                break
            body = result.text()
            misleading_vendor = report_type != "SALES" and is_vendor_error(result.status, body)
            if (is_version_error(result.status, body) or misleading_vendor) and version_index + 1 < len(versions):
                version_index += 1
                continue
            message = f"{report_date} {result.error()}"
            if frequency == "DAILY" and is_skippable_report_day(result.status, body):
                fetch.errors.append(message)
                consecutive_vendor_days = 0
                break
            if is_date_format_error(result.status, body) and variant_index + 1 < len(variants):
                variant_index += 1
                continue
            if frequency != "DAILY" and is_unavailable(result.status, body):
                fetch.errors.append(message)
                break
            if misleading_vendor and frequency == "DAILY":
                fetch.errors.append(message)
                consecutive_vendor_days += 1
                version_index = 0
                if consecutive_vendor_days >= 2:
                    fetch.stopped = message + " repeated on a second day"
                    return finish()
                break
            fetch.errors.append(message)
            fetch.stopped = message
            return finish()
    return finish()



def _vendor_fields(body: bytes) -> list[str]:
    try:
        payload = json.loads(body.decode("utf-8", errors="replace")[:20000] or "{}")
    except json.JSONDecodeError:
        return []
    found: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if "vendor" in key.lower() and isinstance(value, (str, int)):
                    text = str(value).strip()
                    if re.fullmatch(r"\d{8}", text) and not is_yyyymmdd(text):
                        found.append(text)
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node[:20]:
                walk(item)

    walk(payload)
    return found


def discover_vendor_lines(
    client: Client, app_identifier: str, since: date
) -> tuple[list[str], list[str]]:
    """Return readout lines and candidate vendor numbers. Report bodies are discarded."""
    lines: list[str] = []
    rejected = {"0", "00000000", "99999999"}
    candidates: list[str] = []
    day = since.isoformat()
    month = f"{since.year:04d}-{since.month:02d}"
    probes: list[tuple[str, dict[str, str] | None, str]] = [
        (
            "/v1/salesReports",
            {
                "filter[frequency]": "DAILY",
                "filter[reportType]": "SALES",
                "filter[reportSubType]": "SUMMARY",
                "filter[version]": "1_0",
                "filter[reportDate]": day,
            },
            "vendorNumber=(omitted)",
        ),
        (
            "/v1/salesReports",
            {
                "filter[frequency]": "DAILY",
                "filter[reportType]": "SALES",
                "filter[reportSubType]": "SUMMARY",
                "filter[version]": "1_0",
                "filter[reportDate]": day,
                "filter[vendorNumber]": "",
            },
            "vendorNumber=(blank)",
        ),
        (
            "/v1/salesReports",
            {
                "filter[frequency]": "DAILY",
                "filter[reportType]": "SALES",
                "filter[reportSubType]": "SUMMARY",
                "filter[version]": "1_0",
                "filter[reportDate]": day,
                "filter[vendorNumber]": "0",
            },
            "vendorNumber=0",
        ),
        (
            "/v1/salesReports",
            {
                "filter[frequency]": "DAILY",
                "filter[reportType]": "SALES",
                "filter[reportSubType]": "SUMMARY",
                "filter[version]": "1_0",
                "filter[reportDate]": day,
                "filter[vendorNumber]": "00000000",
            },
            "vendorNumber=00000000",
        ),
        (
            "/v1/salesReports",
            {
                "filter[frequency]": "DAILY",
                "filter[reportType]": "SALES",
                "filter[reportSubType]": "SUMMARY",
                "filter[version]": "1_0",
                "filter[reportDate]": day,
                "filter[vendorNumber]": "99999999",
            },
            "vendorNumber=99999999",
        ),
        (
            "/v1/financeReports",
            {
                "filter[regionCode]": "ZZ",
                "filter[reportDate]": month,
                "filter[reportType]": "FINANCIAL",
            },
            "vendorNumber=(omitted) region=ZZ",
        ),
        (
            "/v1/financeReports",
            {
                "filter[regionCode]": "GB",
                "filter[reportDate]": month,
                "filter[reportType]": "FINANCIAL",
                "filter[vendorNumber]": "",
            },
            "vendorNumber=(blank) region=GB",
        ),
        (
            "/v1/financeReports",
            {
                "filter[regionCode]": "GB",
                "filter[reportDate]": month,
                "filter[reportType]": "FINANCIAL",
                "filter[vendorNumber]": "0",
            },
            "vendorNumber=0 region=GB",
        ),
        (f"/v1/apps/{app_identifier}", None, "app resource"),
        ("/v1/users", {"limit": "1"}, "users limit=1"),
    ]

    def take(number: str, source: str) -> None:
        if number in rejected or number in candidates or is_yyyymmdd(number):
            return
        candidates.append(number)
        lines.append(f"vendor_candidate={number} source={source}")

    for path, params, label in probes:
        result = client.request(path, params, accept="application/a-gzip, application/json")
        if result.ok:
            lines.append(f"probe {path} {label} -> status=200")
            for number in vendors_in_filename(content_disposition(result.headers)):
                take(number, "content-disposition")
            continue
        lines.append(f"probe {path} {label} -> {result.error()}")
        for number in vendor_candidates_from_text(result.text(), rejected):
            take(number, "error-body")
        for number in vendors_in_filename(content_disposition(result.headers)):
            take(number, "content-disposition")
        for number in _vendor_fields(result.body):
            take(number, path)
    return lines, candidates


def confirm_vendor(client: Client, candidates: list[str], since: date) -> tuple[str, list[str]]:
    lines: list[str] = []
    for vendor in candidates[:5]:
        result = client.request(
            "/v1/salesReports",
            sales_params("SALES", "DAILY", vendor, "1_0", since.isoformat()),
            accept="application/a-gzip",
        )
        if result.ok:
            lines.append(f"vendor_confirmed={vendor} status=200")
            for number in vendors_in_filename(content_disposition(result.headers)):
                if number != vendor:
                    lines.append(f"vendor_filename={number}")
            return vendor, lines
        body = result.text()
        lines.append(f"vendor_check={vendor} -> {result.error()}")
        if is_unavailable(result.status, body):
            lines.append(f"vendor_confirmed={vendor} status={result.status} no rows for {since.isoformat()}")
            return vendor, lines
        if is_auth_error(result.status, body):
            lines.append(
                f"vendor_unconfirmed={vendor} sales access denied; not trying further candidates"
            )
            return "", lines
    if candidates:
        lines.append("vendor_confirmed=none")
    else:
        lines.append("vendor_confirmed=none no candidate in probe responses")
    return "", lines


def fill_sales(bucket: SalesBucket, rows: list[dict[str, str]], app_identifier: str, bundle: str, names: NameGuard) -> None:
    for row in rows:
        add_sales_row(bucket, row, app_identifier, bundle, names)


def run() -> int:
    since = datetime.strptime(require_env("READOUT_SINCE"), "%Y-%m-%d").date()
    expected = require_env("APPLE_APP_ID")
    last_n = int(os.environ.get("READOUT_LAST_DAYS", "7") or "7")
    today = date.today()
    if (today - since).days > 400:
        raise RuntimeError("READOUT_SINCE is more than 400 days ago")
    bundle = asc.app_bundle_id(asc.PBXPROJ.read_text())
    client = Client()
    identifier = asc.app_id(client.token, bundle)
    print("READOUT BEGIN", flush=True)
    print(f"app_bundle={bundle} app_id={identifier} expected_app_id={expected}", flush=True)
    if identifier != expected:
        raise RuntimeError(
            f"bundle {bundle} resolved to app id {identifier}, expected {expected}"
        )
    print(f"window_since={since.isoformat()} window_through={today.isoformat()} last_days={last_n}", flush=True)

    vendor = os.environ.get("READOUT_VENDOR_NUMBER", "").strip()
    if vendor:
        if not re.fullmatch(r"\d{6,10}", vendor):
            raise RuntimeError("READOUT_VENDOR_NUMBER must be the numeric vendor number")
        print(f"vendor_number={vendor} source=READOUT_VENDOR_NUMBER", flush=True)
    else:
        print("VENDOR DISCOVERY", flush=True)
        probe_lines, candidates = discover_vendor_lines(client, identifier, since)
        for line in probe_lines:
            print(line, flush=True)
        vendor, confirm_lines = confirm_vendor(client, candidates, since)
        for line in confirm_lines:
            print(line, flush=True)

    names = NameGuard()
    if vendor:
        _sales_section(client, vendor, identifier, bundle, since, today, last_n, names)
        _finance_section(client, vendor, identifier, bundle, since, today, names)
    else:
        print(
            "SALES skipped reason=vendor number was not confirmed "
            "source=GET /v1/salesReports",
            flush=True,
        )
        print(
            "SUBSCRIPTION skipped reason=vendor number was not confirmed "
            "source=GET /v1/salesReports",
            flush=True,
        )
        print(
            "FINANCE skipped reason=vendor number was not confirmed "
            "source=GET /v1/financeReports",
            flush=True,
        )

    _analytics_section(client, identifier)
    print("READOUT END", flush=True)
    return 0


def _print_day_errors(fetch: ReportFetch) -> None:
    if not fetch.errors and not fetch.stopped:
        return
    print(f"{fetch.source} errors:", flush=True)
    for line in distinct_errors(fetch.errors):
        print(line, flush=True)
    if fetch.stopped:
        print(f"stopped {fetch.stopped}", flush=True)


def _sales_section(
    client: Client,
    vendor: str,
    identifier: str,
    bundle: str,
    since: date,
    today: date,
    last_n: int,
    names: NameGuard,
) -> None:
    days = report_dates(since, today)
    print(f"SALES vendor_number={vendor}", flush=True)
    daily = fetch_family(client, "SALES", "DAILY", vendor, days)
    by_day: dict[date, SalesBucket] = {}
    for day, rows in daily.days.items():
        bucket = SalesBucket()
        fill_sales(bucket, rows, identifier, bundle, names)
        by_day[day] = bucket
    available = sorted(by_day)
    last = newest_dates(available, last_n)
    lifetime = combine_sales([by_day[day] for day in available])
    recent = combine_sales([by_day[day] for day in last])
    recent_label = ",".join(day.isoformat() for day in sorted(last)) or "none"
    for line in render_sales(
        f"SALES SUMMARY DAILY last_{last_n}_available",
        daily.source,
        recent,
        [
            f"report_dates={recent_label}",
            f"available_days={len(available)}",
            "note=last 7 dates for which a daily SALES SUMMARY file was returned",
        ],
    ):
        print(line, flush=True)
    for line in render_sales(
        "SALES SUMMARY DAILY lifetime",
        daily.source,
        lifetime,
        [
            f"since={since.isoformat()}",
            "report_dates=" + ",".join(day.isoformat() for day in available),
            "note=sum of available daily reports; monthly and yearly are printed separately and are not added here",
        ],
    ):
        print(line, flush=True)
    _print_day_errors(daily)

    for month in months_in_range(since, today):
        fetched = fetch_family(client, "SALES", "MONTHLY", vendor, [month])
        bucket = SalesBucket()
        for rows in fetched.days.values():
            fill_sales(bucket, rows, identifier, bundle, names)
        for line in render_sales(
            f"SALES SUMMARY MONTHLY {month.year:04d}-{month.month:02d}",
            fetched.source,
            bucket,
            [],
        ):
            print(line, flush=True)
        _print_day_errors(fetched)
    for year in years_in_range(since, today):
        fetched = fetch_family(client, "SALES", "YEARLY", vendor, [year])
        bucket = SalesBucket()
        for rows in fetched.days.values():
            fill_sales(bucket, rows, identifier, bundle, names)
        for line in render_sales(
            f"SALES SUMMARY YEARLY {year.year}",
            fetched.source,
            bucket,
            [],
        ):
            print(line, flush=True)
        _print_day_errors(fetched)

    _subscription_reports(client, vendor, identifier, since, today, names)


def _subscription_reports(
    client: Client,
    vendor: str,
    identifier: str,
    since: date,
    today: date,
    names: NameGuard,
) -> None:
    days = report_dates(since, today)
    families = (
        ("SUBSCRIPTION", _consume_subscription),
        ("SUBSCRIPTION_EVENT", _consume_events),
        ("SUBSCRIBER", _consume_subscribers),
        ("SUBSCRIPTION_OFFER_CODE_REDEMPTION", _consume_redemptions),
    )
    for report_type, consumer in families:
        fetched = fetch_family(client, report_type, "DAILY", vendor, days)
        consumer(fetched, identifier, names)
        _print_day_errors(fetched)


def _consume_subscription(fetched: ReportFetch, identifier: str, names: NameGuard) -> None:
    latest_day = max(fetched.days) if fetched.days else None
    snapshot = SubscriptionSnapshot()
    if latest_day is not None:
        for row in fetched.days[latest_day]:
            row_date = parse_report_date(cell(row, "event date", "date", "begin date", "end date"))
            add_subscription_snapshot_row(
                snapshot, row, identifier, names, row_date or latest_day
            )
        snapshot.date = snapshot.date or latest_day
    for line in render_snapshot(fetched.source, snapshot):
        print(line, flush=True)


def _consume_events(fetched: ReportFetch, identifier: str, names: NameGuard) -> None:
    totals = EventTotals()
    for rows in fetched.days.values():
        for row in rows:
            add_event_row(totals, row, identifier, names)
    for line in render_events(fetched.source, totals):
        print(line, flush=True)


def _consume_subscribers(fetched: ReportFetch, identifier: str, names: NameGuard) -> None:
    latest_day = max(fetched.days) if fetched.days else None
    rows = fetched.days.get(latest_day, []) if latest_day else []
    totals = aggregate_subscribers(rows, identifier, names)
    if totals.date is None and latest_day is not None:
        totals.date = latest_day
    for line in render_subscribers(fetched.source, totals):
        print(line, flush=True)


def _consume_redemptions(fetched: ReportFetch, identifier: str, names: NameGuard) -> None:
    totals = RedemptionTotals()
    for rows in fetched.days.values():
        for row in rows:
            add_redemption_row(totals, row, identifier, names)
    for line in render_redemptions(fetched.source, totals):
        print(line, flush=True)


def _finance_section(
    client: Client,
    vendor: str,
    identifier: str,
    bundle: str,
    since: date,
    today: date,
    names: NameGuard,
) -> None:
    periods = []
    for month in months_in_range(since, today):
        periods.append(f"{month.year:04d}-{month.month:02d}")
    previous = since - timedelta(days=since.day)
    previous_label = f"{previous.year:04d}-{previous.month:02d}"
    if previous_label not in periods:
        periods.append(previous_label)
    for region in ("GB", "ZZ"):
        for period in periods:
            params = {
                "filter[regionCode]": region,
                "filter[reportDate]": period,
                "filter[reportType]": "FINANCIAL",
                "filter[vendorNumber]": vendor,
            }
            result = client.request("/v1/financeReports", params, accept="application/a-gzip")
            source = f"FINANCIAL/{region}/{period}"
            if not result.ok:
                print(f"FINANCE source={source} {result.error()}", flush=True)
                continue
            rows = load_rows(result)
            totals = FinanceTotals(headers=tuple(rows[0].keys()) if rows else ())
            if rows and not any(
                key in rows[0]
                for key in (
                    "apple identifier",
                    "parent identifier",
                    "sku",
                    "vendor identifier",
                    "app apple id",
                )
            ):
                print(
                    f"FINANCE source={source} status=200 columns="
                    + ",".join(rows[0].keys())
                    + " note=no app identifier column; proceeds not summed",
                    flush=True,
                )
                continue
            for row in rows:
                add_finance_row(totals, row, identifier, bundle, names)
            for line in render_finance(source, totals):
                print(line, flush=True)


def _analytics_section(client: Client, identifier: str) -> None:
    print("ANALYTICS", flush=True)
    client.refresh()
    try:
        existing, _ = asc.collect_resources(
            client.token,
            f"/v1/apps/{identifier}/analyticsReportRequests",
            {"filter[accessType]": "ONGOING", "limit": "200"},
        )
    except asc.ASCHTTPError as exc:
        print(
            f"analyticsReportRequests list failed status={exc.code} {sanitize(exc.body)}",
            flush=True,
        )
        print(
            "analyticsReportRequest id=none data_ready=unavailable until the list call succeeds",
            flush=True,
        )
        return
    created = False
    active = [
        item
        for item in existing
        if not (item.get("attributes") or {}).get("stoppedDueToInactivity")
    ]
    chosen = (active or existing)
    request_id = ""
    if chosen:
        request_id = str(chosen[0].get("id") or "")
        attrs = chosen[0].get("attributes") or {}
        print(
            f"analyticsReportRequest id={request_id} accessType={attrs.get('accessType')} "
            f"stoppedDueToInactivity={attrs.get('stoppedDueToInactivity')} created=no",
            flush=True,
        )
        for extra in chosen[1:]:
            extra_attrs = extra.get("attributes") or {}
            print(
                f"analyticsReportRequest extra id={extra.get('id')} "
                f"stoppedDueToInactivity={extra_attrs.get('stoppedDueToInactivity')}",
                flush=True,
            )
    else:
        try:
            payload = asc.asc_request(
                client.token,
                "/v1/analyticsReportRequests",
                method="POST",
                body={
                    "data": {
                        "type": "analyticsReportRequests",
                        "attributes": {"accessType": "ONGOING"},
                        "relationships": {
                            "app": {"data": {"type": "apps", "id": identifier}}
                        },
                    }
                },
            )
        except asc.ASCHTTPError as exc:
            print(
                f"analyticsReportRequest create failed status={exc.code} {sanitize(exc.body)}",
                flush=True,
            )
            print(
                "analyticsReportRequest id=none data_ready=unavailable until a request exists",
                flush=True,
            )
            return
        data = payload.get("data") or {}
        request_id = str(data.get("id") or "")
        attrs = data.get("attributes") or {}
        created = True
        print(
            f"analyticsReportRequest id={request_id} accessType={attrs.get('accessType') or 'ONGOING'} "
            f"stoppedDueToInactivity={attrs.get('stoppedDueToInactivity')} created=yes",
            flush=True,
        )
    if not request_id:
        print("analyticsReportRequest id=none", flush=True)
        return
    client.refresh()
    try:
        reports, _ = asc.collect_resources(
            client.token,
            f"/v1/analyticsReportRequests/{request_id}/reports",
            {"limit": "200"},
        )
    except asc.ASCHTTPError as exc:
        print(
            f"analytics reports list failed request={request_id} status={exc.code} {sanitize(exc.body)}",
            flush=True,
        )
        _print_ready(request_id, created, instances=0)
        return
    category_counts: dict[str, int] = defaultdict(int)
    for report in reports:
        attrs = report.get("attributes") or {}
        category = str(attrs.get("category") or "")
        category_counts[category] += 1
        name = str(attrs.get("name") or "")
        if category in {"COMMERCE", "APP_USAGE", "APP_STORE_ENGAGEMENT"} or report_interest(name):
            print(
                f"analytics listed name={name} category={category} id={report.get('id')}",
                flush=True,
            )
    for category in sorted(category_counts):
        if category not in {"COMMERCE", "APP_USAGE", "APP_STORE_ENGAGEMENT"}:
            print(
                f"analytics other_category {category} count={category_counts[category]}",
                flush=True,
            )
    selected = prefer_standard(reports)
    if not selected:
        print(
            f"analytics selected=none request={request_id} listed={len(reports)}",
            flush=True,
        )
        _print_ready(request_id, created, instances=0)
        return
    total_instances = 0
    names = NameGuard()
    for report in selected:
        name = report_name(report)
        category = str((report.get("attributes") or {}).get("category") or "")
        report_id = str(report.get("id") or "")
        granularity, instances, instance_error = _instances(client, report_id)
        if instance_error:
            print(
                f"ANALYTICS report={name} category={category} {instance_error}",
                flush=True,
            )
            continue
        total_instances += len(instances)
        if not instances:
            print(
                f"ANALYTICS report={name} category={category} granularity={granularity} "
                f"instances=0 latest_data_date=none",
                flush=True,
            )
            continue
        rows: list[dict[str, str]] = []
        segment_errors: list[str] = []
        for instance in instances:
            instance_id = str(instance.get("id") or "")
            try:
                segments, _ = asc.collect_resources(
                    client.token,
                    f"/v1/analyticsReportInstances/{instance_id}/segments",
                    {"limit": "200"},
                )
            except asc.ASCHTTPError as exc:
                segment_errors.append(
                    f"instance={instance_id} status={exc.code} {sanitize(exc.body)}"
                )
                continue
            for segment in segments:
                url = str((segment.get("attributes") or {}).get("url") or "")
                if not url:
                    segment_errors.append(f"instance={instance_id} segment missing url")
                    continue
                downloaded = client.download_segment(url)
                if not downloaded.ok:
                    segment_errors.append(
                        f"instance={instance_id} segment {downloaded.error()}"
                    )
                    continue
                try:
                    rows.extend(load_rows(downloaded))
                except (OSError, UnicodeError, gzip.BadGzipFile) as exc:
                    segment_errors.append(
                        f"instance={instance_id} segment decode {type(exc).__name__}"
                    )
        totals = aggregate_analytics(name, rows, names)
        for line in render_analytics(name, category, granularity, totals, len(instances)):
            print(line, flush=True)
        for error in segment_errors:
            print(f"ANALYTICS report={name} segment_error {error}", flush=True)
    _print_ready(request_id, created, total_instances)


def _instances(client: Client, report_id: str) -> tuple[str, list[dict], str]:
    client.refresh()
    last_error = ""
    for granularity in ("DAILY", "MONTHLY", "WEEKLY"):
        try:
            instances, _ = asc.collect_resources(
                client.token,
                f"/v1/analyticsReports/{report_id}/instances",
                {"filter[granularity]": granularity, "limit": "200"},
            )
        except asc.ASCHTTPError as exc:
            last_error = f"instances status={exc.code} {sanitize(exc.body)}"
            return granularity, [], last_error
        if instances:
            return granularity, instances, ""
    return "DAILY", [], last_error


def _print_ready(request_id: str, created: bool, instances: int) -> None:
    if instances:
        print(
            f"analyticsReportRequest id={request_id} instances={instances} "
            "data_ready=rows above; a day is complete about two days after it "
            "for downloads and about three days after it for subscription events",
            flush=True,
        )
        return
    when = "about 24-48 hours after this request" if created else "about 24-48 hours after the request was created"
    print(
        f"analyticsReportRequest id={request_id} instances=0 "
        f"data_ready=no instances yet. Apple generates the first ONGOING report {when}. "
        "Download data for a day is complete about two days after that day; "
        "subscription events about three days after. Re-run the Sales readout workflow to poll this request.",
        flush=True,
    )


def main() -> int:
    try:
        return run()
    except Exception as exc:
        print(f"READOUT FAILED {type(exc).__name__}: {sanitize(str(exc))}", flush=True)
        return 1
    finally:
        delete_temp_key()


if __name__ == "__main__":
    sys.exit(main())
