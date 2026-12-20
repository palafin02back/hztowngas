"""Offline unit tests for model.py (balance, arrears, gasStepFee, bills, totals)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types
import unittest

COMPONENT_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "hztowngas"
PACKAGE_NAME = "_hztowngas_model_test"
PACKAGE = types.ModuleType(PACKAGE_NAME)
PACKAGE.__path__ = [str(COMPONENT_DIR)]
sys.modules[PACKAGE_NAME] = PACKAGE


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(
        f"{PACKAGE_NAME}.{name}",
        COMPONENT_DIR / filename,
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_load("const", "const.py")
MODEL = _load("model", "model.py")


class ModelHelperTests(unittest.TestCase):
    def test_extract_balance_and_arrears(self) -> None:
        payload = {
            "resultCode": "0",
            "datas": {
                "savingSum": "128.50",
                "totalGasFee": "12.30",
                "totalBizFee": "5.20",
            },
        }
        self.assertEqual(MODEL.extract_balance(payload), 128.5)
        self.assertEqual(MODEL.extract_arrears(payload), 17.5)

        fallback_total_fee = {"datas": {"totalFee": "42.00", "gasFee": {"savingSum": "10.00"}}}
        self.assertEqual(MODEL.extract_balance(fallback_total_fee), 10.0)
        self.assertEqual(MODEL.extract_arrears(fallback_total_fee), 42.0)

        from_unpaid_rows = {
            "datas": {
                "gasFee": {
                    "gasFeeList": [
                        {"yrMonth": "202611", "chrgSum": "31.0", "unpaidFee": "11.0"},
                        {"yrMonth": "202610", "chrgSum": "31.0", "unpaidFee": "0"},
                    ]
                }
            }
        }
        self.assertEqual(MODEL.extract_arrears(from_unpaid_rows), 11.0)

    def test_normalize_gas_price_selects_tier_by_buyamount(self) -> None:
        raw = {
            "resultCode": "0",
            "datas": {
                "buyamount": "450",
                "stepList": [
                    {"step": 1, "stepName": "第一阶梯", "startAmount": "0", "endAmount": "300", "price": "3.10"},
                    {"step": 2, "stepName": "第二阶梯", "startAmount": "300", "endAmount": "600", "price": "3.72"},
                    {"step": 3, "stepName": "第三阶梯", "startAmount": "600", "endAmount": "0", "price": "4.65"},
                ],
            },
        }
        info = MODEL.normalize_gas_price(raw)
        self.assertEqual(info["buyamount"], 450.0)
        self.assertEqual(info["currentStep"], 2)
        self.assertEqual(info["currentStepName"], "第二阶梯")
        self.assertEqual(info["currentPrice"], 3.72)

        # Above top tier falls back to last step
        raw_high = {
            "datas": {
                "buyamount": "1200",
                "stepList": raw["datas"]["stepList"],
            }
        }
        info_high = MODEL.normalize_gas_price(raw_high)
        self.assertEqual(info_high["currentStep"], 3)
        self.assertEqual(info_high["currentPrice"], 4.65)

    def test_normalize_gas_price_hangzhou_maxmount_keys(self) -> None:
        raw = {
            "resultCode": "0",
            "datas": {
                "buyamount": "310",
                "stepList": [
                    {"step": 1, "stepName": "一阶气价", "minMount": "0", "maxMount": "276", "price": "3.10"},
                    {"step": 2, "stepName": "二阶气价", "minMount": "276", "maxMount": "1280", "price": "3.72"},
                    {"step": 3, "stepName": "三阶气价", "minMount": "1280", "maxMount": "0", "price": "4.65"},
                ],
            },
        }
        info = MODEL.normalize_gas_price(raw)
        self.assertEqual(info["currentStep"], 2)
        self.assertEqual(info["currentStepName"], "二阶气价")
        self.assertEqual(info["currentPrice"], 3.72)

    def test_normalize_bills_unwraps_nested_gasfeelist_and_drops_stubs(self) -> None:
        history = {
            "resultCode": "0",
            "datas": [
                {
                    "yrMonth": "2026-11",
                    "lastRecordDate": "20261001",
                    "currRecordDate": "20261101",
                    "gasFeeList": [
                        {
                            "yrMonth": "202611",
                            "amount": "88",
                            "price": "3.1",
                            "chrgSum": "272.80",
                            "lastReading": "2995",
                            "currReading": "3083",
                            "feetype": "燃气费",
                            "state": "C",
                        }
                    ],
                },
                {
                    "yrMonth": "2026-10",
                    "gasFeeList": [],
                },
            ],
        }
        bills = MODEL.normalize_bills(history_payload=history)
        self.assertEqual(len(bills), 1)
        nov = bills[0]
        self.assertEqual(nov["yrMonth"], "202611")
        self.assertEqual(nov["fee_type"], "G")
        self.assertEqual(nov["gas_usage_m3"], 88.0)
        self.assertEqual(nov["amount"], 272.8)
        self.assertEqual(nov["previous_reading_m3"], 2995.0)
        self.assertEqual(nov["current_reading_m3"], 3083.0)
        self.assertEqual(nov["last_record_date"], "2026-10-01")
        self.assertEqual(nov["curr_record_date"], "2026-11-01")
        self.assertEqual(nov["status"], "paid")

        # Stub rows with neither amount nor gas_usage_m3 must be dropped
        stub_rows = [{"yrMonth": "202610", "fee_type": "G", "status": "unknown"}]
        reloaded = MODEL.cached_bills_from_store({"bills": stub_rows + bills})
        self.assertEqual([b["yrMonth"] for b in reloaded], ["202611"])
        self.assertEqual(reloaded[0]["amount"], 272.8)
        self.assertEqual(reloaded[0]["gas_usage_m3"], 88.0)
        self.assertEqual(reloaded[0]["source"], "cache")
        self.assertEqual(MODEL.merge_bill_history(bills, stub_rows), bills)

    def test_nb_daily_sensor_uses_total_state_class(self) -> None:
        sensor_src = (COMPONENT_DIR / "sensor.py").read_text(encoding="utf-8")
        marker = "class TownGasNbDailyUsageSensor"
        self.assertIn(marker, sensor_src)
        block = sensor_src.split(marker, 1)[1].split("def __init__", 1)[0]
        self.assertIn("_attr_state_class = SensorStateClass.TOTAL", block)
        self.assertNotIn("SensorStateClass.MEASUREMENT", block)

    def test_normalize_and_merge_bills_dedup_and_limit(self) -> None:
        history = {
            "resultCode": "0",
            "datas": [
                {
                    "yrMonth": "202611",
                    "feetype": "G",
                    "amount": "20",
                    "chrgSum": "68.20",
                    "unpaidFee": "0",
                    "lastReading": "1000",
                    "currReading": "1020",
                    "lastRecordDate": "20261001",
                    "currRecordDate": "20261101",
                    "stepFeeResults": [
                        {"step": 1, "amount": "10", "price": "3.10", "chrgSum": "31.0"},
                        {"step": 2, "amount": "10", "price": "3.72", "chrgSum": "37.2"},
                    ],
                },
                {
                    "yrMonth": "202611",
                    "feetype": "B",
                    "chrgSum": "15.00",
                    "unpaidFee": "0",
                },
            ],
        }
        precheck = {
            "datas": {
                "gasFee": {
                    "gasFeeList": [
                        {
                            "yrMonth": "202611",
                            "feetype": "G",
                            "amount": "20",
                            "chrgSum": "68.20",
                            "unpaidFee": "0",
                        },
                        {
                            "yrMonth": "202612",
                            "feetype": "G",
                            "amount": "10",
                            "chrgSum": "31.00",
                            "unpaidFee": "31.00",
                        },
                    ]
                }
            }
        }
        bills = MODEL.normalize_bills(history_payload=history, pre_check_payload=precheck)
        self.assertEqual(len(bills), 3)
        self.assertEqual(bills[0]["yrMonth"], "202612")
        self.assertEqual(bills[0]["status"], "unpaid")
        # 202611 G deduped; history tier details preserved
        nov_g = next(b for b in bills if b["yrMonth"] == "202611" and b["fee_type"] == "G")
        self.assertEqual(nov_g["unit_price_cny_per_m3"], 3.72)
        self.assertAlmostEqual(nov_g["weighted_average_price_cny_per_m3"], 3.41, places=4)
        self.assertEqual(len(nov_g["tariff_tiers"]), 2)
        self.assertEqual(nov_g["last_record_date"], "2026-10-01")
        self.assertEqual(nov_g["curr_record_date"], "2026-11-01")

        # Limit check (36)
        many_fresh = [{"yrMonth": f"{2024 + i // 12:04d}{(i % 12) + 1:02d}", "fee_type": "G", "amount": 10.0} for i in range(40)]
        merged = MODEL.merge_bill_history(many_fresh, [], limit=36)
        self.assertEqual(len(merged), 36)

        # Store round-trip
        reloaded = MODEL.cached_bills_from_store({"bills": bills})
        self.assertEqual(len(reloaded), 3)
        self.assertEqual(reloaded[0]["amount"], 31.0)
        self.assertEqual(reloaded[0]["gas_usage_m3"], 10.0)

    def test_history_bills_for_chart_and_summary(self) -> None:
        bills = [
            {
                "yrMonth": "202612",
                "fee_type": "G",
                "gas_usage_m3": 15.0,
                "amount": 55.8,
                "current_reading_m3": 3215.0,
                "previous_reading_m3": 3200.0,
                "last_record_date": "2026-11-01",
                "curr_record_date": "2026-12-01",
                "state": "2",
                "state_name": "已缴",
            },
            {
                "yrMonth": "202612",
                "fee_type": "B",
                "amount": 20.0,
            },
        ]
        chart = MODEL.history_bills_for_chart(bills, limit=12)
        self.assertEqual(len(chart), 1)
        self.assertEqual(chart[0]["amount"], 15.0)
        self.assertEqual(chart[0]["chrgSum"], 55.8)
        self.assertEqual(chart[0]["currReading"], 3215.0)

        summary = MODEL.format_gas_usage_summary(bills, limit=6)
        self.assertIn("2026-12", summary)
        self.assertIn("15m³", summary)
        self.assertIn("¥55.80", summary)

    def test_calculate_gas_totals_monthly_vs_bimonthly(self) -> None:
        # Monthly billing (Hangzhou): 13 months from 202512 to 202612
        monthly_bills = [
            {"yrMonth": "202512", "fee_type": "G", "gas_usage_m3": 100.0, "amount": 310.0},
            *[
                {
                    "yrMonth": f"2026{m:02d}",
                    "fee_type": "G",
                    "gas_usage_m3": 10.0,
                    "amount": 31.0,
                }
                for m in range(1, 13)
            ],
            # Non-gas bill must be ignored
            {"yrMonth": "202612", "fee_type": "B", "gas_usage_m3": 999.0, "amount": 999.0},
        ]
        m_totals = MODEL.calculate_gas_totals(monthly_bills, 2026, 12)
        self.assertEqual(m_totals["recent_year_bill_count"], 12)
        self.assertEqual(m_totals["recent_year_usage_m3"], 120.0)
        self.assertEqual(m_totals["recent_year_cost_cny"], 372.0)
        self.assertEqual(m_totals["recent_year_start_month"], "202601")
        self.assertEqual(m_totals["recent_year_end_month"], "202612")
        self.assertEqual(m_totals["current_year_bill_count"], 12)
        self.assertEqual(m_totals["current_year_usage_m3"], 120.0)

        # Bimonthly billing (Suzhou): 7 bills covering 202512..202612 (rolling 12m = 6 bills)
        bimonthly_bills = [
            {"yrMonth": "202510", "fee_type": "G", "gas_usage_m3": 50.0, "amount": 150.0},
            {"yrMonth": "202512", "fee_type": "G", "gas_usage_m3": 40.0, "amount": 120.0},
            {"yrMonth": "202602", "fee_type": "G", "gas_usage_m3": 20.0, "amount": 60.0},
            {"yrMonth": "202604", "fee_type": "G", "gas_usage_m3": 20.0, "amount": 60.0},
            {"yrMonth": "202606", "fee_type": "G", "gas_usage_m3": 20.0, "amount": 60.0},
            {"yrMonth": "202608", "fee_type": "G", "gas_usage_m3": 20.0, "amount": 60.0},
            {"yrMonth": "202610", "fee_type": "G", "gas_usage_m3": 20.0, "amount": 60.0},
            {"yrMonth": "202612", "fee_type": "G", "gas_usage_m3": 20.0, "amount": 60.0},
        ]
        b_totals = MODEL.calculate_gas_totals(bimonthly_bills, 2026, 12)
        self.assertEqual(b_totals["recent_year_bill_count"], 6)
        self.assertEqual(b_totals["recent_year_usage_m3"], 120.0)
        self.assertEqual(b_totals["recent_year_cost_cny"], 360.0)
        self.assertEqual(b_totals["current_year_bill_count"], 6)
        self.assertEqual(b_totals["current_year_usage_m3"], 120.0)


if __name__ == "__main__":
    unittest.main()
