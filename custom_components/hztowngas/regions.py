"""Region discovery and clientid resolution helpers for TownGas VCC."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import parse_qs, urlparse

import aiohttp

from .const import (
    DEFAULT_CLIENT_ID,
    DEFAULT_ORG_CODE,
    DEFAULT_ORG_NAME,
    DISCOVERY_CLIENT_ID,
    OFFICIAL_SITE_LIST_URL,
)

_LOGGER = logging.getLogger(__name__)

_NON_WECHAT_CLIENT_IDS = frozenset({"comh5ghmqj"})
_FETCH_TIMEOUT = aiohttp.ClientTimeout(total=8)

# 29 verified direct presets + 1 special-prefix preset (pc22ec4wechatJM0105).
PRESET_REGIONS: tuple[dict[str, str], ...] = (
    {"client_id": DEFAULT_CLIENT_ID, "org_code": DEFAULT_ORG_CODE, "org_name": DEFAULT_ORG_NAME, "org_id": ""},
    {"client_id": "pe92a8wechatSU0105", "org_code": "SU0105", "org_name": "苏州港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatWJ0105", "org_code": "WJ0105", "org_name": "吴江港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatZI0105", "org_code": "ZI0105", "org_name": "淄博港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatYX0105", "org_code": "YX0105", "org_name": "宜兴港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatTZ0105", "org_code": "TZ0105", "org_name": "泰州港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatTZ0106", "org_code": "TZ0106", "org_name": "泰兴港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatJJ0105", "org_code": "JJ0105", "org_name": "靖江港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatDA0105", "org_code": "DA0105", "org_name": "丹阳港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatXZ0105", "org_code": "XZ0105", "org_name": "徐州港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatPX0105", "org_code": "PX0105", "org_name": "沛县港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatMA0105", "org_code": "MA0105", "org_name": "马鞍山港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatMA0103", "org_code": "MA0103", "org_name": "当涂港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatMA0107", "org_code": "MA0107", "org_name": "和县港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatAQ0105", "org_code": "AQ0105", "org_name": "安庆港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatTL0105", "org_code": "TL0105", "org_name": "铜陵港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatWF0105", "org_code": "WF0105", "org_name": "潍坊港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatWI0105", "org_code": "WI0105", "org_name": "威海港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatLK0105", "org_code": "LK0105", "org_name": "龙口港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatZS0105", "org_code": "ZS0105", "org_name": "中山港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatQY0105", "org_code": "QY0105", "org_name": "清远港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechat42", "org_code": "42", "org_name": "港华燃气 (42)", "org_id": ""},
    {"client_id": "pe92a8wechatMY0105", "org_code": "MY0105", "org_name": "绵阳港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatDY0105", "org_code": "DY0105", "org_name": "大邑港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatPS0105", "org_code": "PS0105", "org_name": "平山港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatST0105", "org_code": "ST0105", "org_name": "汕头港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatCY0105", "org_code": "CY0105", "org_name": "朝阳港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatJL0105", "org_code": "JL0105", "org_name": "吉林港华燃气有限公司", "org_id": ""},
    {"client_id": "pe92a8wechatQQ0105", "org_code": "QQ0105", "org_name": "齐齐哈尔港华燃气有限公司", "org_id": ""},
    {"client_id": "pc22ec4wechatJM0105", "org_code": "JM0105", "org_name": "青岛中即港华燃气有限公司", "org_id": ""},
)


def build_client_id_from_org_code(org_code: str) -> str:
    """Build WeChat H5 clientid from orgCode without stripping numeric prefixes.

    Example: ``11301_DY0105`` -> ``pe92a8wechat11301DY0105``.
    """
    cleaned = str(org_code or "").strip().replace("_", "")
    return f"pe92a8wechat{cleaned}" if cleaned else ""


def _is_blocked_client_id(client_id: str) -> bool:
    """Return True if client_id is empty or a known non-WeChat H5 entry."""
    cid = client_id.strip()
    if not cid:
        return True
    return cid.lower() in _NON_WECHAT_CLIENT_IDS


def _extract_client_id_from_url(url: str) -> str:
    """Extract clientid query parameter from a mobile businessPath URL."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    query_params = parse_qs(parsed.query)
    for key, values in query_params.items():
        if key.lower() == "clientid" and values:
            cid = str(values[0]).strip()
            if cid and not _is_blocked_client_id(cid):
                return cid
    if parsed.fragment and "?" in parsed.fragment:
        frag_query = parsed.fragment.split("?", 1)[1]
        for key, values in parse_qs(frag_query).items():
            if key.lower() == "clientid" and values:
                cid = str(values[0]).strip()
                if cid and not _is_blocked_client_id(cid):
                    return cid
    return ""


def _extract_official_entries(
    official_rows: list[dict[str, Any]] | None,
) -> list[dict[str, str]]:
    """Extract normalized candidate dicts from the official site list payload."""
    results: list[dict[str, str]] = []
    if not official_rows:
        return results

    for row in official_rows:
        if not isinstance(row, dict):
            continue
        org_name = str(
            row.get("siteName")
            or row.get("orgName")
            or row.get("name")
            or ""
        ).strip()
        org_code = str(row.get("orgCode") or row.get("siteCode") or "").strip()
        org_id = str(row.get("orgId") or "").strip()
        biz_list = row.get("siteBusinessListMobile")
        if not isinstance(biz_list, list):
            continue
        for biz in biz_list:
            if not isinstance(biz, dict):
                continue
            cid = _extract_client_id_from_url(biz.get("businessPath", ""))
            if not cid or _is_blocked_client_id(cid):
                continue
            results.append(
                {
                    "client_id": cid,
                    "org_code": org_code,
                    "org_name": org_name,
                    "org_id": org_id,
                }
            )
    return results


def merge_region_candidates(
    org_list: list[dict[str, Any]] | None,
    official_rows: list[dict[str, Any]] | None,
    fallback: tuple[dict[str, str], ...] | list[dict[str, str]] = PRESET_REGIONS,
) -> list[dict[str, str]]:
    """Merge orgList, official site list, and static fallback into deduplicated candidates.

    Each returned item has keys: ``client_id``, ``org_code``, ``org_name``, ``org_id``.
    - Filters out ``comh5ghmqj`` (non-WeChat comh5 channel).
    - Prefers explicit special ``client_id`` values from official mobile links.
    - Deduplicates by ``client_id``.
    - Keeps Hangzhou (``pe92a8wechatYH0105``) first.
    """
    official_entries = _extract_official_entries(official_rows)
    special_by_name: dict[str, str] = {}
    special_by_code: dict[str, str] = {}

    for entry in official_entries:
        cid = entry["client_id"]
        if not cid.startswith("pe92a8wechat"):
            if entry["org_name"]:
                special_by_name[entry["org_name"]] = cid
            if entry["org_code"]:
                special_by_code[entry["org_code"]] = cid

    merged: dict[str, dict[str, str]] = {}

    def _add(client_id: str, org_code: str, org_name: str, org_id: str = "") -> None:
        cid = str(client_id or "").strip()
        if _is_blocked_client_id(cid):
            return
        code = str(org_code or "").strip()
        name = str(org_name or "").strip() or code or cid
        oid = str(org_id or "").strip()
        if cid in merged:
            existing = merged[cid]
            if not existing["org_id"] and oid:
                existing["org_id"] = oid
            if not existing["org_code"] and code:
                existing["org_code"] = code
            if (not existing["org_name"] or existing["org_name"] == existing["org_code"]) and name:
                existing["org_name"] = name
            return
        merged[cid] = {
            "client_id": cid,
            "org_code": code,
            "org_name": name,
            "org_id": oid,
        }

    # 1. Explicit official site mobile links first (preserves special prefixes).
    for entry in official_entries:
        _add(entry["client_id"], entry["org_code"], entry["org_name"], entry["org_id"])

    # 2. Organization list from discovery clientid (WJ0105 -> 154+ orgs).
    for org in org_list or []:
        if not isinstance(org, dict):
            continue
        org_code = str(org.get("orgCode") or "").strip()
        org_name = str(org.get("orgName") or org.get("shortName") or "").strip()
        org_id = str(org.get("orgId") or "").strip()
        if not org_code:
            continue
        cid = (
            special_by_code.get(org_code)
            or special_by_name.get(org_name)
            or build_client_id_from_org_code(org_code)
        )
        _add(cid, org_code, org_name, org_id)

    # 3. Static fallback presets (ensures 29 direct + JM0105 are always present).
    for preset in fallback:
        _add(
            preset.get("client_id", ""),
            preset.get("org_code", ""),
            preset.get("org_name", ""),
            preset.get("org_id", ""),
        )

    items = list(merged.values())
    items.sort(
        key=lambda item: (
            0 if item["client_id"] == DEFAULT_CLIENT_ID else 1,
            item["org_name"],
            item["client_id"],
        )
    )
    return items


async def _fetch_official_site_list(session: aiohttp.ClientSession) -> list[dict[str, Any]]:
    """Fetch official TownGas site list JSON; return empty list on failure."""
    try:
        async with session.get(OFFICIAL_SITE_LIST_URL, timeout=_FETCH_TIMEOUT) as resp:
            if resp.status != 200:
                _LOGGER.debug("Official site list returned status=%s", resp.status)
                return []
            payload = await resp.json(content_type=None)
    except Exception as err:
        _LOGGER.debug("Failed to fetch official site list: %s", err)
        return []

    if isinstance(payload, dict):
        rows = payload.get("rows") or payload.get("data")
        if isinstance(rows, list):
            return [r for r in rows if isinstance(r, dict)]
    elif isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    return []


async def async_fetch_region_candidates(
    session: aiohttp.ClientSession,
    api: Any,
) -> list[dict[str, str]]:
    """Concurrently fetch orgList and official site list, falling back to PRESET_REGIONS."""
    async def _fetch_orgs() -> list[dict[str, Any]]:
        try:
            return await asyncio.wait_for(
                api.get_org_list(DISCOVERY_CLIENT_ID),
                timeout=8,
            )
        except Exception as err:
            _LOGGER.debug("Failed to fetch discovery orgList: %s", err)
            return []

    org_list, official_rows = await asyncio.gather(
        _fetch_orgs(),
        _fetch_official_site_list(session),
    )
    return merge_region_candidates(org_list, official_rows, fallback=PRESET_REGIONS)
