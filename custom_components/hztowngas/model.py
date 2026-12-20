"""Pure data normalization and aggregation helpers for TownGas Meter.

This module intentionally has zero Home Assistant runtime dependencies so it
can be imported directly by offline unit tests.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import re
from typing import Any

from .const import BILL_CACHE_LIMIT

_AMOUNT_CLEANUP = re.compile(r"[,\s¥￥元]")
_DATE_DIGITS = re.compile(r"\D")

_FEE_TYPE_MAP = {
    "G": "G",
    "GAS": "G",
    "燃气": "G",
    "燃气费": "G",
    "B": "B",
    "BIZ": "B",
    "营业": "B",
    "业务费": "B",
    "L": "L",
    "LATE": "L",
    "违约金": "L",
    "滞纳金": "L",
}

_FEE_TYPE_ORDER = {"G": 0, "B": 1, "L": 2}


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
    digits = _DATE_DIGITS.sub("", str(value))
    if len(digits) < 8:
        return None
    return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"


def _normalize_yr_month(value: Any) -> str | None:
    """Normalize a billing month string to YYYYMM."""
    if value in (None, ""):
        return None
    text = str(value).strip()
    digits = _DATE_DIGITS.sub("", text)
    if len(digits) >= 6:
        year = int(digits[:4])
        month = int(digits[4:6])
        if 1900 <= year <= 2200 and 1 <= month <= 12:
            return f"{year:04d}{month:02d}"
    return text or None


def _yr_month_to_index(yr_month: Any) -> int | None:
    """Convert YYYYMM into a monotonic month index (year * 12 + month)."""
    norm = _normalize_yr_month(yr_month)
    if not norm or len(norm) != 6 or not norm.isdigit():
        return None
    year = int(norm[:4])
    month = int(norm[4:6])
    if 1 <= month <= 12:
        return year * 12 + month
    return None


def _format_yr_month(yr_month: Any) -> str:
    """Format YYYYMM as YYYY-MM for human-readable text summaries."""
    norm = _normalize_yr_month(yr_month)
    if norm and len(norm) == 6 and norm.isdigit():
        return f"{norm[:4]}-{norm[4:6]}"
    return str(yr_month or "")


def _normalize_fee_type(raw: Mapping[str, Any]) -> str:
    """Map raw feeType / feetype / feeTypeName values to G / B / L."""
    candidate = _pick(raw, "fee_type", "feetype", "feeType", "billType", "feeTypeName")
    if candidate is None:
        return "G"
    key = str(candidate).strip().upper()
    if key in _FEE_TYPE_MAP:
        return _FEE_TYPE_MAP[key]
    for token, normalized in _FEE_TYPE_MAP.items():
        if token in key:
            return normalized
    return key[:1] if key else "G"


def _normalize_status(
    raw: Mapping[str, Any],
    amount: float | None,
    unpaid_amount: float | None,
) -> tuple[str, str | None, str]:
    """Return (normalized_status, raw_state_code, display_state_name)."""
    raw_state = _pick(raw, "state", "billState", "payState")
    raw_state_str = str(raw_state).strip() if raw_state is not None else None
    raw_state_name = _pick(raw, "stateName", "statusName", "payStateName", "status")
    state_name = str(raw_state_name).strip() if raw_state_name is not None else ""

    lower_name = state_name.lower()
    if unpaid_amount is not None:
        if unpaid_amount <= 0:
            return "paid", raw_state_str, state_name or "已缴"
        if amount is not None and amount > 0 and unpaid_amount < amount:
            return "partial", raw_state_str, state_name or "部分已缴"
        return "unpaid", raw_state_str, state_name or "未缴"

    if lower_name in {"paid", "已缴", "已缴费", "已结清", "结清"} or raw_state_str in {"2", "0", "C", "c"}:
        return "paid", raw_state_str, state_name or "已缴"
    if lower_name in {"partial", "部分已缴", "部分缴费"}:
        return "partial", raw_state_str, state_name or "部分已缴"
    if lower_name in {"unpaid", "未缴", "未缴费", "欠费"} or raw_state_str == "1":
        return "unpaid", raw_state_str, state_name or "未缴"

    return state_name or "unknown", raw_state_str, state_name or "未知"


def _extract_precheck_datas(payload: Any) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping):
        return {}
    datas = payload.get("datas")
    if isinstance(datas, Mapping):
        return datas
    return payload


def extract_balance(pre_check_payload: Any) -> float | None:
    """Extract account balance (CNY) from a preCheck payload."""
    datas = _extract_precheck_datas(pre_check_payload)
    if not datas:
        return None
    val = _as_number(
        _pick(datas, "savingSum", "balance", "presaving", "preSaving"),
        2,
    )
    if val is not None:
        return val
    gas_fee = datas.get("gasFee")
    if isinstance(gas_fee, Mapping):
        return _as_number(
            _pick(gas_fee, "savingSum", "balance", "presaving", "preSaving"),
            2,
        )
    return None


def extract_arrears(pre_check_payload: Any) -> float | None:
    """Extract total arrears (CNY) from a preCheck payload."""
    datas = _extract_precheck_datas(pre_check_payload)
    if not datas:
        return None

    gas_arrears = _as_number(datas.get("totalGasFee"), 2)
    biz_arrears = _as_number(datas.get("totalBizFee"), 2)
    if gas_arrears is not None or biz_arrears is not None:
        return round((gas_arrears or 0.0) + (biz_arrears or 0.0), 2)

    total_fee = _as_number(datas.get("totalFee"), 2)
    if total_fee is not None:
        return total_fee

    gas_fee = datas.get("gasFee")
    if isinstance(gas_fee, Mapping):
        nested_total = _as_number(gas_fee.get("totalFee"), 2)
        if nested_total is not None:
            return nested_total

    bills = normalize_bills(pre_check_payload=pre_check_payload)
    unpaid_sum = sum(
        float(b["unpaid_amount"])
        for b in bills
        if isinstance(b.get("unpaid_amount"), (int, float)) and b["unpaid_amount"] > 0
    )
    return round(unpaid_sum, 2)


_STEP_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[-~至—]\s*(\d+(?:\.\d+)?)")
_STEP_MIN_ONLY_RE = re.compile(r"[>＞≥]\s*(\d+(?:\.\d+)?)")
_STEP_MAX_ONLY_RE = re.compile(r"[<＜≤]\s*(\d+(?:\.\d+)?)")


def _parse_range_bounds(gas_range: Any) -> tuple[float | None, float | None]:
    """Fallback parser for human-readable range strings like '0-276' or '>1280'."""
    if gas_range in (None, ""):
        return None, None
    text = str(gas_range).strip()
    m = _STEP_RANGE_RE.search(text)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = _STEP_MIN_ONLY_RE.search(text)
    if m:
        return float(m.group(1)), None
    m = _STEP_MAX_ONLY_RE.search(text)
    if m:
        return 0.0, float(m.group(1))
    return None, None


def normalize_gas_price(payload: Any) -> dict[str, Any]:
    """Normalize /charge/gasStepFee response into current tier and price info."""
    if not isinstance(payload, Mapping):
        return {}
    datas = payload.get("datas")
    body = datas if isinstance(datas, Mapping) else payload

    buyamount = _as_number(
        _pick(body, "buyamount", "buyAmount", "usedAmount", "yearAmount", "totalMount"),
        2,
    )

    raw_steps = body.get("stepList")
    if not isinstance(raw_steps, list):
        raw_steps = body.get("stepFeeList") if isinstance(body.get("stepFeeList"), list) else []

    steps: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_steps, start=1):
        if not isinstance(item, Mapping):
            continue
        step_num = _pick(item, "step", "stepNo", "stepLevel", "level")
        if step_num is None:
            step_num = idx
        step_name = _pick(item, "stepName", "name", "desc", "tierName")
        price = _as_number(_pick(item, "price", "gasPrice", "unitPrice"), 4)
        start_amount = _as_number(
            _pick(
                item,
                "startAmount",
                "minAmount",
                "minMount",
                "min",
                "start",
                "beginAmount",
                "beginMount",
                "startMount",
                "lowLimit",
            ),
            2,
        )
        end_amount = _as_number(
            _pick(
                item,
                "endAmount",
                "maxAmount",
                "maxMount",
                "max",
                "end",
                "endMount",
                "highLimit",
                "topLimit",
                "upperMount",
            ),
            2,
        )
        gas_range = _pick(item, "gasRange", "range", "rangeDesc")
        if start_amount is None and end_amount is None and gas_range not in (None, ""):
            start_amount, end_amount = _parse_range_bounds(gas_range)

        tier: dict[str, Any] = {
            "step": step_num,
            "stepName": str(step_name).strip() if step_name not in (None, "") else f"第{step_num}阶梯",
        }
        if price is not None:
            tier["price"] = price
        if start_amount is not None:
            tier["startAmount"] = start_amount
        if end_amount is not None:
            tier["endAmount"] = end_amount
        if gas_range not in (None, ""):
            tier["gasRange"] = str(gas_range).strip()
        steps.append(tier)

    def _step_sort_key(tier: Mapping[str, Any]) -> tuple[float, float, float]:
        s = _as_number(tier.get("step"), 2)
        start = _as_number(tier.get("startAmount"), 2)
        end = _as_number(tier.get("endAmount"), 2)
        return (
            s if s is not None else 999.0,
            start if start is not None else 0.0,
            end if end is not None else float("inf"),
        )

    steps.sort(key=_step_sort_key)

    selected: dict[str, Any] | None = None
    if steps and buyamount is not None:
        has_bounds = any(
            t.get("startAmount") is not None or t.get("endAmount") is not None
            for t in steps
        )
        if has_bounds:
            for tier in steps:
                start = tier.get("startAmount")
                end = tier.get("endAmount")
                lower_ok = start is None or buyamount >= start
                upper_ok = end is None or end <= 0 or buyamount <= end
                if lower_ok and upper_ok:
                    selected = tier
                    break
            if selected is None:
                selected = steps[-1]
        else:
            selected = steps[0]
    elif steps:
        selected = steps[0]

    current_step = (
        selected.get("step")
        if selected is not None
        else _pick(body, "currentStep", "step")
    )
    current_step_name = (
        selected.get("stepName")
        if selected is not None
        else _pick(body, "currentStepName", "stepName")
    )
    current_price = (
        selected.get("price")
        if selected is not None and selected.get("price") is not None
        else _as_number(_pick(body, "currentPrice", "price", "gasPrice"), 4)
    )

    result: dict[str, Any] = {
        "stepList": steps,
    }
    if buyamount is not None:
        result["buyamount"] = buyamount
    if current_step is not None:
        result["currentStep"] = current_step
    if current_step_name not in (None, ""):
        result["currentStepName"] = str(current_step_name)
    if current_price is not None:
        result["currentPrice"] = current_price
    return result


def _normalize_tariff_tiers(raw: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_tiers = raw.get("tariff_tiers")
    if not isinstance(raw_tiers, list):
        raw_tiers = raw.get("stepFeeResults")
    if not isinstance(raw_tiers, list):
        raw_tiers = raw.get("stepList")
    if not isinstance(raw_tiers, list):
        return []

    tiers: list[dict[str, Any]] = []
    for item in raw_tiers:
        if not isinstance(item, Mapping):
            continue
        tier: dict[str, Any] = {}
        step = _pick(item, "step", "stepNo", "level")
        step_name = _pick(item, "stepName", "name", "tierName")
        usage = _as_number(_pick(item, "gas_usage_m3", "amount", "billAmount", "gasVolume"), 2)
        price = _as_number(_pick(item, "unit_price_cny_per_m3", "price", "unitPrice"), 4)
        fee = _as_number(_pick(item, "chrgSum", "fee", "amountFee"), 2)
        if fee is None and isinstance(item.get("amount"), (int, float)) and usage != _as_number(item.get("amount"), 2):
            fee = _as_number(item.get("amount"), 2)

        if step is not None:
            tier["step"] = step
        if step_name not in (None, ""):
            tier["stepName"] = str(step_name).strip()
        if usage is not None:
            tier["gas_usage_m3"] = usage
        if price is not None:
            tier["unit_price_cny_per_m3"] = price
        if fee is not None:
            tier["amount"] = fee
        if tier:
            tiers.append(tier)
    return tiers


def _normalize_bill_row(raw: Mapping[str, Any], *, source: str) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    yr_month = _normalize_yr_month(_pick(raw, "yrMonth", "yrmonth", "billMonth", "month"))
    if not yr_month:
        return None

    fee_type = _normalize_fee_type(raw)

    # Monetary charge vs gas usage volume:
    # In TownGas APIs, `chrgSum` / `totalChrgSum` / `fee` are CNY;
    # `amount` / `billAmount` / `gasAmount` are m³ for gas bills.
    # Cached rows already store normalized `amount` (CNY) and `gas_usage_m3`.
    if source == "cache":
        charge = _as_number(raw.get("amount"), 2)
        gas_usage = _as_number(raw.get("gas_usage_m3"), 2)
    else:
        charge = _as_number(
            _pick(raw, "chrgSum", "totalChrgSum", "billFee", "totalFee", "fee", "payAmount"),
            2,
        )
        gas_usage = _as_number(
            _pick(raw, "gas_usage_m3", "amount", "billAmount", "gasAmount", "totalAmount", "gasVolume"),
            2,
        )
        if fee_type != "G" and charge is None and gas_usage is not None:
            charge = gas_usage
            gas_usage = None

    unpaid_amount = _as_number(
        _pick(raw, "unpaid_amount", "unpaidFee", "unPaidSum", "unpaidSum", "totalUnPaidSum"),
        2,
    )
    late_fee = _as_number(
        _pick(raw, "late_fee", "lateFee", "penalSum", "penaltyFee"),
        2,
    )
    balance_deduction = _as_number(
        _pick(
            raw,
            "balance_deduction",
            "savingDeduct",
            "preSavingDeduct",
            "balanceDeduction",
            "deductFee",
            "offsetFee",
        ),
        2,
    )
    paid_sum = _as_number(_pick(raw, "paid_sum", "paidSum", "paySum"), 2)

    if unpaid_amount is None and charge is not None and paid_sum is not None:
        unpaid_amount = round(max(charge - paid_sum, 0.0), 2)

    tariff_tiers = _normalize_tariff_tiers(raw)

    weighted_avg_price = _as_number(raw.get("weighted_average_price_cny_per_m3"), 4)
    if weighted_avg_price is None and gas_usage and gas_usage > 0 and charge is not None:
        weighted_avg_price = round(charge / gas_usage, 4)

    unit_price = _as_number(_pick(raw, "unit_price_cny_per_m3", "price", "unitPrice"), 4)
    if tariff_tiers:
        tier_prices = [
            t["unit_price_cny_per_m3"]
            for t in tariff_tiers
            if isinstance(t.get("unit_price_cny_per_m3"), (int, float))
        ]
        if tier_prices:
            unit_price = max(tier_prices)
    if unit_price is None:
        unit_price = weighted_avg_price

    curr_reading = _as_number(_pick(raw, "current_reading_m3", "currReading"), 2)
    prev_reading = _as_number(_pick(raw, "previous_reading_m3", "lastReading"), 2)
    meter_number_raw = _pick(raw, "meter_number", "resId", "meterNo")
    meter_number = str(meter_number_raw).strip() if meter_number_raw not in (None, "") else None
    last_record_date = _normalize_date(_pick(raw, "last_record_date", "lastRecordDate", "beginDate"))
    curr_record_date = _normalize_date(
        _pick(raw, "curr_record_date", "currRecordDate", "recordDate", "endDate")
    )
    late_fee_date = _normalize_date(_pick(raw, "late_fee_date", "lateFeeDate"))

    status, state_code, state_name = _normalize_status(raw, charge, unpaid_amount)

    bill: dict[str, Any] = {
        "yrMonth": yr_month,
        "fee_type": fee_type,
        "status": status,
        "state_name": state_name,
        "tariff_tiers": tariff_tiers,
        "source": source,
    }
    if state_code is not None:
        bill["state"] = state_code
    if charge is not None:
        bill["amount"] = charge
    if unpaid_amount is not None:
        bill["unpaid_amount"] = unpaid_amount
    if late_fee is not None:
        bill["late_fee"] = late_fee
    if balance_deduction is not None:
        bill["balance_deduction"] = balance_deduction
    if gas_usage is not None:
        bill["gas_usage_m3"] = gas_usage
    if unit_price is not None:
        bill["unit_price_cny_per_m3"] = unit_price
    if weighted_avg_price is not None:
        bill["weighted_average_price_cny_per_m3"] = weighted_avg_price
    if curr_reading is not None:
        bill["current_reading_m3"] = curr_reading
    if prev_reading is not None:
        bill["previous_reading_m3"] = prev_reading
    if meter_number is not None:
        bill["meter_number"] = meter_number
    if last_record_date is not None:
        bill["last_record_date"] = last_record_date
    if curr_record_date is not None:
        bill["curr_record_date"] = curr_record_date
    if late_fee_date is not None:
        bill["late_fee_date"] = late_fee_date
    return bill


_HISTORY_CHILD_LIST_KEYS = ("gasFeeList", "bizFeeList", "feeList")
_HISTORY_INHERIT_KEYS = ("yrMonth", "lastRecordDate", "currRecordDate", "resCode", "stateName")


def _flatten_history_rows(items: Iterable[Any]) -> list[Mapping[str, Any]]:
    """Unwrap nested gasFeeList/bizFeeList/feeList month wrappers from queryHistoryFee."""
    flattened: list[Mapping[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        has_nested = False
        for list_key in _HISTORY_CHILD_LIST_KEYS:
            nested = item.get(list_key)
            if isinstance(nested, list):
                has_nested = True
                for child in nested:
                    if not isinstance(child, Mapping):
                        continue
                    merged_child = dict(child)
                    for inherit_key in _HISTORY_INHERIT_KEYS:
                        if merged_child.get(inherit_key) in (None, "") and item.get(inherit_key) not in (None, ""):
                            merged_child[inherit_key] = item[inherit_key]
                    flattened.append(merged_child)
        if not has_nested:
            flattened.append(item)
    return flattened


def _extract_history_rows(payload: Any) -> list[Mapping[str, Any]]:
    if isinstance(payload, list):
        return _flatten_history_rows(payload)
    if not isinstance(payload, Mapping):
        return []
    datas = payload.get("datas")
    if isinstance(datas, list):
        return _flatten_history_rows(datas)
    if isinstance(datas, Mapping):
        for key in ("list", "records", "rows", "historyFeeList", "bills"):
            val = datas.get(key)
            if isinstance(val, list):
                return _flatten_history_rows(val)
    for key in ("bills", "list", "records", "rows"):
        val = payload.get(key)
        if isinstance(val, list):
            return _flatten_history_rows(val)
    return []


def _extract_precheck_bill_rows(payload: Any) -> list[Mapping[str, Any]]:
    datas = _extract_precheck_datas(payload)
    if not datas:
        return []
    rows: list[Mapping[str, Any]] = []
    gas_fee = datas.get("gasFee")
    if isinstance(gas_fee, Mapping):
        gas_list = gas_fee.get("gasFeeList")
        if isinstance(gas_list, list):
            rows.extend(item for item in gas_list if isinstance(item, Mapping))
    for key in ("gasFeeList", "unpaidList", "billList"):
        val = datas.get(key)
        if isinstance(val, list):
            rows.extend(item for item in val if isinstance(item, Mapping))
    return rows


def normalize_bills(
    history_payload: Any = None,
    pre_check_payload: Any = None,
    *,
    limit: int = BILL_CACHE_LIMIT,
) -> list[dict[str, Any]]:
    """Normalize and merge bills from queryHistoryFee and preCheck payloads."""
    precheck_bills: list[dict[str, Any]] = []
    for raw in _extract_precheck_bill_rows(pre_check_payload):
        row = _normalize_bill_row(raw, source="precheck")
        if row is not None:
            precheck_bills.append(row)

    history_bills: list[dict[str, Any]] = []
    for raw in _extract_history_rows(history_payload):
        row = _normalize_bill_row(raw, source="history")
        if row is not None:
            history_bills.append(row)

    return merge_bill_history(history_bills, precheck_bills, limit=limit)


def _merge_single_bill(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, val in override.items():
        if key == "tariff_tiers":
            if val:
                merged[key] = list(val)
            elif key not in merged:
                merged[key] = []
        elif val not in (None, ""):
            merged[key] = val
    return merged


def _bill_sort_key(bill: Mapping[str, Any]) -> tuple[int, str, int]:
    idx = _yr_month_to_index(bill.get("yrMonth"))
    fee_type = str(bill.get("fee_type") or "G")
    return (
        -(idx if idx is not None else 0),
        str(bill.get("yrMonth") or ""),
        _FEE_TYPE_ORDER.get(fee_type, 9),
    )


def _has_bill_data(bill: Mapping[str, Any]) -> bool:
    """Return True if a normalized bill row contains amount or gas usage."""
    return bill.get("amount") is not None or bill.get("gas_usage_m3") is not None


def merge_bill_history(
    fresh_bills: Iterable[Mapping[str, Any]],
    cached_bills: Iterable[Mapping[str, Any]],
    *,
    limit: int = BILL_CACHE_LIMIT,
) -> list[dict[str, Any]]:
    """Merge normalized bills, deduplicating by (yrMonth, fee_type) and preferring fresh rows."""
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for source in (cached_bills, fresh_bills):
        for raw in source:
            if not isinstance(raw, Mapping) or not _has_bill_data(raw):
                continue
            yr_month = _normalize_yr_month(raw.get("yrMonth"))
            if not yr_month:
                continue
            fee_type = _normalize_fee_type(raw)
            key = (yr_month, fee_type)
            if key in merged:
                merged[key] = _merge_single_bill(merged[key], raw)
            else:
                entry = dict(raw)
                entry["yrMonth"] = yr_month
                entry["fee_type"] = fee_type
                merged[key] = entry

    ordered = sorted(merged.values(), key=_bill_sort_key)
    return ordered[:limit]


def cached_bills_from_store(
    payload: Any,
    *,
    limit: int = BILL_CACHE_LIMIT,
) -> list[dict[str, Any]]:
    """Extract normalized bill rows from a Home Assistant Store payload."""
    rows: list[dict[str, Any]] = []
    for raw in _extract_history_rows(payload):
        row = _normalize_bill_row(raw, source="cache")
        if row is not None and _has_bill_data(row):
            rows.append(row)
    ordered = sorted(rows, key=_bill_sort_key)
    return ordered[:limit]


def _gas_bills(bills: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return sorted(
        (b for b in bills if isinstance(b, Mapping) and str(b.get("fee_type") or "G") == "G"),
        key=_bill_sort_key,
    )


def history_bills_for_chart(
    bills: Iterable[Mapping[str, Any]],
    *,
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Return chart-ready gas bill records matching ApexCharts card field names."""
    out: list[dict[str, Any]] = []
    for bill in _gas_bills(bills)[:limit]:
        item: dict[str, Any] = {
            "yrMonth": bill.get("yrMonth"),
            "currReading": bill.get("current_reading_m3"),
            "lastReading": bill.get("previous_reading_m3"),
            "amount": bill.get("gas_usage_m3"),
            "chrgSum": bill.get("amount"),
            "lastRecordDate": bill.get("last_record_date"),
            "currRecordDate": bill.get("curr_record_date"),
            "feetype": bill.get("fee_type", "G"),
            "state": bill.get("state"),
            "stateName": bill.get("state_name"),
        }
        out.append({k: v for k, v in item.items() if v is not None})
    return out


def format_gas_usage_summary(
    bills: Iterable[Mapping[str, Any]],
    *,
    limit: int = 6,
) -> str:
    """Format a compact multi-line summary of recent gas bills."""
    lines: list[str] = []
    for bill in _gas_bills(bills)[:limit]:
        ym = _format_yr_month(bill.get("yrMonth"))
        usage = bill.get("gas_usage_m3")
        amount = bill.get("amount")
        state_name = bill.get("state_name") or ""
        parts = []
        if isinstance(usage, (int, float)):
            parts.append(f"{usage:g}m³")
        if isinstance(amount, (int, float)):
            parts.append(f"¥{amount:.2f}")
        detail = " / ".join(parts) if parts else "无明细"
        if state_name:
            lines.append(f"{ym}: {detail} ({state_name})")
        else:
            lines.append(f"{ym}: {detail}")
    return "\n".join(lines) if lines else "暂无账单数据"


def calculate_gas_totals(
    bills: Iterable[Mapping[str, Any]],
    current_year: int,
    current_month: int,
) -> dict[str, Any]:
    """Calculate rolling-12-month and calendar-year gas usage/cost totals.

    Using a rolling 12-calendar-month window (instead of a hardcoded bill count)
    works accurately for both monthly billing (up to 12 bills, e.g. Hangzhou)
    and bimonthly billing (up to 6 bills, e.g. Suzhou).
    """
    gas_list = _gas_bills(bills)
    month_indices = [
        idx
        for idx in (_yr_month_to_index(b.get("yrMonth")) for b in gas_list)
        if idx is not None
    ]
    end_idx = max(month_indices) if month_indices else (current_year * 12 + current_month)
    start_idx = end_idx - 11

    recent_usage = 0.0
    recent_cost = 0.0
    recent_count = 0
    recent_months: list[str] = []

    year_prefix = f"{current_year:04d}"
    year_usage = 0.0
    year_cost = 0.0
    year_count = 0

    for bill in gas_list:
        ym = _normalize_yr_month(bill.get("yrMonth"))
        idx = _yr_month_to_index(ym)
        usage = bill.get("gas_usage_m3")
        cost = bill.get("amount")

        if idx is not None and start_idx <= idx <= end_idx:
            recent_count += 1
            if ym:
                recent_months.append(ym)
            if isinstance(usage, (int, float)):
                recent_usage += float(usage)
            if isinstance(cost, (int, float)):
                recent_cost += float(cost)

        if ym and ym.startswith(year_prefix):
            year_count += 1
            if isinstance(usage, (int, float)):
                year_usage += float(usage)
            if isinstance(cost, (int, float)):
                year_cost += float(cost)

    recent_months.sort()
    return {
        "recent_year_usage_m3": round(recent_usage, 2),
        "recent_year_cost_cny": round(recent_cost, 2),
        "recent_year_bill_count": recent_count,
        "recent_year_start_month": recent_months[0] if recent_months else None,
        "recent_year_end_month": recent_months[-1] if recent_months else None,
        "current_year_usage_m3": round(year_usage, 2),
        "current_year_cost_cny": round(year_cost, 2),
        "current_year_bill_count": year_count,
        "current_year": current_year,
    }
