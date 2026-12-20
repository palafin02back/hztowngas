"""Diagnostics support for TownGas Meter."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_ACCESS_TOKEN,
    CONF_ORG_ID,
    CONF_REFRESH_TOKEN,
    CONF_SUBS_CODE,
    CONF_SUBS_ID,
    DOMAIN,
)

TO_REDACT = {
    CONF_ACCESS_TOKEN,
    CONF_REFRESH_TOKEN,
    CONF_SUBS_ID,
    CONF_SUBS_CODE,
    CONF_ORG_ID,
    "auth_code",
    "subsId",
    "subsCode",
    "orgId",
    # Personal / meter PII
    "subsName",
    "subsAddr",
    "subsAddress",
    "displayAddr",
    "desplayAddr",
    "displayAddress",
    "address",
    "resId",
    "meter_number",
    "meterNo",
    "phone",
    "mobile",
    "userName",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for a config entry with sensitive fields redacted."""
    entry_data = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    coordinator = entry_data.get("coordinator")
    schedule_info = entry_data.get("schedule_info", {})

    raw_data = coordinator.data if coordinator and isinstance(coordinator.data, dict) else {}
    summary: dict[str, Any] = {
        "last_update_success": coordinator.last_update_success if coordinator else None,
        "org_code": raw_data.get("org_code"),
        "org_name": raw_data.get("org_name"),
        "balance": raw_data.get("balance"),
        "arrears": raw_data.get("arrears"),
        "bill_count": len(raw_data.get("bills") or []) if isinstance(raw_data.get("bills"), list) else 0,
        "nb_daily_days": (
            len(raw_data.get("nb_daily_usage") or [])
            if isinstance(raw_data.get("nb_daily_usage"), list)
            else 0
        ),
        "nb_monthly_count": (
            len(raw_data.get("nb_monthly_usage") or [])
            if isinstance(raw_data.get("nb_monthly_usage"), list)
            else 0
        ),
        "has_gas_price": bool(raw_data.get("gas_price")),
        "next_data_refresh": (
            schedule_info["next_data_refresh"].isoformat()
            if schedule_info.get("next_data_refresh") is not None
            else None
        ),
        "next_token_refresh": (
            schedule_info["next_token_refresh"].isoformat()
            if schedule_info.get("next_token_refresh") is not None
            else None
        ),
    }

    return {
        "entry": {
            "entry_id": entry.entry_id,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "coordinator": summary,
        "data": async_redact_data(raw_data, TO_REDACT),
    }
