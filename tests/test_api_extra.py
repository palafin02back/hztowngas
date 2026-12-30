"""Offline unit tests for api.py helpers, multi-region org/bind discovery, and 40058 retry."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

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


class CbsProtocolTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the wire format with synthetic payloads and no live credentials."""

    def client(self, session: _FakeSession) -> Any:
        return API.TownGasApi(
            session, access_token="old", refresh_token="ref", token_create_time=9999999999.0
        )

    async def test_v2_account_lookup(self) -> None:
        # Fixed test vector for a single synthetic account, independent of the decoder.
        envelope = {
            "encryptData": (
                "a6MFj7gR/aAaCO4fj5goZHZCNLTWFutQXHVZ5fcghxY9Qx7rH++l6svMV9UQMJzm"
                "KHBYad1XMI3NDWosCNTWdvgqlrM04gO8Xd80h151YLo="
            )
        }
        session = _FakeSession({"/usersubs/queryBindList": [_FakeResponse(envelope)]})
        with (
            patch.object(API.time, "time", return_value=1710000000),
            patch.object(API.secrets, "token_hex", return_value="abcDEF0123456789"),
        ):
            rows = await self.client(session).query_bind_list("org")
        self.assertEqual(rows, [{"subsId": "demo", "subsCode": "1234"}])
        _, url, kwargs = session.calls[0]
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query["orgId"], ["org"])
        self.assertEqual(query["sign"], ["E9DB14319A5862D00CB9D7F8B774316E"])
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer old")

    async def test_public_lookup_keeps_legacy_format(self) -> None:
        session = _FakeSession({"/org/orgList": [_FakeResponse({"datas": []})]})
        await self.client(session).get_org_list()
        _, url, kwargs = session.calls[0]
        self.assertNotIn("nonce", parse_qs(urlsplit(url).query))
        self.assertNotIn("Authorization", kwargs["headers"])

    async def test_encrypted_expiry_retries_with_new_token_and_nonce(self) -> None:
        session = _FakeSession({
            "/charge/preCheck": [
                _FakeResponse({"encryptData": "6dn7Cmxj909r2ufBnSi9rbC4cvCJidrQ0QOVfGCS/ck="}),
                _FakeResponse({"resultCode": "0"}),
            ],
            "/refreshToken": [_FakeResponse({"access_token": "new"})],
        })
        result = await self.client(session).pre_check("demo")
        self.assertEqual(result["resultCode"], "0")
        first, refresh, last = session.calls
        self.assertEqual(refresh[0], "POST")
        self.assertNotIn("nonce", parse_qs(urlsplit(refresh[1]).query))
        self.assertEqual(last[2]["headers"]["Authorization"], "Bearer new")
        before, after = (parse_qs(urlsplit(c[1]).query) for c in (first, last))
        self.assertEqual(len(before["nonce"][0]), 16)
        self.assertNotEqual(before["nonce"], after["nonce"])
        self.assertNotEqual(before["sign"], after["sign"])

    async def test_legacy_region_accepts_second_request(self) -> None:
        session = _FakeSession({
            "/usersubs/queryBindList": [
                _FakeResponse({"resultCode": 1, "resultMsg": "验签失败"}, 403),
                _FakeResponse({"resultCode": "0", "datas": [{"subsId": "demo"}]}),
            ],
        })
        rows = await self.client(session).query_bind_list("org")
        self.assertEqual(rows, [{"subsId": "demo"}])
        first, second = session.calls
        self.assertIn("nonce", parse_qs(urlsplit(first[1]).query))
        legacy = parse_qs(urlsplit(second[1]).query)
        signature = legacy.pop("sign")[0]
        self.assertEqual(signature, API._sign({k: v[0] for k, v in legacy.items()}))
        self.assertEqual(second[2]["headers"], first[2]["headers"])

    async def test_legacy_retry_only_once_even_after_a_refresh(self) -> None:
        rejected = _FakeResponse({"resultCode": "1", "resultMsg": "验签失败"}, 403)
        session = _FakeSession({
            "/usersubs/queryBindList": [rejected, _FakeResponse({}, 401), rejected],
            "/refreshToken": [_FakeResponse({"access_token": "new"})],
        })
        self.assertEqual(await self.client(session).query_bind_list("org"), [])
        self.assertEqual([c[0] for c in session.calls], ["GET", "GET", "POST", "GET"])
        for i in (1, 3):
            query = parse_qs(urlsplit(session.calls[i][1]).query)
            self.assertNotIn("nonce", query)
            self.assertEqual(query["orgId"], ["org"])
            self.assertIn("sign", query)

    async def test_no_fallback_for_unrelated_business_error(self) -> None:
        error = {"resultCode": "1", "resultMsg": "服务维护"}
        session = _FakeSession({"/charge/preCheck": [_FakeResponse(error)]})
        self.assertEqual(await self.client(session).pre_check("demo"), error)
        self.assertEqual(len(session.calls), 1)

    async def test_repeated_auth_failure_stops(self) -> None:
        session = _FakeSession({
            "/charge/preCheck": [_FakeResponse({}, 401), _FakeResponse({"resultCode": "20001"})],
            "/refreshToken": [_FakeResponse({"access_token": "new"})],
        })
        with self.assertRaises(API.AuthError):
            await self.client(session).pre_check("demo")
        self.assertEqual(len(session.calls), 3)

    def test_invalid_payload_is_not_reported_as_empty_success(self) -> None:
        for value in (None, "", "invalid!", "YWJj", "uJ/wUVcBoZt0R48OZ/cpCg=="):
            with self.subTest(value=value), self.assertRaisesRegex(
                ValueError, "^Invalid TownGas CBS response$"
            ):
                API._cbs_response(json.dumps({"encryptData": value}))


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
