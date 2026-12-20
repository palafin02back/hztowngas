"""TownGas Meter integration — read gas meter via Bearer Token + refreshToken."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any
import zoneinfo

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AuthError, TownGasApi
from .const import (
    BILL_CACHE_LIMIT,
    BILL_STORAGE_VERSION,
    CONF_ACCESS_TOKEN,
    CONF_API_HOST,
    CONF_CLIENT_ID,
    CONF_OAUTH_HOST,
    CONF_ORG_CODE,
    CONF_ORG_ID,
    CONF_ORG_NAME,
    CONF_REFRESH_TOKEN,
    CONF_SCAN_INTERVAL,
    CONF_SUBS_CODE,
    CONF_SUBS_ID,
    CONF_TOKEN_CREATE_TIME,
    CONF_TOKEN_EXPIRES_IN,
    CONF_TOKEN_REFRESH_INTERVAL,
    DEFAULT_API_BASE,
    DEFAULT_CLIENT_ID,
    DEFAULT_OAUTH_BASE,
    DEFAULT_ORG_CODE,
    DEFAULT_ORG_NAME,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TOKEN_REFRESH_INTERVAL,
    DOMAIN,
    HISTORY_PAGE_SIZE,
    NB_DAILY_CACHE_LIMIT,
    NB_DAILY_LOOKBACK_DAYS,
    NB_DAILY_STORAGE_VERSION,
    SNAPSHOT_STORAGE_VERSION,
)
from .model import (
    cached_bills_from_store,
    extract_arrears,
    extract_balance,
    merge_bill_history,
    normalize_bills,
    normalize_gas_price,
)
from .nb_meter import (
    merge_nb_daily_rows,
    nb_daily_from_store,
    normalize_nb_daily_rows,
    normalize_nb_monthly_usage,
    normalize_nb_summary,
)

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR, Platform.BUTTON]

type TownGasConfigEntry = ConfigEntry

_CST = zoneinfo.ZoneInfo("Asia/Shanghai")


_SNAPSHOT_PII_KEYS = frozenset(
    {
        "subsName",
        "subsAddr",
        "subsAddress",
        "displayAddr",
        "desplayAddr",
        "displayAddress",
        "address",
        "phone",
        "mobile",
        "userName",
    }
)


def _in_maintenance_window(now: datetime | None = None) -> bool:
    """True during TownGas daily maintenance (23:30–00:30 CST)."""
    current = now.astimezone(_CST) if now is not None else datetime.now(tz=_CST)
    return (current.hour == 23 and current.minute >= 30) or (
        current.hour == 0 and current.minute < 30
    )


def _seconds_until_maintenance_end(now: datetime | None = None) -> float:
    """Return seconds from now until 00:31 CST (minimum 60s)."""
    current = now.astimezone(_CST) if now is not None else datetime.now(tz=_CST)
    target = current.replace(hour=0, minute=31, second=0, microsecond=0)
    if target <= current:
        target = target + timedelta(days=1)
    return max(60.0, (target - current).total_seconds())


def _sanitize_datas_for_snapshot(datas: Any) -> dict[str, Any]:
    """Copy preCheck datas without PII keys for local snapshot persistence."""
    if not isinstance(datas, dict):
        return {}
    clean = {k: v for k, v in datas.items() if k not in _SNAPSHOT_PII_KEYS}
    rpt_list = clean.get("readingRptList")
    if isinstance(rpt_list, list):
        clean_list = []
        for item in rpt_list:
            if isinstance(item, dict):
                clean_list.append({k: v for k, v in item.items() if k != "resId"})
            else:
                clean_list.append(item)
        clean["readingRptList"] = clean_list
    return clean


def _build_snapshot_payload(result: dict[str, Any]) -> dict[str, Any]:
    """Build a compact, sanitized snapshot payload for Store persistence."""
    return {
        "datas": _sanitize_datas_for_snapshot(result.get("datas")),
        "balance": result.get("balance"),
        "arrears": result.get("arrears"),
        "gas_price": result.get("gas_price") if isinstance(result.get("gas_price"), dict) else {},
        "nb_summary": result.get("nb_summary") if isinstance(result.get("nb_summary"), dict) else {},
        "nb_monthly_usage": (
            result.get("nb_monthly_usage")
            if isinstance(result.get("nb_monthly_usage"), list)
            else []
        ),
        "subs_code": result.get("subs_code") or "",
        "org_code": result.get("org_code") or "",
        "org_name": result.get("org_name") or "",
        "updated_at": datetime.now(tz=timezone.utc).isoformat(),
    }


def _hydrate_cached_data(
    stored_snapshot: Any,
    cached_bills: list[dict[str, Any]],
    cached_nb_daily: list[dict[str, Any]],
    *,
    subs_code: str,
    org_code: str | None,
    org_name: str | None,
) -> dict[str, Any] | None:
    """Reconstruct coordinator data from persisted Stores so cold start stays available."""
    snap = stored_snapshot if isinstance(stored_snapshot, dict) else {}
    has_snap = bool(
        snap.get("datas")
        or snap.get("balance") is not None
        or snap.get("arrears") is not None
        or snap.get("gas_price")
        or snap.get("nb_monthly_usage")
        or snap.get("nb_summary")
    )
    if not has_snap and not cached_bills and not cached_nb_daily:
        return None
    return {
        "datas": snap.get("datas") if isinstance(snap.get("datas"), dict) else {},
        "balance": snap.get("balance"),
        "arrears": snap.get("arrears"),
        "bills": list(cached_bills),
        "gas_price": dict(snap.get("gas_price")) if isinstance(snap.get("gas_price"), dict) else {},
        "nb_daily_usage": list(cached_nb_daily),
        "nb_summary": dict(snap.get("nb_summary")) if isinstance(snap.get("nb_summary"), dict) else {},
        "nb_monthly_usage": (
            list(snap.get("nb_monthly_usage"))
            if isinstance(snap.get("nb_monthly_usage"), list)
            else []
        ),
        "subs_code": str(snap.get("subs_code") or subs_code or "").strip(),
        "org_code": str(snap.get("org_code") or org_code or "").strip(),
        "org_name": str(snap.get("org_name") or org_name or "").strip(),
        "from_cache": True,
    }


def _snapshot_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return the per-entry persistent last-known-good snapshot store."""
    return Store(
        hass,
        SNAPSHOT_STORAGE_VERSION,
        f"{DOMAIN}.{entry_id}_snapshot",
    )


def _nb_daily_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return the per-entry persistent NB daily usage store."""
    return Store(
        hass,
        NB_DAILY_STORAGE_VERSION,
        f"{DOMAIN}.{entry_id}_nb_daily_usage",
    )


def _bill_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return the per-entry persistent bill history store."""
    return Store(
        hass,
        BILL_STORAGE_VERSION,
        f"{DOMAIN}.{entry_id}_bills",
    )


async def async_setup_entry(hass: HomeAssistant, entry: TownGasConfigEntry) -> bool:
    """Set up TownGas Meter from a config entry."""
    session = async_get_clientsession(hass)

    client_id = str(entry.data.get(CONF_CLIENT_ID) or DEFAULT_CLIENT_ID).strip()
    api_host = str(entry.data.get(CONF_API_HOST) or DEFAULT_API_BASE).strip()
    oauth_host = str(entry.data.get(CONF_OAUTH_HOST) or DEFAULT_OAUTH_BASE).strip()

    api = TownGasApi(
        session=session,
        access_token=entry.data.get(CONF_ACCESS_TOKEN),
        refresh_token=entry.data.get(CONF_REFRESH_TOKEN),
        token_create_time=entry.data.get(CONF_TOKEN_CREATE_TIME, 0),
        token_expires_in=entry.data.get(CONF_TOKEN_EXPIRES_IN, 7200),
        client_id=client_id,
        api_host=api_host,
        oauth_host=oauth_host,
    )

    subs_id = entry.data[CONF_SUBS_ID]
    subs_code = str(entry.data.get(CONF_SUBS_CODE) or "").strip()
    org_id: str | None = str(entry.data.get(CONF_ORG_ID) or "").strip() or None
    org_code: str | None = str(entry.data.get(CONF_ORG_CODE) or "").strip() or None
    org_name: str | None = str(entry.data.get(CONF_ORG_NAME) or "").strip() or None
    if not org_code and client_id == DEFAULT_CLIENT_ID:
        org_code = DEFAULT_ORG_CODE
    if not org_name and client_id == DEFAULT_CLIENT_ID:
        org_name = DEFAULT_ORG_NAME

    scan_interval = entry.options.get(
        CONF_SCAN_INTERVAL,
        entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
    )
    token_refresh_interval = entry.options.get(
        CONF_TOKEN_REFRESH_INTERVAL,
        entry.data.get(CONF_TOKEN_REFRESH_INTERVAL, DEFAULT_TOKEN_REFRESH_INTERVAL),
    )

    nb_daily_store = _nb_daily_store(hass, entry.entry_id)
    try:
        stored_nb_daily = await nb_daily_store.async_load()
    except Exception:
        _LOGGER.exception("无法读取 NB 表每日用气缓存，将重新拉取")
        stored_nb_daily = None
    cached_nb_daily: list[dict[str, Any]] = nb_daily_from_store(
        stored_nb_daily,
        limit=NB_DAILY_CACHE_LIMIT,
    )

    bill_store = _bill_store(hass, entry.entry_id)
    try:
        stored_bills = await bill_store.async_load()
    except Exception:
        _LOGGER.exception("无法读取历史账单缓存，将重新拉取")
        stored_bills = None
    cached_bills: list[dict[str, Any]] = cached_bills_from_store(
        stored_bills,
        limit=BILL_CACHE_LIMIT,
    )

    snapshot_store = _snapshot_store(hass, entry.entry_id)
    try:
        stored_snapshot = await snapshot_store.async_load()
    except Exception:
        _LOGGER.exception("无法读取上次快照缓存，将重新拉取")
        stored_snapshot = None
    cached_snapshot: dict[str, Any] | None = _hydrate_cached_data(
        stored_snapshot,
        cached_bills,
        cached_nb_daily,
        subs_code=subs_code,
        org_code=org_code,
        org_name=org_name,
    )

    stopped = False
    cancel_post_maint_timer: Callable[[], None] | None = None

    def _schedule_post_maintenance_refresh() -> None:
        """Schedule a single automatic refresh right after 00:31 CST maintenance ends."""
        nonlocal cancel_post_maint_timer
        if stopped or cancel_post_maint_timer is not None:
            return
        delay = _seconds_until_maintenance_end()

        async def _post_maint_job(_now=None) -> None:
            nonlocal cancel_post_maint_timer
            cancel_post_maint_timer = None
            if stopped:
                return
            _LOGGER.info("维护期结束，自动触发一次燃气数据刷新")
            await coordinator.async_request_refresh()

        cancel_post_maint_timer = async_call_later(hass, delay, _post_maint_job)
        _LOGGER.debug("已预约维护期结束后自动刷新 (in %.0fs)", delay)

    def _fallback_data() -> dict[str, Any] | None:
        """Return the freshest available last-known-good data (memory or Store)."""
        if isinstance(coordinator.data, dict):
            return coordinator.data
        return cached_snapshot

    def _return_fallback_or_raise(
        reason: str,
        *,
        schedule_post_maint: bool = False,
    ) -> dict[str, Any]:
        """Keep existing cached values visible instead of flipping all entities unavailable."""
        fallback = _fallback_data()
        if fallback is not None:
            if schedule_post_maint:
                _schedule_post_maintenance_refresh()
            _LOGGER.warning("%s；保留上次有效数据以避免实体不可用", reason)
            return fallback
        raise UpdateFailed(reason)

    async def _update() -> dict[str, Any]:
        nonlocal org_id, org_code, org_name, cached_nb_daily, cached_bills, cached_snapshot

        _LOGGER.debug(
            "coordinator 开始更新 — token_remain=%ss bearer_valid=%s",
            api.bearer_remain,
            api.bearer_valid,
        )
        # Skip data fetch during daily maintenance window (23:30–00:30 CST)
        # whenever we have cached data (in memory or persisted Store).
        if _in_maintenance_window() and _fallback_data() is not None:
            _schedule_post_maintenance_refresh()
            _LOGGER.info("处于维护期（CST 23:30-00:30），保留缓存数据并预约 00:31 自动刷新")
            return _fallback_data()  # type: ignore[return-value]

        # The independent _token_refresh_job timer handles proactive refresh.
        # This is a safety net: if the token is already expired at update time
        # (e.g. HA just restarted after a long sleep), refresh immediately.
        if not api.bearer_valid:
            _LOGGER.debug("刷新 token (remain=%ss)", api.bearer_remain)
            try:
                if not await api.refresh_access_token():
                    _LOGGER.warning("token 刷新失败（网络问题），继续使用当前 token")
            except AuthError as err:
                _LOGGER.warning("token 刷新确认失败，需要重新授权: %s", err)
                raise ConfigEntryAuthFailed(str(err)) from err

        try:
            result = await api.pre_check(subs_id)
        except AuthError as err:
            _LOGGER.warning("Towngas 认证失败，需要重新授权: %s", err)
            raise ConfigEntryAuthFailed(str(err)) from err
        except Exception as err:
            _LOGGER.exception("Towngas API 请求失败: %s", err)
            return _return_fallback_or_raise(f"API 请求失败: {err}")

        # Detect API-level errors and incomplete responses (e.g. maintenance
        # window 23:30-00:30 returning 2000E1). When cached data exists, return
        # it so entities stay available instead of flipping to unavailable.
        if isinstance(result, dict):
            datas = result.get("datas") if isinstance(result.get("datas"), dict) else {}
            top_code = result.get("resultCode")
            if top_code is not None and str(top_code).strip() not in ("", "0"):
                err_code = top_code
                err_msg = result.get("resultMsg", "")
            else:
                err_code = datas.get("errorCode") if datas else None
                err_msg = datas.get("errorMsg", "") if datas else ""
            if err_code is not None and str(err_code).strip() not in ("", "0"):
                code_str = str(err_code).strip()
                is_maint = code_str == "2000E1" or _in_maintenance_window()
                return _return_fallback_or_raise(
                    f"API 错误 {err_code}: {err_msg}",
                    schedule_post_maint=is_maint,
                )
            if isinstance(datas, dict):
                lst = datas.get("readingRptList")
                gas_fee = datas.get("gasFee")
                has_reading = (
                    (
                        lst
                        and isinstance(lst, list)
                        and isinstance(lst[0], dict)
                        and lst[0].get("currReading") is not None
                    )
                    or (isinstance(gas_fee, dict) and gas_fee.get("currReading") is not None)
                )
                if not has_reading:
                    return _return_fallback_or_raise(
                        "API 数据不完整：无有效读数",
                        schedule_post_maint=_in_maintenance_window(),
                    )

        if not isinstance(result, dict):
            return _return_fallback_or_raise("API 返回格式异常")

        datas = result.get("datas") if isinstance(result.get("datas"), dict) else {}
        effective_subs_code = subs_code or str(datas.get("subsCode") or "").strip()

        prev_data = _fallback_data() or {}

        # Baseline normalized values from preCheck + prior cache before optional APIs.
        result["balance"] = extract_balance(result)
        result["arrears"] = extract_arrears(result)
        result["bills"] = list(cached_bills or prev_data.get("bills") or [])
        result["gas_price"] = dict(prev_data.get("gas_price") or {})
        result["nb_daily_usage"] = list(cached_nb_daily or prev_data.get("nb_daily_usage") or [])
        result["nb_summary"] = dict(prev_data.get("nb_summary") or {})
        result["nb_monthly_usage"] = list(prev_data.get("nb_monthly_usage") or [])
        result["subs_code"] = effective_subs_code

        # Resolve org_id / org_code / org_name once if missing from entry.data.
        if not org_id or not org_code or not org_name:
            try:
                org_info = await api.resolve_org_info(client_id=client_id)
                if isinstance(org_info, dict):
                    if not org_id and org_info.get("orgId"):
                        org_id = str(org_info["orgId"]).strip()
                    if not org_code and org_info.get("orgCode"):
                        org_code = str(org_info["orgCode"]).strip()
                    if not org_name and org_info.get("orgName"):
                        org_name = str(org_info["orgName"]).strip()
            except Exception as err:
                _LOGGER.warning("解析 org 信息失败，将继续尝试可用接口: %s", err)

        result["org_code"] = org_code
        result["org_name"] = org_name

        # Build concurrent optional API tasks; each degrades gracefully on error.
        history_res: Any = None
        price_res: Any = None
        daily_res: Any = None
        summary_res: Any = None
        monthly_res: Any = None

        coros: list[Any] = [
            api.query_history_fee(subs_id, org_id=org_id, page_size=HISTORY_PAGE_SIZE, page_index=1),
            api.get_gas_step_fee(subs_id, org_id=org_id),
        ]
        coro_names = ["history", "price"]

        if org_id and effective_subs_code:
            today = datetime.now(tz=_CST).date()
            begin_date = (today - timedelta(days=NB_DAILY_LOOKBACK_DAYS - 1)).isoformat()
            end_date = today.isoformat()
            coros.extend(
                [
                    api.query_nb_daily_usage(effective_subs_code, org_id, begin_date, end_date),
                    api.query_nb_summary(effective_subs_code, org_id),
                    api.query_nb_used_gas(effective_subs_code, org_id, query_type=1),
                ]
            )
            coro_names.extend(["daily", "summary", "monthly"])

        responses = await asyncio.gather(*coros, return_exceptions=True)
        resp_map = dict(zip(coro_names, responses, strict=False))
        history_res = resp_map.get("history")
        price_res = resp_map.get("price")
        daily_res = resp_map.get("daily")
        summary_res = resp_map.get("summary")
        monthly_res = resp_map.get("monthly")

        # 1. History bills (merged with preCheck bills and persisted cache).
        history_payload: Any = None
        if isinstance(history_res, BaseException):
            _LOGGER.warning("获取历史账单失败，保留缓存数据: %s", history_res)
        elif isinstance(history_res, dict) and str(history_res.get("resultCode", "")) in ("", "0"):
            history_payload = history_res
        elif history_res is not None:
            _LOGGER.warning(
                "历史账单接口返回异常，保留缓存数据: resultCode=%s resultMsg=%s",
                history_res.get("resultCode") if isinstance(history_res, dict) else None,
                history_res.get("resultMsg") if isinstance(history_res, dict) else None,
            )

        fresh_bills = normalize_bills(
            history_payload=history_payload,
            pre_check_payload=result,
            limit=BILL_CACHE_LIMIT,
        )
        if fresh_bills:
            merged_bills = merge_bill_history(
                fresh_bills,
                cached_bills,
                limit=BILL_CACHE_LIMIT,
            )
            if merged_bills != cached_bills:
                cached_bills = merged_bills
                try:
                    await bill_store.async_save(
                        {
                            "updated_at": datetime.now(tz=timezone.utc).isoformat(),
                            "bills": merged_bills,
                        }
                    )
                except Exception:
                    _LOGGER.exception("保存历史账单缓存失败，继续使用内存数据")
            result["bills"] = merged_bills

        # 2. Tiered gas price (gasStepFee).
        if isinstance(price_res, BaseException):
            _LOGGER.warning("获取阶梯气价失败，保留上次数据: %s", price_res)
        elif isinstance(price_res, dict) and str(price_res.get("resultCode", "")) in ("", "0"):
            parsed_price = normalize_gas_price(price_res)
            if parsed_price:
                result["gas_price"] = parsed_price
        elif price_res is not None:
            _LOGGER.warning(
                "阶梯气价接口返回异常，保留上次数据: resultCode=%s resultMsg=%s",
                price_res.get("resultCode") if isinstance(price_res, dict) else None,
                price_res.get("resultMsg") if isinstance(price_res, dict) else None,
            )

        # 3. NB daily usage (persisted cache up to 365 days).
        if "daily" in resp_map:
            if isinstance(daily_res, BaseException):
                _LOGGER.warning("获取 NB 每日用气失败，保留缓存数据: %s", daily_res)
            elif isinstance(daily_res, dict) and str(daily_res.get("resultCode", "")) in ("", "0"):
                fresh_daily = normalize_nb_daily_rows(daily_res)
                if fresh_daily:
                    merged_daily = merge_nb_daily_rows(
                        fresh_daily,
                        cached_nb_daily,
                        limit=NB_DAILY_CACHE_LIMIT,
                    )
                    if merged_daily != cached_nb_daily:
                        cached_nb_daily = merged_daily
                        try:
                            await nb_daily_store.async_save(
                                {
                                    "updated_at": datetime.now(tz=timezone.utc).isoformat(),
                                    "dailyUsage": merged_daily,
                                }
                            )
                        except Exception:
                            _LOGGER.exception("保存 NB 每日用气缓存失败，继续使用内存数据")
                    result["nb_daily_usage"] = merged_daily
            else:
                _LOGGER.warning(
                    "NB 每日用气接口返回异常，保留缓存数据: resultCode=%s resultMsg=%s",
                    daily_res.get("resultCode") if isinstance(daily_res, dict) else None,
                    daily_res.get("resultMsg") if isinstance(daily_res, dict) else None,
                )

        # 4. NB summary.
        if "summary" in resp_map:
            if isinstance(summary_res, BaseException):
                _LOGGER.warning("获取 NB 汇总数据失败，保留上次数据: %s", summary_res)
            elif isinstance(summary_res, dict) and str(summary_res.get("resultCode", "")) in ("", "0"):
                parsed_summary = normalize_nb_summary(summary_res)
                if parsed_summary:
                    result["nb_summary"] = parsed_summary

        # 5. NB monthly usage.
        if "monthly" in resp_map:
            if isinstance(monthly_res, BaseException):
                _LOGGER.warning("获取 NB 月度用气失败，保留上次数据: %s", monthly_res)
            elif isinstance(monthly_res, dict) and str(monthly_res.get("resultCode", "")) in ("", "0"):
                parsed_monthly = normalize_nb_monthly_usage(monthly_res)
                if parsed_monthly:
                    result["nb_monthly_usage"] = parsed_monthly

        _persist_tokens(
            hass,
            entry,
            api,
            org_id=org_id,
            org_code=org_code,
            org_name=org_name,
        )
        cached_snapshot = result
        try:
            await snapshot_store.async_save(_build_snapshot_payload(result))
        except Exception:
            _LOGGER.exception("保存燃气数据快照缓存失败")
        return result

    # schedule_info is a mutable dict shared with sensor/button entities so they
    # can surface next-refresh times without needing a coordinator update cycle.
    schedule_info: dict[str, Any] = {
        "next_data_refresh": None,
        "next_token_refresh": None,
    }

    cancel_token_timer: Callable[[], None] | None = None

    def _schedule_token_refresh(delay: float) -> None:
        """Record the next token-refresh time and arm the one-shot timer."""
        nonlocal cancel_token_timer
        if stopped:
            return
        if cancel_token_timer is not None:
            cancel_token_timer()
            cancel_token_timer = None
        schedule_info["next_token_refresh"] = datetime.fromtimestamp(
            time.time() + delay, tz=timezone.utc
        )
        cancel_token_timer = async_call_later(hass, delay, _token_refresh_job)

    def _cancel_token_refresh() -> None:
        """Cancel any pending timers on unload."""
        nonlocal stopped, cancel_token_timer, cancel_post_maint_timer
        stopped = True
        if cancel_token_timer is not None:
            cancel_token_timer()
            cancel_token_timer = None
        if cancel_post_maint_timer is not None:
            cancel_post_maint_timer()
            cancel_post_maint_timer = None

    entry.async_on_unload(_cancel_token_refresh)

    async def _token_refresh_job(_now=None) -> None:
        """Independent timer-based token refresh — decoupled from scan_interval."""
        nonlocal cancel_token_timer
        cancel_token_timer = None
        if stopped:
            return
        try:
            refreshed = await api.refresh_access_token(force=True)
            if stopped:
                return
            if refreshed:
                _persist_tokens(
                    hass,
                    entry,
                    api,
                    org_id=org_id,
                    org_code=org_code,
                    org_name=org_name,
                )
                _LOGGER.debug("定时 token 刷新成功, remain=%ss", api.bearer_remain)
            else:
                _LOGGER.warning("定时 token 刷新失败（网络问题），将在下次尝试")
        except AuthError as err:
            if stopped:
                return
            _LOGGER.warning("定时 token 刷新永久失败，触发重新授权: %s", err)
            entry.async_start_reauth(hass)
            schedule_info["next_token_refresh"] = None
            return
        if stopped:
            return
        _schedule_token_refresh(token_refresh_interval)

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name=f"towngas_{subs_id[:8]}",
        update_method=_update,
        update_interval=timedelta(seconds=scan_interval),
    )

    await coordinator.async_config_entry_first_refresh()

    _first_delay = min(token_refresh_interval, max(api.bearer_remain - 60, 60))
    _schedule_token_refresh(_first_delay)

    def _on_coordinator_update() -> None:
        if coordinator.last_update_success:
            schedule_info["next_data_refresh"] = datetime.fromtimestamp(
                time.time() + scan_interval, tz=timezone.utc
            )

    _on_coordinator_update()
    entry.async_on_unload(coordinator.async_add_listener(_on_coordinator_update))

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "api": api,
        "coordinator": coordinator,
        "schedule_info": schedule_info,
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def _async_options_updated(
        _hass: HomeAssistant, _entry: TownGasConfigEntry
    ) -> None:
        """Reload the entry only when actual options (not token data) change."""
        if (
            _entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL) == scan_interval
            and _entry.options.get(CONF_TOKEN_REFRESH_INTERVAL, DEFAULT_TOKEN_REFRESH_INTERVAL)
            == token_refresh_interval
        ):
            return
        await _hass.config_entries.async_reload(_entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: TownGasConfigEntry) -> bool:
    """Unload a config entry."""
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return ok


async def async_remove_entry(hass: HomeAssistant, entry: TownGasConfigEntry) -> None:
    """Remove persisted caches when the config entry is deleted."""
    await asyncio.gather(
        _nb_daily_store(hass, entry.entry_id).async_remove(),
        _bill_store(hass, entry.entry_id).async_remove(),
        _snapshot_store(hass, entry.entry_id).async_remove(),
    )


def _persist_tokens(
    hass: HomeAssistant,
    entry: TownGasConfigEntry,
    api: TownGasApi,
    *,
    org_id: str | None = None,
    org_code: str | None = None,
    org_name: str | None = None,
) -> None:
    """Write refreshed tokens (and resolved org metadata) back to config entry."""
    new_data = {**entry.data}
    changed = False
    items: list[tuple[str, Any]] = [
        (CONF_ACCESS_TOKEN, api.access_token),
        (CONF_REFRESH_TOKEN, api.refresh_token),
        (CONF_TOKEN_CREATE_TIME, api.token_create_time),
        (CONF_TOKEN_EXPIRES_IN, api.token_expires_in),
    ]
    if org_id:
        items.append((CONF_ORG_ID, org_id))
    if org_code:
        items.append((CONF_ORG_CODE, org_code))
    if org_name:
        items.append((CONF_ORG_NAME, org_name))
    for key, val in items:
        if new_data.get(key) != val:
            new_data[key] = val
            changed = True
    if changed:
        hass.config_entries.async_update_entry(entry, data=new_data)
