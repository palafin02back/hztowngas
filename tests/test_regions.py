"""Offline unit tests for regions.py (multi-region discovery & clientid rules)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types
import unittest
from typing import Any

COMPONENT_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "hztowngas"
PACKAGE_NAME = "_hztowngas_regions_test"
PACKAGE = types.ModuleType(PACKAGE_NAME)
PACKAGE.__path__ = [str(COMPONENT_DIR)]
sys.modules[PACKAGE_NAME] = PACKAGE

if "aiohttp" not in sys.modules:
    try:
        import aiohttp  # noqa: F401
    except ModuleNotFoundError:
        aiohttp_stub = types.ModuleType("aiohttp")
        aiohttp_stub.ClientSession = object  # type: ignore[attr-defined]
        aiohttp_stub.ClientTimeout = lambda **kwargs: kwargs  # type: ignore[attr-defined]
        aiohttp_stub.helpers = types.SimpleNamespace(quote=lambda s, safe="": s)  # type: ignore[attr-defined]
        sys.modules["aiohttp"] = aiohttp_stub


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


CONST = _load("const", "const.py")
REGIONS = _load("regions", "regions.py")


class RegionHelperTests(unittest.TestCase):
    def test_preset_regions_contains_29_direct_plus_jm0105_and_hangzhou_first(self) -> None:
        presets = REGIONS.PRESET_REGIONS
        self.assertEqual(len(presets), 30)
        self.assertEqual(presets[0]["client_id"], CONST.DEFAULT_CLIENT_ID)
        self.assertEqual(presets[0]["org_code"], "YH0105")
        cids = {p["client_id"] for p in presets}
        self.assertIn("pe92a8wechatSU0105", cids)
        self.assertIn("pc22ec4wechatJM0105", cids)

    def test_build_client_id_preserves_numeric_prefix_and_strips_underscore(self) -> None:
        self.assertEqual(
            REGIONS.build_client_id_from_org_code("11301_DY0105"),
            "pe92a8wechat11301DY0105",
        )
        self.assertEqual(
            REGIONS.build_client_id_from_org_code("8_PX0105"),
            "pe92a8wechat8PX0105",
        )
        self.assertEqual(
            REGIONS.build_client_id_from_org_code("10424_YX0105"),
            "pe92a8wechat10424YX0105",
        )
        self.assertEqual(
            REGIONS.build_client_id_from_org_code("YH0105"),
            "pe92a8wechatYH0105",
        )
        self.assertEqual(REGIONS.build_client_id_from_org_code(""), "")

    def test_merge_filters_comh5ghmqj_and_prefers_special_client_id(self) -> None:
        org_list = [
            {"orgId": "org-dy-gz", "orgCode": "11301_DY0105", "orgName": "广州东永港华"},
            {"orgId": "org-jm", "orgCode": "JM0105", "orgName": "青岛中即港华燃气有限公司"},
            {"orgId": "org-hz", "orgCode": "YH0105", "orgName": "杭州港华燃气有限公司"},
        ]
        official_rows = [
            {
                "siteName": "某公司",
                "orgCode": "XX0105",
                "siteBusinessListMobile": [
                    {
                        "businessPath": "https://weixin.towngasvcc.com/h5-gas/?clientid=comh5ghmqj"
                    }
                ],
            },
            {
                "siteName": "青岛中即港华燃气有限公司",
                "orgCode": "JM0105",
                "siteBusinessListMobile": [
                    {
                        "businessPath": (
                            "https://weixin.towngasvcc.com/h5-gas/"
                            "?clientid=pc22ec4wechatJM0105"
                        )
                    }
                ],
            },
            {
                "siteName": "特殊前缀公司",
                "orgCode": "SP0105",
                "siteBusinessListMobile": [
                    {
                        "businessPath": (
                            "https://weixin.towngasvcc.com/h5-gas/"
                            "#/home?clientid=px999wechatSP0105"
                        )
                    }
                ],
            },
        ]
        merged = REGIONS.merge_region_candidates(org_list, official_rows, fallback=())
        by_cid = {item["client_id"]: item for item in merged}

        # comh5ghmqj must be filtered out
        self.assertNotIn("comh5ghmqj", by_cid)
        # Hangzhou stays first
        self.assertEqual(merged[0]["client_id"], "pe92a8wechatYH0105")
        self.assertEqual(merged[0]["org_id"], "org-hz")
        # Numeric prefix preserved
        self.assertIn("pe92a8wechat11301DY0105", by_cid)
        # Special prefix preserved and NOT duplicated with pe92a8wechatJM0105
        self.assertIn("pc22ec4wechatJM0105", by_cid)
        self.assertNotIn("pe92a8wechatJM0105", by_cid)
        self.assertEqual(by_cid["pc22ec4wechatJM0105"]["org_id"], "org-jm")
        # Fragment clientid extracted
        self.assertIn("px999wechatSP0105", by_cid)

    def test_merge_deduplicates_by_client_id(self) -> None:
        org_list = [
            {"orgId": "org-su", "orgCode": "SU0105", "orgName": "苏州港华燃气有限公司"},
        ]
        fallback = [
            {
                "client_id": "pe92a8wechatSU0105",
                "org_code": "SU0105",
                "org_name": "苏州港华燃气有限公司",
                "org_id": "",
            }
        ]
        merged = REGIONS.merge_region_candidates(org_list, [], fallback=fallback)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["org_id"], "org-su")


class _FailingSession:
    def get(self, url: str, **kwargs: Any):
        raise RuntimeError("network down")


class _FailingApi:
    async def get_org_list(self, client_id: str | None = None):
        raise RuntimeError("api down")


class RegionAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_fetch_region_candidates_falls_back_on_error(self) -> None:
        result = await REGIONS.async_fetch_region_candidates(
            _FailingSession(),
            _FailingApi(),
        )
        self.assertEqual(len(result), len(REGIONS.PRESET_REGIONS))
        self.assertEqual(result[0]["client_id"], CONST.DEFAULT_CLIENT_ID)


if __name__ == "__main__":
    unittest.main()
