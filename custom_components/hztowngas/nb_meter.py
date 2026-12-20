"""Pure normalization and persistence helpers for TownGas NB meter data."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, timedelta
import re
from typing import Any

from .const import NB_DAILY_ATTRIBUTE_LIMIT, NB_DAILY_CACHE_LIMIT

_AMOUNT_CLEANUP = re.compile(r"[,\s¥￥元]")


def _as_number(value: Any, precision: int = 2) -> float | None:
    """Parse a numeric string/number safely, returning None for empty/invalid values."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return round(float(value), precision)
    text = _AMOUNT_CLEANUP.sub("", str(value))
    if not text or text in {"-", "--", "暂无"}:
        return None
    try:
        return round(float(text), precision)
    except ValueError:
        return None


def _pick(data: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in data and data[key] not in (None, ""):
            return data[key]
    return None


def _normalize_date(value: Any) -> str | None:
    """Normalize a date string to ISO YYYY-MM-DD."""
    if value in (None, ""):
        return None
    digits = re.sub(r"\D", "", str(value))
    if len(digits) < 8:
        return None
    return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"


def normalize_nb_daily_rows(value: Any) -> list[dict[str, Any]]:
    """Normalize rows from queryNbuserRecordreport or a persisted cache."""
    raw: Any = value
    if isinstance(value, Mapping):
        raw = value.get("datas", value.get("dailyUsage", []))
    if not isinstance(raw, list):
        return []

    rows: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        date = _normalize_date(
            _pick(item, "reportDate", "date", "readingDate", "report_date")
        )
        gas_usage = _as_number(
            _pick(item, "gasVolume", "gas_usage_m3", "gasUsage", "amount", "usage"),
            2,
        )
        if date is None or gas_usage is None:
            continue
        unit_price = _as_number(
            _pick(item, "price", "unitPrice", "unit_price_cny_per_m3"),
            4,
        )
        begin_reading = _as_number(
            _pick(item, "beginReading", "startReading", "begin_reading_m3"),
            2,
        )
        end_reading = _as_number(
            _pick(item, "endReading", "currentReading", "end_reading_m3"),
            2,
        )
        row: dict[str, Any] = {
            "date": date,
            "gas_usage_m3": gas_usage,
        }
        if unit_price is not None:
            row["unit_price_cny_per_m3"] = unit_price
        if begin_reading is not None:
            row["begin_reading_m3"] = begin_reading
        if end_reading is not None:
            row["end_reading_m3"] = end_reading
        rows.append(row)

    rows.sort(key=lambda r: r["date"])
    return rows


def merge_nb_daily_rows(
    fresh_rows: Iterable[Mapping[str, Any]],
    cached_rows: Iterable[Mapping[str, Any]],
    *,
    limit: int = NB_DAILY_CACHE_LIMIT,
) -> list[dict[str, Any]]:
    """Merge daily NB readings by date, with fresh rows taking precedence."""
    merged: dict[str, dict[str, Any]] = {}
    for source in (cached_rows, fresh_rows):
        for row in source:
            if not isinstance(row, Mapping):
                continue
            date = _normalize_date(row.get("date") or row.get("reportDate"))
            if date is None:
                continue
            combined = dict(merged.get(date, {}))
            for key, val in row.items():
                if key == "date":
                    continue
                if val not in (None, "", []):
                    combined[key] = val
            combined["date"] = date
            merged[date] = combined

    ordered = [merged[d] for d in sorted(merged)]
    return ordered[-limit:]


def nb_daily_from_store(
    payload: Any,
    *,
    limit: int = NB_DAILY_CACHE_LIMIT,
) -> list[dict[str, Any]]:
    """Extract normalized daily NB usage rows from a Home Assistant Store payload."""
    rows = normalize_nb_daily_rows(payload)
    return rows[-limit:]


def nb_daily_for_attributes(
    rows: Iterable[Mapping[str, Any]],
    *,
    limit: int = NB_DAILY_ATTRIBUTE_LIMIT,
) -> list[dict[str, Any]]:
    """Return compact ascending daily NB rows suitable for entity attributes/charts."""
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping) or not row.get("date"):
            continue
        usage = row.get("gas_usage_m3")
        price = row.get("unit_price_cny_per_m3")
        item: dict[str, Any] = {
            "date": row["date"],
            "gas_usage_m3": usage,
        }
        if price is not None:
            item["unit_price_cny_per_m3"] = price
        if isinstance(usage, (int, float)) and isinstance(price, (int, float)):
            item["estimated_cost_cny"] = round(float(usage) * float(price), 2)
        if row.get("begin_reading_m3") is not None:
            item["begin_reading_m3"] = row["begin_reading_m3"]
        if row.get("end_reading_m3") is not None:
            item["end_reading_m3"] = row["end_reading_m3"]
        out.append(item)
    out.sort(key=lambda r: str(r["date"]))
    return out[-limit:]


def _row_cost(row: Mapping[str, Any]) -> float | None:
    cost = row.get("estimated_cost_cny")
    if isinstance(cost, (int, float)):
        return float(cost)
    usage = row.get("gas_usage_m3")
    price = row.get("unit_price_cny_per_m3")
    if isinstance(usage, (int, float)) and isinstance(price, (int, float)):
        return round(float(usage) * float(price), 2)
    return None


def _parse_iso_date(value: Any) -> date | None:
    norm = _normalize_date(value)
    if not norm:
        return None
    try:
        return date.fromisoformat(norm)
    except ValueError:
        return None


def summarize_nb_daily_usage(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Summarize ascending NB daily rows into yesterday, 7d, 30d, and month rollups."""
    dated_rows: list[tuple[date, Mapping[str, Any]]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        parsed = _parse_iso_date(row.get("date"))
        if parsed is not None:
            dated_rows.append((parsed, row))

    if not dated_rows:
        return {
            "yesterday_date": None,
            "yesterday_usage_m3": None,
            "yesterday_cost_cny": None,
            "recent_7d_usage_m3": None,
            "recent_7d_cost_cny": None,
            "recent_30d_usage_m3": None,
            "recent_30d_cost_cny": None,
            "current_month_usage_m3": None,
            "current_month_cost_cny": None,
            "daily_summary": "暂无每日用气数据",
        }

    dated_rows.sort(key=lambda pair: pair[0])
    latest_date = dated_rows[-1][0]
    yesterday_target = latest_date - timedelta(days=1)
    start_7d = latest_date - timedelta(days=6)
    start_30d = latest_date - timedelta(days=29)
    month_prefix = latest_date.isoformat()[:7]

    by_date = {d: r for d, r in dated_rows}
    yesterday_row = by_date.get(yesterday_target)
    yesterday_usage = (
        round(float(yesterday_row["gas_usage_m3"]), 2)
        if yesterday_row and isinstance(yesterday_row.get("gas_usage_m3"), (int, float))
        else None
    )
    yesterday_cost = _row_cost(yesterday_row) if yesterday_row else None

    def _window_totals(
        predicate_rows: list[Mapping[str, Any]],
    ) -> tuple[float | None, float | None]:
        usages = [
            float(r["gas_usage_m3"])
            for r in predicate_rows
            if isinstance(r.get("gas_usage_m3"), (int, float))
        ]
        costs = [c for c in (_row_cost(r) for r in predicate_rows) if c is not None]
        return (
            round(sum(usages), 2) if usages else None,
            round(sum(costs), 2) if costs else None,
        )

    rows_7d = [r for d, r in dated_rows if start_7d <= d <= latest_date]
    rows_30d = [r for d, r in dated_rows if start_30d <= d <= latest_date]
    rows_month = [r for d, r in dated_rows if d.isoformat().startswith(month_prefix)]

    recent_7d_usage, recent_7d_cost = _window_totals(rows_7d)
    recent_30d_usage, recent_30d_cost = _window_totals(rows_30d)
    month_usage, month_cost = _window_totals(rows_month)

    summary_lines: list[str] = []
    for d, r in reversed(dated_rows[-7:]):
        usage = r.get("gas_usage_m3")
        cost = _row_cost(r)
        if isinstance(usage, (int, float)) and cost is not None:
            summary_lines.append(f"{d.isoformat()}: {float(usage):.1f}m³ / ¥{cost:.2f}")
        elif isinstance(usage, (int, float)):
            summary_lines.append(f"{d.isoformat()}: {float(usage):.1f}m³")
        else:
            summary_lines.append(f"{d.isoformat()}: 无明细")

    return {
        "yesterday_date": yesterday_target.isoformat() if yesterday_row else None,
        "yesterday_usage_m3": yesterday_usage,
        "yesterday_cost_cny": yesterday_cost,
        "recent_7d_usage_m3": recent_7d_usage,
        "recent_7d_cost_cny": recent_7d_cost,
        "recent_30d_usage_m3": recent_30d_usage,
        "recent_30d_cost_cny": recent_30d_cost,
        "current_month_usage_m3": month_usage,
        "current_month_cost_cny": month_cost,
        "daily_summary": "\n".join(summary_lines),
    }


def normalize_nb_summary(payload: Any) -> dict[str, Any]:
    """Normalize /gasConsumption/queryNbuserRecordYrmonth response."""
    if not isinstance(payload, Mapping):
        return {}
    datas = payload.get("datas")
    if isinstance(datas, list) and datas and isinstance(datas[0], Mapping):
        row = datas[0]
    elif isinstance(datas, Mapping):
        row = datas
    else:
        return {}

    summary: dict[str, Any] = {}
    for src_key, dst_key in (
        ("monthAmount", "month_amount"),
        ("allAmount", "all_amount"),
        ("unpaidSum", "unpaid_sum"),
        ("savingSum", "saving_sum"),
    ):
        val = _as_number(row.get(src_key), 2)
        if val is not None:
            summary[dst_key] = val
    return summary


def normalize_nb_monthly_usage(payload: Any, *, limit: int = 12) -> list[dict[str, Any]]:
    """Normalize /gasConsumption/queryNbuserUsedGas response.

    A billing month that crosses price tiers appears as multiple rows sharing the
    same `yrMonth`, where `totalAmount`/`totalChrgSum`/`totalUnPaidSum` are the
    month totals and `billAmount`/`price`/`chrgSum` are the per-tier breakdown.
    """
    if not isinstance(payload, Mapping):
        return []
    datas = payload.get("datas")
    if not isinstance(datas, list):
        return []

    by_month: dict[str, dict[str, Any]] = {}
    for raw in datas:
        if not isinstance(raw, Mapping):
            continue
        yr_month = str(raw.get("yrMonth") or "").strip()
        if not yr_month:
            continue

        entry = by_month.get(yr_month)
        if entry is None:
            entry = {
                "yrMonth": yr_month,
                "gas_usage_m3": _as_number(_pick(raw, "totalAmount", "billAmount"), 2),
                "amount": _as_number(_pick(raw, "totalChrgSum", "chrgSum"), 2),
                "unpaid_amount": _as_number(raw.get("totalUnPaidSum"), 2),
                "last_reading_m3": _as_number(raw.get("lastReading"), 2),
                "curr_reading_m3": _as_number(raw.get("currReading"), 2),
                "meter_number": str(raw.get("resId")) if raw.get("resId") else None,
                "tiers": [],
            }
            by_month[yr_month] = entry

        tier_usage = _as_number(raw.get("billAmount"), 2)
        tier_price = _as_number(raw.get("price"), 4)
        tier_amount = _as_number(raw.get("chrgSum"), 2)
        if tier_usage is not None or tier_price is not None or tier_amount is not None:
            tier: dict[str, Any] = {}
            if tier_usage is not None:
                tier["gas_usage_m3"] = tier_usage
            if tier_price is not None:
                tier["unit_price_cny_per_m3"] = tier_price
            if tier_amount is not None:
                tier["amount"] = tier_amount
            entry["tiers"].append(tier)

    months: list[dict[str, Any]] = []
    for yr_month in sorted(by_month.keys(), reverse=True)[:limit]:
        entry = by_month[yr_month]
        usage = entry.get("gas_usage_m3")
        amount = entry.get("amount")
        if usage and usage > 0 and amount is not None:
            entry["weighted_average_price_cny_per_m3"] = round(amount / usage, 4)
        tier_prices = [
            t["unit_price_cny_per_m3"]
            for t in entry["tiers"]
            if isinstance(t.get("unit_price_cny_per_m3"), (int, float))
        ]
        if tier_prices:
            entry["highest_unit_price_cny_per_m3"] = max(tier_prices)
        months.append({k: v for k, v in entry.items() if v is not None})

    return months
