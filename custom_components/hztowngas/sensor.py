"""Sensor platform for TownGas Meter."""

from __future__ import annotations

from datetime import datetime
import logging
from typing import Any
import zoneinfo

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)
from homeassistant.util import dt as dt_util

from .const import (
    CONF_SUBS_CODE,
    CONF_SUBS_ID,
    DOMAIN,
    NB_DAILY_ATTRIBUTE_LIMIT,
)
from .model import (
    calculate_gas_totals,
    format_gas_usage_summary,
    history_bills_for_chart,
)
from .nb_meter import nb_daily_for_attributes, summarize_nb_daily_usage

_LOGGER = logging.getLogger(__name__)
_CST = zoneinfo.ZoneInfo("Asia/Shanghai")


def _device_info(subs_id: str, subs_code: str) -> dict[str, Any]:
    return {
        "identifiers": {(DOMAIN, subs_id)},
        "name": f"港华燃气表 {subs_code}",
        "manufacturer": "港华燃气",
        "model": "NB-IoT 燃气表",
    }


def _bills(coordinator: DataUpdateCoordinator) -> list[dict[str, Any]]:
    rows = (coordinator.data or {}).get("bills")
    return rows if isinstance(rows, list) else []


def _latest_gas_bill(coordinator: DataUpdateCoordinator) -> dict[str, Any] | None:
    for bill in _bills(coordinator):
        if isinstance(bill, dict) and str(bill.get("fee_type") or "G") == "G":
            return bill
    return None


def _gas_totals(coordinator: DataUpdateCoordinator) -> dict[str, Any]:
    now = datetime.now(tz=_CST)
    return calculate_gas_totals(_bills(coordinator), now.year, now.month)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensors from a config entry."""
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator: DataUpdateCoordinator = data["coordinator"]
    schedule_info: dict = data["schedule_info"]
    subs_id = entry.data[CONF_SUBS_ID]
    subs_code = entry.data.get(CONF_SUBS_CODE, subs_id[:8])

    async_add_entities(
        [
            # Existing entities (preserved unique_ids for seamless upgrade)
            TownGasMeterSensor(coordinator, entry, subs_id, subs_code, schedule_info),
            TownGasNbDailyUsageSensor(coordinator, subs_id, subs_code),
            TownGasNbCurrentPriceSensor(coordinator, subs_id, subs_code),
            TownGasNbMonthlyUsageSensor(coordinator, subs_id, subs_code),
            # Account & billing sensors
            TownGasAccountBalanceSensor(coordinator, subs_id, subs_code),
            TownGasArrearsSensor(coordinator, subs_id, subs_code),
            TownGasLatestBillSensor(coordinator, subs_id, subs_code),
            TownGasBillHistorySensor(coordinator, subs_id, subs_code),
            # Previous gas bill breakdown
            TownGasPreviousGasUsageSensor(coordinator, subs_id, subs_code),
            TownGasPreviousGasCostSensor(coordinator, subs_id, subs_code),
            TownGasPreviousGasUnitPriceSensor(coordinator, subs_id, subs_code),
            # Rolling 12-month & calendar-year totals
            TownGasRecentYearGasUsageSensor(coordinator, subs_id, subs_code),
            TownGasRecentYearGasCostSensor(coordinator, subs_id, subs_code),
            TownGasCurrentYearGasUsageSensor(coordinator, subs_id, subs_code),
            TownGasCurrentYearGasCostSensor(coordinator, subs_id, subs_code),
        ],
    )


class _TownGasBaseSensor(CoordinatorEntity, SensorEntity):
    """Base sensor attaching to the account's shared device."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
        *,
        unique_suffix: str,
        translation_key: str,
    ) -> None:
        super().__init__(coordinator)
        self._subs_id = subs_id
        self._subs_code = subs_code
        self._attr_unique_id = f"towngas_{subs_id}_{unique_suffix}"
        self._attr_translation_key = translation_key

    @property
    def device_info(self) -> dict[str, Any]:
        return _device_info(self._subs_id, self._subs_code)


class TownGasMeterSensor(_TownGasBaseSensor):
    """Gas meter total reading in m³."""

    _attr_device_class = SensorDeviceClass.GAS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_icon = "mdi:meter-gas"
    _attr_suggested_display_precision = 0

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        entry: ConfigEntry,
        subs_id: str,
        subs_code: str,
        schedule_info: dict,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="reading",
            translation_key="gas_meter_reading",
        )
        self._schedule_info = schedule_info

    def _get_curr_reading(self) -> str | None:
        """Read readingRptList[0].currReading, falling back to gasFee.currReading."""
        datas = (self.coordinator.data or {}).get("datas")
        if not isinstance(datas, dict):
            return None
        lst = datas.get("readingRptList")
        if lst and isinstance(lst, list):
            first = lst[0]
            if isinstance(first, dict) and first.get("currReading") is not None:
                return first.get("currReading")
        gas_fee = datas.get("gasFee")
        if isinstance(gas_fee, dict):
            return gas_fee.get("currReading")
        return None

    @property
    def native_value(self) -> float | None:
        raw = self._get_curr_reading()
        if raw is None:
            return None
        try:
            return float(raw)
        except (ValueError, TypeError):
            return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        coord_data = self.coordinator.data or {}
        datas = coord_data.get("datas", {})
        if not isinstance(datas, dict):
            return {}
        attrs: dict[str, Any] = {}
        for key in (
            "subsCode",
            "subsName",
            "subsAddr",
            "chargeType",
            "totalFee",
            "errorCode",
            "errorMsg",
            "savingSum",
        ):
            val = datas.get(key)
            if val is not None:
                attrs[key] = val
        lst = datas.get("readingRptList")
        if lst and isinstance(lst, list) and lst:
            rpt = lst[0]
            if isinstance(rpt, dict):
                for k in ("recordDate", "resId", "amount"):
                    if rpt.get(k) is not None:
                        attrs[k] = rpt[k]
        gas_fee = datas.get("gasFee")
        if isinstance(gas_fee, dict):
            for k in (
                "lastReading",
                "totalAmount",
                "totalFee",
                "recordDate",
                "orgShortName",
                "orgCode",
            ):
                if gas_fee.get(k) is not None:
                    attrs.setdefault(k, gas_fee[k])
            fee_list = gas_fee.get("gasFeeList")
            if fee_list and isinstance(fee_list, list) and isinstance(fee_list[0], dict):
                bill = fee_list[0]
                for k in (
                    "yrMonth",
                    "amount",
                    "price",
                    "chrgSum",
                    "unpaidFee",
                    "paidSum",
                    "lateFeeDate",
                    "lastReading",
                    "currReading",
                ):
                    if bill.get(k) is not None:
                        attrs.setdefault(f"bill_{k}", bill[k])

        for meta_key in ("org_code", "org_name"):
            if coord_data.get(meta_key):
                attrs.setdefault(meta_key, coord_data[meta_key])

        chart_bills = history_bills_for_chart(_bills(self.coordinator), limit=12)
        if chart_bills:
            attrs["historyBills"] = chart_bills

        now = dt_util.utcnow()
        for key in ("next_data_refresh", "next_token_refresh"):
            ts = self._schedule_info.get(key)
            if ts is not None:
                delta = int((ts - now).total_seconds())
                attrs[key] = ts.isoformat()
                attrs[f"{key}_in"] = f"{max(delta, 0)}s"

        return attrs


class TownGasNbDailyUsageSensor(_TownGasBaseSensor):
    """Latest daily gas usage reported by NB-IoT meter (with 90-day history)."""

    _attr_device_class = SensorDeviceClass.GAS
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_icon = "mdi:chart-bar"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="nb_daily_usage",
            translation_key="nb_daily_gas_usage",
        )

    def _daily_rows(self) -> list[dict[str, Any]]:
        rows = (self.coordinator.data or {}).get("nb_daily_usage")
        return rows if isinstance(rows, list) else []

    def _latest_row(self) -> dict[str, Any] | None:
        rows = self._daily_rows()
        return rows[-1] if rows else None

    @property
    def native_value(self) -> float | None:
        latest = self._latest_row()
        if not latest:
            return None
        val = latest.get("gas_usage_m3")
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        rows = self._daily_rows()
        latest = rows[-1] if rows else {}
        history = nb_daily_for_attributes(rows, limit=NB_DAILY_ATTRIBUTE_LIMIT)
        usage = latest.get("gas_usage_m3")
        price = latest.get("unit_price_cny_per_m3")
        estimated_cost = (
            round(float(usage) * float(price), 2)
            if isinstance(usage, (int, float)) and isinstance(price, (int, float))
            else None
        )
        attrs: dict[str, Any] = {
            "date": latest.get("date"),
            "begin_reading_m3": latest.get("begin_reading_m3"),
            "end_reading_m3": latest.get("end_reading_m3"),
            "unit_price_cny_per_m3": price,
            "estimated_cost_cny": estimated_cost,
            "historyDailyUsage": history,
            "history_days": len(history),
            "history_start_date": history[0]["date"] if history else None,
            "history_end_date": history[-1]["date"] if history else None,
        }
        attrs.update(summarize_nb_daily_usage(history))
        return attrs


class TownGasNbCurrentPriceSensor(_TownGasBaseSensor):
    """Current gas unit price (prefers gasStepFee, falls back to NB daily report)."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "CNY/m³"
    _attr_icon = "mdi:currency-cny"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="nb_current_price",
            translation_key="nb_current_gas_price",
        )

    @property
    def native_value(self) -> float | None:
        data = self.coordinator.data or {}
        gas_price = data.get("gas_price")
        if isinstance(gas_price, dict):
            price = gas_price.get("currentPrice")
            if isinstance(price, (int, float)):
                return float(price)
        daily = data.get("nb_daily_usage")
        if isinstance(daily, list) and daily:
            price = daily[-1].get("unit_price_cny_per_m3")
            if isinstance(price, (int, float)):
                return float(price)
        monthly = data.get("nb_monthly_usage")
        if isinstance(monthly, list) and monthly:
            price = monthly[0].get("highest_unit_price_cny_per_m3")
            if isinstance(price, (int, float)):
                return float(price)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        gas_price = data.get("gas_price") if isinstance(data.get("gas_price"), dict) else {}
        daily = data.get("nb_daily_usage")
        latest_daily = daily[-1] if isinstance(daily, list) and daily else {}
        monthly = data.get("nb_monthly_usage")
        latest_monthly = monthly[0] if isinstance(monthly, list) and monthly else {}
        return {
            "stepName": gas_price.get("currentStepName"),
            "buyamount": gas_price.get("buyamount"),
            "stepList": gas_price.get("stepList", []),
            "currentStep": gas_price.get("currentStep"),
            "date": latest_daily.get("date"),
            "latest_month": latest_monthly.get("yrMonth"),
            "latest_month_tiers": latest_monthly.get("tiers", []),
        }


class TownGasNbMonthlyUsageSensor(_TownGasBaseSensor):
    """Latest billed monthly gas usage from NB-IoT meter (with 12-month history)."""

    _attr_device_class = SensorDeviceClass.GAS
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_icon = "mdi:calendar-month"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="nb_monthly_usage",
            translation_key="nb_monthly_gas_usage",
        )

    def _monthly_rows(self) -> list[dict[str, Any]]:
        rows = (self.coordinator.data or {}).get("nb_monthly_usage")
        return rows if isinstance(rows, list) else []

    @property
    def native_value(self) -> float | None:
        rows = self._monthly_rows()
        if not rows:
            return None
        val = rows[0].get("gas_usage_m3")
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        rows = self._monthly_rows()
        latest = rows[0] if rows else {}
        summary = data.get("nb_summary")
        if not isinstance(summary, dict):
            summary = {}
        attrs: dict[str, Any] = {
            "yrMonth": latest.get("yrMonth"),
            "amount": latest.get("amount"),
            "unpaid_amount": latest.get("unpaid_amount"),
            "last_reading_m3": latest.get("last_reading_m3"),
            "curr_reading_m3": latest.get("curr_reading_m3"),
            "weighted_average_price_cny_per_m3": latest.get("weighted_average_price_cny_per_m3"),
            "highest_unit_price_cny_per_m3": latest.get("highest_unit_price_cny_per_m3"),
            "tiers": latest.get("tiers", []),
            "historyMonthlyUsage": rows,
        }
        for key in ("month_amount", "all_amount", "unpaid_sum", "saving_sum"):
            if key in summary:
                attrs[key] = summary[key]
        return attrs


class TownGasAccountBalanceSensor(_TownGasBaseSensor):
    """Prepaid account balance in CNY."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "CNY"
    _attr_icon = "mdi:wallet"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="account_balance",
            translation_key="account_balance",
        )

    @property
    def native_value(self) -> float | None:
        val = (self.coordinator.data or {}).get("balance")
        return float(val) if isinstance(val, (int, float)) else None


class TownGasArrearsSensor(_TownGasBaseSensor):
    """Total unpaid arrears in CNY."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "CNY"
    _attr_icon = "mdi:cash-remove"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="arrears",
            translation_key="arrears",
        )

    @property
    def native_value(self) -> float | None:
        val = (self.coordinator.data or {}).get("arrears")
        return float(val) if isinstance(val, (int, float)) else None


class TownGasLatestBillSensor(_TownGasBaseSensor):
    """Most recent bill total charge in CNY."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "CNY"
    _attr_icon = "mdi:receipt-text"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="latest_bill",
            translation_key="latest_bill",
        )

    @property
    def native_value(self) -> float | None:
        bill = _latest_gas_bill(self.coordinator)
        if not bill:
            rows = _bills(self.coordinator)
            bill = rows[0] if rows else None
        if not bill:
            return None
        val = bill.get("amount")
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        bill = _latest_gas_bill(self.coordinator)
        if not bill:
            rows = _bills(self.coordinator)
            bill = rows[0] if rows else {}
        return {
            key: bill.get(key)
            for key in (
                "yrMonth",
                "fee_type",
                "gas_usage_m3",
                "unit_price_cny_per_m3",
                "weighted_average_price_cny_per_m3",
                "unpaid_amount",
                "late_fee",
                "balance_deduction",
                "status",
                "state_name",
                "meter_number",
                "last_record_date",
                "curr_record_date",
            )
            if bill.get(key) is not None
        }


class TownGasBillHistorySensor(_TownGasBaseSensor):
    """Compact text summary of recent gas bills with structured history attribute."""

    _attr_icon = "mdi:history"

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="bill_history",
            translation_key="bill_history",
        )

    @staticmethod
    def _latest_billing_month(bills: list[dict[str, Any]]) -> str | None:
        if not bills:
            return None
        ym = str(bills[0].get("yrMonth") or "").strip()
        if len(ym) == 6 and ym.isdigit():
            return f"{ym[:4]}-{ym[4:6]}"
        return ym or None

    @property
    def native_value(self) -> str | None:
        return self._latest_billing_month(_bills(self.coordinator))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        bills = _bills(self.coordinator)
        return {
            "latest_billing_month": self._latest_billing_month(bills),
            "bill_count": len(bills),
            "summary": format_gas_usage_summary(bills, limit=12),
            "bills": bills,
        }


class TownGasPreviousGasUsageSensor(_TownGasBaseSensor):
    """Latest billed gas consumption in m³."""

    _attr_device_class = SensorDeviceClass.GAS
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_icon = "mdi:fire"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="previous_gas_usage",
            translation_key="previous_gas_usage",
        )

    @property
    def native_value(self) -> float | None:
        bill = _latest_gas_bill(self.coordinator)
        val = bill.get("gas_usage_m3") if bill else None
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        bill = _latest_gas_bill(self.coordinator) or {}
        return {
            k: bill.get(k)
            for k in (
                "yrMonth",
                "previous_reading_m3",
                "current_reading_m3",
                "last_record_date",
                "curr_record_date",
            )
            if bill.get(k) is not None
        }


class TownGasPreviousGasCostSensor(_TownGasBaseSensor):
    """Latest billed gas cost in CNY."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "CNY"
    _attr_icon = "mdi:cash"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="previous_gas_cost",
            translation_key="previous_gas_cost",
        )

    @property
    def native_value(self) -> float | None:
        bill = _latest_gas_bill(self.coordinator)
        val = bill.get("amount") if bill else None
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        bill = _latest_gas_bill(self.coordinator) or {}
        return {
            k: bill.get(k)
            for k in (
                "yrMonth",
                "unpaid_amount",
                "balance_deduction",
                "status",
                "state_name",
                "tariff_tiers",
            )
            if bill.get(k) is not None
        }


class TownGasPreviousGasUnitPriceSensor(_TownGasBaseSensor):
    """Unit price of the latest billed gas cycle in CNY/m³."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "CNY/m³"
    _attr_icon = "mdi:tag-outline"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="previous_gas_unit_price",
            translation_key="previous_gas_unit_price",
        )

    @property
    def native_value(self) -> float | None:
        bill = _latest_gas_bill(self.coordinator)
        if not bill:
            return None
        val = bill.get("unit_price_cny_per_m3")
        if not isinstance(val, (int, float)):
            val = bill.get("weighted_average_price_cny_per_m3")
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        bill = _latest_gas_bill(self.coordinator) or {}
        return {
            k: bill.get(k)
            for k in ("yrMonth", "weighted_average_price_cny_per_m3", "tariff_tiers")
            if bill.get(k) is not None
        }


class TownGasRecentYearGasUsageSensor(_TownGasBaseSensor):
    """Rolling 12-calendar-month gas usage total in m³."""

    _attr_device_class = SensorDeviceClass.GAS
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_icon = "mdi:calendar-clock"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="recent_year_gas_usage",
            translation_key="recent_year_gas_usage",
        )

    @property
    def native_value(self) -> float | None:
        if not _bills(self.coordinator):
            return None
        return float(_gas_totals(self.coordinator)["recent_year_usage_m3"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        totals = _gas_totals(self.coordinator)
        return {
            "bill_count": totals["recent_year_bill_count"],
            "start_month": totals["recent_year_start_month"],
            "end_month": totals["recent_year_end_month"],
        }


class TownGasRecentYearGasCostSensor(_TownGasBaseSensor):
    """Rolling 12-calendar-month gas cost total in CNY."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "CNY"
    _attr_icon = "mdi:cash-multiple"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="recent_year_gas_cost",
            translation_key="recent_year_gas_cost",
        )

    @property
    def native_value(self) -> float | None:
        if not _bills(self.coordinator):
            return None
        return float(_gas_totals(self.coordinator)["recent_year_cost_cny"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        totals = _gas_totals(self.coordinator)
        return {
            "bill_count": totals["recent_year_bill_count"],
            "start_month": totals["recent_year_start_month"],
            "end_month": totals["recent_year_end_month"],
        }


class TownGasCurrentYearGasUsageSensor(_TownGasBaseSensor):
    """Current calendar-year gas usage total in m³."""

    _attr_device_class = SensorDeviceClass.GAS
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_icon = "mdi:calendar-today"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="current_year_gas_usage",
            translation_key="current_year_gas_usage",
        )

    @property
    def native_value(self) -> float | None:
        if not _bills(self.coordinator):
            return None
        return float(_gas_totals(self.coordinator)["current_year_usage_m3"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        totals = _gas_totals(self.coordinator)
        return {
            "year": totals["current_year"],
            "bill_count": totals["current_year_bill_count"],
        }


class TownGasCurrentYearGasCostSensor(_TownGasBaseSensor):
    """Current calendar-year gas cost total in CNY."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "CNY"
    _attr_icon = "mdi:currency-cny"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        subs_id: str,
        subs_code: str,
    ) -> None:
        super().__init__(
            coordinator,
            subs_id,
            subs_code,
            unique_suffix="current_year_gas_cost",
            translation_key="current_year_gas_cost",
        )

    @property
    def native_value(self) -> float | None:
        if not _bills(self.coordinator):
            return None
        return float(_gas_totals(self.coordinator)["current_year_cost_cny"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        totals = _gas_totals(self.coordinator)
        return {
            "year": totals["current_year"],
            "bill_count": totals["current_year_bill_count"],
        }
