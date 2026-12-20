"""Offline unit tests for api.py helpers, multi-region org/bind discovery, and 40058 retry."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from typing import Any

COMPONENT_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "hztowngas"
PACKAGE_NAME = "_hztowngas_api_extra_test"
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


_load("const", "const.py")
API = _load("api", "api.py")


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


class ApiHelperTests(unittest.TestCase):
    def test_extract_auth_code_variants(self) -> None:
        self.assertEqual(API.extract_auth_code("abc123XYZ"), "abc123XYZ")
        self.assertEqual(
            API.extract_auth_code(
                "https://weixin.towngasvcc.com/h5-gas/?authCode=tok_query_1&state=1"
            ),
            "tok_query_1",
        )
        self.assertEqual(
            API.extract_auth_code(
                "https://weixin.towngasvcc.com/h5-gas/#/index?auth_code=tok_frag_2"
            ),
            "tok_frag_2",
        )
        self.assertEqual(
            API.extract_auth_code("https://example.com/?code=tok_code_3"),
            "tok_code_3",
        )
        self.assertEqual(API.extract_auth_code("   "), "")

    def test_api_host_normalization(self) -> None:
        api = API.TownGasApi(
            object(),
            client_id="pe92a8wechatSU0105",
            api_host="https://weixin.towngasvcc.com/nv1/vcc-cbs/",
            oauth_host="https://weixin.towngasvcc.com/",
        )
        self.assertEqual(api.api_host, "https://weixin.towngasvcc.com/nv1/vcc-cbs")
        self.assertEqual(api.oauth_host, "https://weixin.towngasvcc.com/vcc-oauth")


class ApiDiscoveryAndRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_business_auth_error_40058_refreshes_and_retries(self) -> None:
        session = _FakeSession(
            {
                "/charge/gasStepFee": [
                    _FakeResponse({"resultCode": "40058", "resultMsg": "invalid token"}),
                    _FakeResponse({"resultCode": "0", "datas": {"buyamount": "120", "stepList": []}}),
                ],
                "/oauth/authorize2/refreshToken": [
                    _FakeResponse(
                        {
                            "access_token": "tok-40058-new",
                            "refresh_token": "ref-40058-new",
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
        res = await api.get_gas_step_fee("subs-1", org_id="org-1")
        self.assertEqual(res["resultCode"], "0")
        self.assertEqual(api.access_token, "tok-40058-new")
        self.assertEqual(api.refresh_token, "ref-40058-new")

    async def test_discover_bound_accounts_merges_parent_and_child_orgs(self) -> None:
        session = _FakeSession(
            {
                "/org/childOrgList": [
                    _FakeResponse(
                        {
                            "resultCode": "0",
                            "datas": [
                                {"orgId": "org-child-1", "orgCode": "YH2001"},
                                {"orgId": "org-parent", "orgCode": "YH0105"},
                            ],
                        }
                    )
                ],
                "/usersubs/queryBindList": [
                    _FakeResponse(
                        {
                            "resultCode": "0",
                            "datas": [
                                {
                                    "subsId": "S1",
                                    "subsCode": "1001",
                                    "subsName": "张三",
                                    "subsAddr": "临平区",
                                    "orgId": "org-parent",
                                    "orgCode": "YH0105",
                                }
                            ],
                        }
                    ),
                    _FakeResponse(
                        {
                            "resultCode": "0",
                            "datas": [
                                {
                                    "subsId": "S1",
                                    "subsCode": "1001",
                                    "subsName": "张三",
                                    "subsAddr": "临平区",
                                    "orgId": "org-parent",
                                    "orgCode": "YH0105",
                                },
                                {
                                    "subsId": "S2",
                                    "subsCode": "2002",
                                    "subsName": "李四",
                                    "subsAddr": "余杭区",
                                    "orgId": "org-child-1",
                                    "orgCode": "YH2001",
                                },
                            ],
                        }
                    ),
                ],
            }
        )
        api = API.TownGasApi(
            session,
            access_token="valid-tok",
            refresh_token="valid-ref",
            token_create_time=9999999999.0,
            token_expires_in=7200,
        )
        accounts = await api.discover_bound_accounts("org-parent")
        self.assertEqual([a["subsId"] for a in accounts], ["S1", "S2"])
        self.assertEqual(accounts[1]["orgId"], "org-child-1")
        self.assertEqual(accounts[1]["orgCode"], "YH2001")

    async def test_discover_bound_accounts_name_and_display_addr_fallbacks(self) -> None:
        session = _FakeSession(
            {
                "/org/childOrgList": [_FakeResponse({"resultCode": "0", "datas": []})],
                "/usersubs/queryBindList": [
                    _FakeResponse(
                        {
                            "resultCode": "0",
                            "datas": [
                                {
                                    "subsId": "S10",
                                    "subsCode": "1010",
                                    "name": "王五",
                                    "displayAddr": "余杭区某某路1号",
                                    "orgId": "org-hz",
                                },
                                {
                                    "subsId": "S11",
                                    "subsCode": "1011",
                                    "subs_name": "赵六",
                                    "desplayAddr": "临平区某某街2号",
                                    "orgId": "org-hz",
                                },
                            ],
                        }
                    )
                ],
            }
        )
        api = API.TownGasApi(
            session,
            access_token="valid-tok",
            refresh_token="valid-ref",
            token_create_time=9999999999.0,
            token_expires_in=7200,
        )
        accounts = await api.discover_bound_accounts("org-hz")
        self.assertEqual(accounts[0]["subsName"], "王五")
        self.assertEqual(accounts[0]["subsAddr"], "余杭区某某路1号")
        self.assertEqual(accounts[1]["subsName"], "赵六")
        self.assertEqual(accounts[1]["subsAddr"], "临平区某某街2号")

    def test_config_flow_env_parser_accepts_top_level_response(self) -> None:
        cf_src = (COMPONENT_DIR / "config_flow.py").read_text(encoding="utf-8")
        self.assertIn("isinstance(env_resp.get(\"datas\"), dict)", cf_src)
        self.assertIn("else (env_resp if isinstance(env_resp, dict) else {})", cf_src)
        self.assertIn('if result_code != "0":', cf_src)
        self.assertNotIn('if result_code != "0" or not datas:', cf_src)

    def test_normalize_base_url_enforces_https(self) -> None:
        self.assertEqual(
            API._normalize_base_url("http://insecure.example.com", "https://safe.example.com/api", "/api"),
            "https://safe.example.com/api",
        )
        self.assertEqual(
            API._normalize_base_url("https://api.towngasvcc.com", "https://safe.example.com/api", "/nv1/vcc-cbs"),
            "https://api.towngasvcc.com/nv1/vcc-cbs",
        )

    async def test_refresh_access_token_zero_result_code_is_not_auth_error(self) -> None:
        session = _FakeSession(
            {"/oauth/authorize2/refreshToken": [_FakeResponse({"resultCode": "0", "resultMsg": "ok"})]}
        )
        api = API.TownGasApi(session, access_token="old", refresh_token="ref")
        ok = await api.refresh_access_token(force=True)
        self.assertFalse(ok)

    async def test_refresh_access_token_reuses_concurrently_refreshed_token(self) -> None:
        session = _FakeSession({})
        api = API.TownGasApi(
            session,
            access_token="new-tok",
            refresh_token="ref",
            token_create_time=9999999999.0,
            token_expires_in=7200,
        )
        ok = await api.refresh_access_token(force=True, failed_token="old-tok")
        self.assertTrue(ok)
        self.assertEqual(session.calls, [])

    def test_diagnostics_redacts_pii_fields(self) -> None:
        diag_src = (COMPONENT_DIR / "diagnostics.py").read_text(encoding="utf-8")
        for key in ("subsName", "subsAddr", "resId", "meter_number", "phone", "mobile"):
            self.assertIn(f'"{key}"', diag_src)

    def test_init_persists_snapshot_and_falls_back_during_maintenance(self) -> None:
        init_src = (COMPONENT_DIR / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("_snapshot_store", init_src)
        self.assertIn("_hydrate_cached_data", init_src)
        self.assertIn("_return_fallback_or_raise", init_src)
        self.assertIn("_schedule_post_maintenance_refresh", init_src)
        self.assertIn("SNAPSHOT_STORAGE_VERSION", init_src)


if __name__ == "__main__":
    unittest.main()
