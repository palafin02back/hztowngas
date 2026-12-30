"""TownGas VCC API client — async, no external deps beyond aiohttp."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import secrets
import time
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlparse

import aiohttp
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import (
    API_PATH,
    AUTH_ERROR_CODES,
    DEFAULT_API_BASE,
    DEFAULT_CLIENT_ID,
    DEFAULT_OAUTH_BASE,
    HISTORY_PAGE_SIZE,
    OAUTH_PATH,
    SIGN_SALT,
    USER_AGENT,
)

_LOGGER = logging.getLogger(__name__)

_TOKEN_EXPIRY_BUFFER_SECS = 60  # refresh proactively this many seconds before expiry


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def _sign(params: dict[str, Any]) -> str:
    """Sort keys → concat key+value → append salt → MD5 upper."""
    keys = sorted(
        k for k, v in params.items()
        if k != "sign" and v is not None and v != ""
    )
    raw = "".join(f"{k}{params[k]}" for k in keys)
    return _md5(raw + SIGN_SALT).upper()


# Fixed H5 wire format, independent of the user's OAuth credentials.
_H5_V2_KEY = _md5("1234567890123456").upper()


def _cbs_query(params: dict[str, Any] | None, *, v2: bool) -> str:
    """Sign each GET attempt separately, including retries after token rotation."""
    timestamp = int(time.time() * 1000)
    query = dict(params or {}, timestamp=timestamp)
    if v2:
        nonce = secrets.token_hex(8)
        query["nonce"] = nonce
        query["sign"] = _md5(f"{timestamp}{nonce}{_H5_V2_KEY}").upper()
    else:
        query["sign"] = _sign(query)
    return urlencode(query)


def _cbs_response(body: str) -> dict[str, Any]:
    """Read plain JSON or a portal v2 envelope without logging account data."""
    try:
        payload = json.loads(body)
        if isinstance(payload, dict) and "encryptData" in payload:
            encoded = payload["encryptData"]
            if not isinstance(encoded, str) or not encoded:
                raise ValueError
            # The portal uses the ASCII hex digest as the AES key.
            aes = algorithms.AES(_H5_V2_KEY.encode("ascii"))
            decoder = Cipher(aes, modes.ECB()).decryptor()
            blocks = decoder.update(base64.b64decode(encoded, validate=True))
            blocks += decoder.finalize()
            unpad = padding.PKCS7(aes.block_size).unpadder()
            payload = json.loads(unpad.update(blocks) + unpad.finalize())
        if isinstance(payload, dict):
            return payload
    except ValueError:
        pass
    raise ValueError("Invalid TownGas CBS response")


def _safe_expires_in(value: Any, default: int = 7200) -> int:
    """Parse token expires_in into a positive integer safely."""
    try:
        parsed = int(float(value))
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default


def _normalize_base_url(value: str | None, default_base: str, default_path: str) -> str:
    """Normalize API/OAuth base URLs, enforcing HTTPS and adding path if omitted."""
    raw = str(value or "").strip().rstrip("/")
    if not raw:
        return default_base.rstrip("/")
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        _LOGGER.warning("忽略非 HTTPS 或无效的服务地址，回退默认地址: %s", parsed.scheme or "unknown")
        return default_base.rstrip("/")
    if not parsed.path:
        return f"{raw}{default_path}"
    return raw


def _origin_from_url(url: str) -> str:
    """Return scheme://netloc from a URL string."""
    parsed = urlparse(url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return url.rstrip("/")


def extract_auth_code(value: str) -> str:
    """Extract authCode from a pasted redirect URL, query/fragment, or raw code."""
    raw = str(value or "").strip()
    if not raw:
        return ""

    # Raw code (no URL separators)
    if "=" not in raw and "?" not in raw and "#" not in raw and "/" not in raw:
        return raw

    def _from_qs(qs: str) -> str:
        params = parse_qs(qs)
        for key in ("authCode", "auth_code", "code"):
            vals = params.get(key)
            if vals and str(vals[0]).strip():
                return str(vals[0]).strip()
        for key, vals in params.items():
            if key.lower() in ("authcode", "auth_code", "code") and vals:
                val = str(vals[0]).strip()
                if val:
                    return val
        return ""

    parsed = urlparse(raw)
    if parsed.query:
        found = _from_qs(parsed.query)
        if found:
            return found
    if parsed.fragment:
        frag_qs = parsed.fragment.split("?", 1)[1] if "?" in parsed.fragment else parsed.fragment
        found = _from_qs(frag_qs)
        if found:
            return found

    # Handle bare query-like string without '?'
    found = _from_qs(raw)
    if found:
        return found

    return raw


class TownGasApi:
    """Lightweight async API wrapper for TownGas VCC."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        access_token: str | None = None,
        refresh_token: str | None = None,
        token_create_time: float = 0,
        token_expires_in: int = 7200,
        *,
        client_id: str = DEFAULT_CLIENT_ID,
        api_host: str = DEFAULT_API_BASE,
        oauth_host: str = DEFAULT_OAUTH_BASE,
    ) -> None:
        self._session = session
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.token_create_time = token_create_time
        self.token_expires_in = token_expires_in
        self.client_id = str(client_id or DEFAULT_CLIENT_ID).strip()
        self.api_host = _normalize_base_url(api_host, DEFAULT_API_BASE, API_PATH)
        self.oauth_host = _normalize_base_url(oauth_host, DEFAULT_OAUTH_BASE, OAUTH_PATH)
        self._refresh_lock = asyncio.Lock()

    @property
    def bearer_valid(self) -> bool:
        if not self.access_token or not self.token_create_time:
            return False
        return (
            self.token_create_time + self.token_expires_in - _TOKEN_EXPIRY_BUFFER_SECS
            > time.time()
        )

    @property
    def bearer_remain(self) -> int:
        if not self.bearer_valid:
            return 0
        return int(self.token_create_time + self.token_expires_in - time.time())

    # ------------------------------------------------------------------
    #  OAuth helpers
    # ------------------------------------------------------------------

    async def get_oauth_url(self) -> str:
        """Return the WeChat OAuth redirect URL for scanning."""
        redirect_uri = f"{_origin_from_url(self.oauth_host)}/h5-gas/"
        url = (
            f"{self.oauth_host}/oauth/authorize2/union"
            f"?clientid={quote(self.client_id, safe='')}"
            f"&redirectUri={quote(redirect_uri, safe='')}"
        )
        async with self._session.get(
            url,
            headers={"User-Agent": USER_AGENT},
            allow_redirects=False,
        ) as resp:
            return resp.headers.get("Location", "")

    async def exchange_token(self, auth_code: str) -> dict[str, Any]:
        """Exchange authCode for access_token + refresh_token."""
        url = (
            f"{self.oauth_host}/oauth/authorize2/accessToekn"
            f"?authCode={quote(auth_code, safe='')}"
        )
        async with self._session.post(
            url,
            headers={"User-Agent": USER_AGENT},
        ) as resp:
            data = await resp.json(content_type=None)

        _LOGGER.debug(
            "exchange_token response keys=%s has_access_token=%s",
            list(data.keys()) if isinstance(data, dict) else "non-dict",
            bool(isinstance(data, dict) and data.get("access_token")),
        )
        if isinstance(data, dict) and data.get("access_token"):
            self.access_token = data["access_token"]
            self.refresh_token = data.get("refresh_token", self.refresh_token)
            self.token_expires_in = _safe_expires_in(data.get("expires_in", 7200))
            self.token_create_time = time.time()
        return data

    async def refresh_access_token(
        self,
        *,
        force: bool = True,
        failed_token: str | None = None,
    ) -> bool:
        """Use refresh_token to obtain a new access_token."""
        if not self.refresh_token:
            return False

        async with self._refresh_lock:
            if not force and self.bearer_valid:
                return True
            if (
                failed_token is not None
                and self.access_token != failed_token
                and self.bearer_valid
            ):
                _LOGGER.debug("Token already refreshed by concurrent caller, reusing")
                return True

            ts = int(time.time() * 1000)
            sign = _sign({"timestamp": ts, "refreshToken": self.refresh_token})
            url = (
                f"{self.oauth_host}/oauth/authorize2/refreshToken"
                f"?timestamp={ts}"
                f"&refreshToken={quote(self.refresh_token, safe='')}"
                f"&sign={sign}"
            )
            try:
                async with self._session.post(
                    url,
                    headers={"User-Agent": USER_AGENT},
                ) as resp:
                    data = await resp.json(content_type=None)

                _LOGGER.debug(
                    "refresh_access_token response keys=%s has_access_token=%s resultCode=%s",
                    list(data.keys()) if isinstance(data, dict) else "non-dict",
                    bool(isinstance(data, dict) and data.get("access_token")),
                    data.get("resultCode") if isinstance(data, dict) else None,
                )
                if isinstance(data, dict) and data.get("access_token"):
                    self.access_token = data["access_token"]
                    self.refresh_token = data.get("refresh_token", self.refresh_token)
                    self.token_expires_in = _safe_expires_in(data.get("expires_in", 7200))
                    self.token_create_time = time.time()
                    _LOGGER.debug("Token refreshed, expires_in=%s", self.token_expires_in)
                    return True

                # API returned a non-zero error code → definitive auth failure (not transient)
                if isinstance(data, dict):
                    err_code = str(
                        data.get("resultCode") or data.get("result_code") or ""
                    ).strip()
                    if err_code and err_code != "0":
                        err_msg = data.get("resultMsg") or data.get("result_msg") or ""
                        raise AuthError(f"refresh_token 已失效 ({err_code}): {err_msg}")

                _LOGGER.warning(
                    "Token refresh unexpected response keys=%s",
                    list(data.keys()) if isinstance(data, dict) else type(data).__name__,
                )
                return False
            except AuthError:
                raise
            except Exception:
                _LOGGER.exception("Token refresh error")
                return False

    async def ensure_token(self) -> bool:
        """Make sure we have a valid bearer token, refreshing if needed."""
        if self.bearer_valid:
            return True
        return await self.refresh_access_token(force=False)

    # ------------------------------------------------------------------
    #  Business API
    # ------------------------------------------------------------------

    async def _cbs_get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        with_token: bool = True,
    ) -> dict[str, Any]:
        """Signed GET on /nv1/vcc-cbs/*."""
        if with_token and not await self.ensure_token():
            raise AuthError("无可用 access_token，且 refresh 失败")

        # Public organization discovery still uses the legacy query format.
        v2 = with_token
        refreshed = False
        while True:
            headers = {"User-Agent": USER_AGENT}
            sent_token = self.access_token
            if with_token:
                headers["Authorization"] = f"Bearer {sent_token}"
            url = f"{self.api_host}{path}?{_cbs_query(params, v2=v2)}"
            async with self._session.get(url, headers=headers) as resp:
                status = resp.status
                # A gateway 401 need not have a JSON body.
                data = {} if status == 401 else _cbs_response(await resp.text())

            code = str(data.get("resultCode", "")).strip()
            _LOGGER.debug("CBS GET %s status=%s resultCode=%s", path, status, code)
            if with_token and (status == 401 or code in AUTH_ERROR_CODES):
                if refreshed or not await self.refresh_access_token(
                    force=True, failed_token=sent_token
                ):
                    raise AuthError("access_token 过期且 refresh 失败")
                refreshed = True
                continue
            if v2 and code == "1" and "验签失败" in str(data.get("resultMsg", "")):
                # Older regions can explicitly reject the new request format.
                v2 = False
                continue
            if status != 200:
                _LOGGER.warning(
                    "CBS GET %s 非 200: status=%s resultCode=%s", path, status, code
                )
            return data

    async def get_env(self, client_id: str | None = None) -> dict[str, Any]:
        """GET /conf/env — validate clientid and read environment config (no token required)."""
        cid = str(client_id or self.client_id).strip()
        return await self._cbs_get(
            "/conf/env",
            {"clientid": cid},
            with_token=False,
        )

    async def get_org_list(self, client_id: str | None = None) -> list[dict[str, Any]]:
        """GET /org/orgList — resolve organization list for a clientid (no token required)."""
        cid = str(client_id or self.client_id).strip()
        result = await self._cbs_get(
            "/org/orgList",
            {"clientid": cid, "funCode": "", "lat": "", "lont": ""},
            with_token=False,
        )
        datas = result.get("datas") if isinstance(result, dict) else None
        return [item for item in datas if isinstance(item, dict)] if isinstance(datas, list) else []

    async def get_child_org_list(self, org_id: str) -> list[dict[str, Any]]:
        """GET /org/childOrgList — list child organizations under a parent orgId."""
        if not org_id:
            return []
        result = await self._cbs_get(
            "/org/childOrgList",
            {"orgId": org_id},
            with_token=False,
        )
        datas = result.get("datas") if isinstance(result, dict) else None
        return [item for item in datas if isinstance(item, dict)] if isinstance(datas, list) else []

    async def resolve_org_info(self, client_id: str | None = None) -> dict[str, str] | None:
        """Return primary org info dict ``{orgId, orgCode, orgName}`` for a clientid."""
        orgs = await self.get_org_list(client_id)
        for org in orgs:
            org_id = org.get("orgId")
            if org_id:
                return {
                    "orgId": str(org_id).strip(),
                    "orgCode": str(org.get("orgCode") or "").strip(),
                    "orgName": str(org.get("orgName") or org.get("shortName") or "").strip(),
                }
        return None

    async def resolve_org_id(self, client_id: str | None = None) -> str | None:
        """Return the primary orgId for a clientid."""
        info = await self.resolve_org_info(client_id)
        return info["orgId"] if info else None

    async def query_bind_list(self, org_id: str) -> list[dict[str, Any]]:
        """GET /usersubs/queryBindList — return bound gas accounts for an orgId."""
        if not org_id:
            return []
        result = await self._cbs_get(
            "/usersubs/queryBindList",
            {"isPay": "N", "orgId": org_id},
        )
        datas = result.get("datas") if isinstance(result, dict) else None
        return [item for item in datas if isinstance(item, dict)] if isinstance(datas, list) else []

    async def discover_bound_accounts(self, org_id: str) -> list[dict[str, str]]:
        """Discover bound accounts across parent orgId and all child orgs, deduplicated by subsId."""
        root_org_id = str(org_id or "").strip()
        if not root_org_id:
            return []

        org_ids: list[str] = [root_org_id]
        try:
            children = await self.get_child_org_list(root_org_id)
            for child in children:
                child_id = str(child.get("orgId") or "").strip()
                if child_id and child_id not in org_ids:
                    org_ids.append(child_id)
        except Exception as err:
            _LOGGER.debug("Failed to fetch child orgs for discovery: %s", err)

        seen_subs: set[str] = set()
        accounts: list[dict[str, str]] = []
        for oid in org_ids:
            try:
                rows = await self.query_bind_list(oid)
            except AuthError:
                raise
            except Exception as err:
                _LOGGER.debug("Failed to query bound accounts for orgId=%s: %s", oid, err)
                continue
            for row in rows:
                subs_id = str(row.get("subsId") or "").strip()
                if not subs_id or subs_id in seen_subs:
                    continue
                seen_subs.add(subs_id)
                subs_name = next(
                    (str(row.get(k) or "").strip() for k in ("subsName", "name", "subs_name") if str(row.get(k) or "").strip()),
                    "",
                )
                subs_addr = next(
                    (
                        str(row.get(k) or "").strip()
                        for k in (
                            "subsAddr",
                            "displayAddr",
                            "desplayAddr",
                            "subsAddress",
                            "displayAddress",
                            "address",
                        )
                        if str(row.get(k) or "").strip()
                    ),
                    "",
                )
                accounts.append(
                    {
                        "subsId": subs_id,
                        "subsCode": str(row.get("subsCode") or "").strip(),
                        "subsName": subs_name,
                        "subsAddr": subs_addr,
                        "orgId": str(row.get("orgId") or oid).strip(),
                        "orgCode": str(row.get("orgCode") or "").strip(),
                    }
                )
        return accounts

    async def get_gas_step_fee(self, subs_id: str, org_id: str | None = None) -> dict[str, Any]:
        """GET /charge/gasStepFee — current tiered gas pricing."""
        params: dict[str, Any] = {"subsId": subs_id}
        if org_id:
            params["orgId"] = org_id
        return await self._cbs_get("/charge/gasStepFee", params)

    async def query_history_fee(
        self,
        subs_id: str,
        org_id: str | None = None,
        page_size: int = HISTORY_PAGE_SIZE,
        page_index: int = 1,
    ) -> dict[str, Any]:
        """GET /charge/queryHistoryFee — historical gas bills."""
        params: dict[str, Any] = {
            "subsId": subs_id,
            "pageSize": page_size,
            "pageIndex": page_index,
        }
        if org_id:
            params["orgId"] = org_id
        return await self._cbs_get("/charge/queryHistoryFee", params)

    async def query_nb_daily_usage(
        self,
        subs_code: str,
        org_id: str,
        begin_date: str,
        end_date: str,
    ) -> dict[str, Any]:
        """GET /gasConsumption/queryNbuserRecordreport — NB meter daily usage (up to 90 days)."""
        return await self._cbs_get(
            "/gasConsumption/queryNbuserRecordreport",
            {
                "subsCode": subs_code,
                "orgId": org_id,
                "beginTime": begin_date,
                "endTime": end_date,
            },
        )

    async def query_nb_summary(self, subs_code: str, org_id: str) -> dict[str, Any]:
        """GET /gasConsumption/queryNbuserRecordYrmonth — NB meter cumulative summary."""
        return await self._cbs_get(
            "/gasConsumption/queryNbuserRecordYrmonth",
            {"subsCode": subs_code, "orgId": org_id},
        )

    async def query_nb_used_gas(
        self,
        subs_code: str,
        org_id: str,
        query_type: int = 1,
        month: str = "",
    ) -> dict[str, Any]:
        """GET /gasConsumption/queryNbuserUsedGas — NB meter monthly usage & tier breakdown."""
        return await self._cbs_get(
            "/gasConsumption/queryNbuserUsedGas",
            {
                "subsCode": subs_code,
                "orgId": org_id,
                "queryType": query_type,
                "month": month,
            },
        )

    async def pre_check(self, subs_id: str) -> dict[str, Any]:
        """GET /charge/preCheck — returns currReading etc."""
        result = await self._cbs_get("/charge/preCheck", {"subsId": subs_id})
        datas = result.get("datas") if isinstance(result, dict) else {}
        lst = datas.get("readingRptList") if isinstance(datas, dict) else None
        curr = None
        if lst and isinstance(lst, list) and lst:
            first = lst[0]
            if isinstance(first, dict):
                curr = first.get("currReading")
        err_code = datas.get("errorCode") if isinstance(datas, dict) else None
        err_msg = datas.get("errorMsg") if isinstance(datas, dict) else None
        _LOGGER.debug(
            "preCheck currReading=%s errorCode=%s errorMsg=%s",
            curr, err_code, err_msg,
        )
        return result

    async def get_login_user_info(self) -> dict[str, Any]:
        """GET /usersubs/getLoginUserInfo."""
        return await self._cbs_get("/usersubs/getLoginUserInfo")


class AuthError(Exception):
    """Raised when authentication is not possible."""
