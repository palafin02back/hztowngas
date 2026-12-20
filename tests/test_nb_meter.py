"""Unit tests for TownGas NB meter helpers and API client."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from typing import Any

COMPONENT_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "hztowngas"
PACKAGE_NAME = "_hztowngas_test"
PACKAGE = types.ModuleType(PACKAGE_NAME)
PACKAGE.__path__ = [str(COMPONENT_DIR)]
sys.modules[PACKAGE_NAME] = PACKAGE


def _load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(
        f"{PACKAGE_NAME}.{name}",
        COMPONENT_DIR / filename,
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


if "aiohttp" not in sys.modules:
    try:
        import aiohttp  # noqa: F401
    except ModuleNotFoundError:
        aiohttp_stub = types.ModuleType("aiohttp")
        aiohttp_stub.ClientSession = object  # type: ignore[attr-defined]
        aiohttp_helpers = types.SimpleNamespace(quote=lambda s, safe="": s)
        aiohttp_stub.helpers = aiohttp_helpers  # type: ignore[attr-defined]
        sys.modules["aiohttp"] = aiohttp_stub

CONST = _load_module("const", "const.py")
NB = _load_module("nb_meter", "nb_meter.py")
API = _load_module("api", "api.py")


class NbMeterHelperTests(unittest.TestCase):
    def test_normalize_nb_daily_rows_sorts_ascending_and_parses_numbers(self) -> None:
        raw = {
            "resultCode": "0",
            "datas": [
                {
                    "reportDate": "2026-12-20",
                    "beginReading": "3201",
                    "endReading": "3216",
                    "gasVolume": "15",
                    "price": "3.72",
                },
                {
                    "reportDate": "2026-12-19",
                    "beginReading": "3189",
                    "endReading": "3201",
                    "gasVolume": "12",
                    "price": "3.72",
                },
                {
                    "reportDate": "",
                    "gasVolume": "5",
                },
            ],
        }
        rows = NB.normalize_nb_daily_rows(raw)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["date"], "2026-12-19")
        self.assertEqual(rows[0]["gas_usage_m3"], 12.0)
        self.assertEqual(rows[1]["date"], "2026-12-20")
        self.assertEqual(rows[1]["gas_usage_m3"], 15.0)
        self.assertEqual(rows[1]["unit_price_cny_per_m3"], 3.72)
        self.assertEqual(rows[1]["begin_reading_m3"], 3201.0)
        self.assertEqual(rows[1]["end_reading_m3"], 3216.0)

    def test_merge_nb_daily_rows_fresh_wins_and_respects_limit(self) -> None:
        cached = [
            {"date": "2026-12-18", "gas_usage_m3": 10.0, "unit_price_cny_per_m3": 3.1},
            {"date": "2026-12-19", "gas_usage_m3": 11.0, "unit_price_cny_per_m3": 3.1},
        ]
        fresh = [
            {"date": "2026-12-19", "gas_usage_m3": 12.0, "unit_price_cny_per_m3": 3.72},
            {"date": "2026-12-20", "gas_usage_m3": 15.0, "unit_price_cny_per_m3": 3.72},
        ]
        merged = NB.merge_nb_daily_rows(fresh, cached, limit=2)
        self.assertEqual([r["date"] for r in merged], ["2026-12-19", "2026-12-20"])
        self.assertEqual(merged[0]["gas_usage_m3"], 12.0)
        self.assertEqual(merged[0]["unit_price_cny_per_m3"], 3.72)

    def test_normalize_nb_summary(self) -> None:
        summary = NB.normalize_nb_summary(
            {
                "resultCode": "0",
                "datas": [
                    {
                        "monthAmount": "0",
                        "allAmount": "3082.5",
                        "unpaidSum": "0",
                        "savingSum": "12.50",
                    }
                ],
            }
        )
        self.assertEqual(
            summary,
            {
                "month_amount": 0.0,
                "all_amount": 3082.5,
                "unpaid_sum": 0.0,
                "saving_sum": 12.5,
            },
        )

    def test_normalize_nb_monthly_usage_groups_multi_tier_rows(self) -> None:
        payload = {
            "resultCode": "0",
            "datas": [
                {
                    "yrMonth": "202604",
                    "totalAmount": "26",
                    "totalChrgSum": "113.15",
                    "totalUnPaidSum": "0",
                    "lastReading": "2885",
                    "currReading": "2911",
                    "billAmount": "5",
                    "price": "3.1",
                    "chrgSum": "15.5",
                },
                {
                    "yrMonth": "202604",
                    "totalAmount": "26",
                    "totalChrgSum": "113.15",
                    "totalUnPaidSum": "0",
                    "lastReading": "2885",
                    "currReading": "2911",
                    "billAmount": "21",
                    "price": "4.65",
                    "chrgSum": "97.65",
                },
                {
                    "yrMonth": "202611",
                    "totalAmount": "88",
                    "totalChrgSum": "272.8",
                    "totalUnPaidSum": "0",
                    "lastReading": "2995",
                    "currReading": "3083",
                    "billAmount": "88",
                    "price": "3.1",
                    "chrgSum": "272.8",
                },
            ],
        }
        months = NB.normalize_nb_monthly_usage(payload)
        self.assertEqual([m["yrMonth"] for m in months], ["202611", "202604"])

        april = months[1]
        self.assertEqual(april["gas_usage_m3"], 26.0)
        self.assertEqual(april["amount"], 113.15)
        self.assertEqual(april["highest_unit_price_cny_per_m3"], 4.65)
        self.assertAlmostEqual(april["weighted_average_price_cny_per_m3"], 4.3519, places=4)
        self.assertEqual(len(april["tiers"]), 2)

    def test_nb_daily_for_attributes_includes_estimated_cost(self) -> None:
        rows = [
            {"date": "2026-12-19", "gas_usage_m3": 10.0, "unit_price_cny_per_m3": 3.72},
            {"date": "2026-12-20", "gas_usage_m3": 15.0, "unit_price_cny_per_m3": 3.72},
            {"date": "2026-12-18", "gas_usage_m3": 8.0},
        ]
        out = NB.nb_daily_for_attributes(rows, limit=10)
        self.assertEqual([r["date"] for r in out], ["2026-12-18", "2026-12-19", "2026-12-20"])
        self.assertNotIn("estimated_cost_cny", out[0])
        self.assertEqual(out[1]["estimated_cost_cny"], 37.2)
        self.assertEqual(out[2]["estimated_cost_cny"], 55.8)

    def test_summarize_nb_daily_usage_rollups_and_empty(self) -> None:
        empty = NB.summarize_nb_daily_usage([])
        self.assertIsNone(empty["yesterday_date"])
        self.assertIsNone(empty["recent_7d_usage_m3"])
        self.assertEqual(empty["daily_summary"], "暂无每日用气数据")

        rows = NB.nb_daily_for_attributes(
            [
                {"date": "2026-11-30", "gas_usage_m3": 5.0, "unit_price_cny_per_m3": 3.0},
                {"date": "2026-12-14", "gas_usage_m3": 10.0, "unit_price_cny_per_m3": 3.72},
                {"date": "2026-12-19", "gas_usage_m3": 12.0, "unit_price_cny_per_m3": 3.72},
                {"date": "2026-12-20", "gas_usage_m3": 15.0, "unit_price_cny_per_m3": 3.72},
            ]
        )
        summary = NB.summarize_nb_daily_usage(rows)
        self.assertEqual(summary["yesterday_date"], "2026-12-19")
        self.assertEqual(summary["yesterday_usage_m3"], 12.0)
        self.assertEqual(summary["yesterday_cost_cny"], 44.64)
        self.assertEqual(summary["recent_7d_usage_m3"], 37.0)
        self.assertEqual(summary["recent_7d_cost_cny"], 137.64)
        self.assertEqual(summary["recent_30d_usage_m3"], 42.0)
        self.assertEqual(summary["recent_30d_cost_cny"], 152.64)
        self.assertEqual(summary["current_month_usage_m3"], 37.0)
        self.assertEqual(summary["current_month_cost_cny"], 137.64)
        lines = summary["daily_summary"].splitlines()
        self.assertEqual(lines[0], "2026-12-20: 15.0m³ / ¥55.80")
        self.assertEqual(lines[1], "2026-12-19: 12.0m³ / ¥44.64")

    def test_bill_history_sensor_uses_compact_latest_month_state(self) -> None:
        sensor_src = (COMPONENT_DIR / "sensor.py").read_text(encoding="utf-8")
        marker = "class TownGasBillHistorySensor"
        self.assertIn(marker, sensor_src)
        block = sensor_src.split(marker, 1)[1].split("class TownGasPreviousGasUsageSensor", 1)[0]
        self.assertIn("return self._latest_billing_month(_bills(self.coordinator))", block)
        self.assertIn('"latest_billing_month":', block)
        self.assertIn('"bill_count":', block)
        self.assertIn('"summary": format_gas_usage_summary(bills, limit=12)', block)
        self.assertIn('"bills": bills', block)


class _FakeResponse:
    def __init__(self, body: dict[str, Any], status: int = 200) -> None:
        self.status = status
        self._body = body

    async def text(self) -> str:
        return json.dumps(self._body, ensure_ascii=False)

    async def json(self, content_type=None) -> dict[str, Any]:
        return self._body

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


class _FakeSession:
    def __init__(self, routes: dict[str, list[_FakeResponse]]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("GET", url, kwargs))
        for key, responses in self.routes.items():
            if key in url:
                return responses.pop(0)
        raise AssertionError(f"Unexpected GET {url}")

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("POST", url, kwargs))
        for key, responses in self.routes.items():
            if key in url:
                return responses.pop(0)
        raise AssertionError(f"Unexpected POST {url}")


class ApiNbTests(unittest.IsolatedAsyncioTestCase):
    async def test_resolve_org_id_does_not_require_bearer_token(self) -> None:
        session = _FakeSession(
            {
                "/org/orgList": [
                    _FakeResponse(
                        {
                            "resultCode": "0",
                            "datas": [{"orgId": "org-hz", "orgCode": "YH0105"}],
                        }
                    )
                ]
            }
        )
        api = API.TownGasApi(session)
        org_id = await api.resolve_org_id()
        self.assertEqual(org_id, "org-hz")
        _, _, kwargs = session.calls[0]
        self.assertNotIn("Authorization", kwargs["headers"])

    async def test_business_auth_error_20001_refreshes_and_retries(self) -> None:
        session = _FakeSession(
            {
                "/gasConsumption/queryNbuserRecordreport": [
                    _FakeResponse({"resultCode": "20001", "resultMsg": "expired"}),
                    _FakeResponse(
                        {
                            "resultCode": "0",
                            "datas": [
                                {
                                    "reportDate": "2026-12-20",
                                    "beginReading": "3201",
                                    "endReading": "3216",
                                    "gasVolume": "15",
                                    "price": "3.72",
                                }
                            ],
                        }
                    ),
                ],
                "/oauth/authorize2/refreshToken": [
                    _FakeResponse(
                        {
                            "access_token": "new-tok",
                            "refresh_token": "new-ref",
                            "expires_in": 7200,
                        }
                    )
                ],
            }
        )
        api = API.TownGasApi(
            session,
            access_token="old-tok",
            refresh_token="old-ref",
            token_create_time=9999999999.0,
            token_expires_in=7200,
        )
        res = await api.query_nb_daily_usage("123456", "org-hz", "2026-12-01", "2026-12-20")
        self.assertEqual(res["resultCode"], "0")
        self.assertEqual(api.access_token, "new-tok")
        self.assertEqual(api.refresh_token, "new-ref")


if __name__ == "__main__":
    unittest.main()
