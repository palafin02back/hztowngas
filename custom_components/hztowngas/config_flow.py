"""Config flow for TownGas Meter — multi-region discovery + auto account discovery."""

from __future__ import annotations

import base64
from io import BytesIO
import logging
from typing import Any

import qrcode
import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .api import TownGasApi, extract_auth_code
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_API_HOST,
    CONF_AUTH_CODE,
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
    CUSTOM_REGION_VALUE,
    DEFAULT_API_BASE,
    DEFAULT_CLIENT_ID,
    DEFAULT_OAUTH_BASE,
    DEFAULT_ORG_CODE,
    DEFAULT_ORG_NAME,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TOKEN_REFRESH_INTERVAL,
    DOMAIN,
)
from .regions import PRESET_REGIONS, async_fetch_region_candidates

_LOGGER = logging.getLogger(__name__)

CONF_REGION = "region"
CONF_CUSTOM_CLIENT_ID = "custom_client_id"


class TownGasConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for TownGas Meter."""

    VERSION = 1

    @staticmethod
    def async_get_options_flow(config_entry: Any) -> OptionsFlow:
        """Return the options flow handler."""
        try:
            return TownGasOptionsFlow()
        except TypeError:
            return TownGasOptionsFlow(config_entry)

    def __init__(self) -> None:
        """Init flow state."""
        self._oauth_url: str = ""
        self._region_candidates: list[dict[str, str]] = []
        self._client_id: str = DEFAULT_CLIENT_ID
        self._api_host: str = DEFAULT_API_BASE
        self._oauth_host: str = DEFAULT_OAUTH_BASE
        self._org_id: str = ""
        self._org_code: str = DEFAULT_ORG_CODE
        self._org_name: str = DEFAULT_ORG_NAME
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._token_expires_in: int = 7200
        self._token_create_time: float = 0
        self._discovered_accounts: list[dict[str, str]] = []

    def _make_api(
        self,
        *,
        client_id: str | None = None,
        api_host: str | None = None,
        oauth_host: str | None = None,
        access_token: str | None = None,
        refresh_token: str | None = None,
        token_create_time: float = 0,
        token_expires_in: int = 7200,
    ) -> TownGasApi:
        """Build a TownGasApi instance using HA's standard verified aiohttp session."""
        session = async_get_clientsession(self.hass)
        return TownGasApi(
            session,
            access_token=access_token,
            refresh_token=refresh_token,
            token_create_time=token_create_time,
            token_expires_in=token_expires_in,
            client_id=client_id or self._client_id,
            api_host=api_host or self._api_host,
            oauth_host=oauth_host or self._oauth_host,
        )

    def _oauth_qr_markdown(self) -> str:
        """Generate markdown image from OAuth URL QRCode."""
        if not self._oauth_url:
            return ""
        qr = qrcode.QRCode(border=2, box_size=5)
        qr.add_data(self._oauth_url)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"![oauth_qr](data:image/png;base64,{b64})"

    def _region_options(self) -> list[SelectOptionDict]:
        """Build dropdown options for region selection."""
        candidates = self._region_candidates or list(PRESET_REGIONS)
        options: list[SelectOptionDict] = []
        for item in candidates:
            cid = item["client_id"]
            name = item.get("org_name") or item.get("org_code") or cid
            code = item.get("org_code") or ""
            label = f"{name} ({code})" if code and code not in name else name
            options.append(SelectOptionDict(value=cid, label=label))
        options.append(
            SelectOptionDict(value=CUSTOM_REGION_VALUE, label="自定义 clientid")
        )
        return options

    async def _create_entry_from_account(
        self,
        *,
        subs_id: str,
        subs_code: str,
        org_id: str,
        org_code: str,
        scan_interval: int,
        token_refresh_interval: int,
    ) -> ConfigFlowResult:
        """Finalize and create a config entry with unique_id = subs_id."""
        await self.async_set_unique_id(subs_id)
        self._abort_if_unique_id_configured()

        title_org = self._org_name or "港华燃气"
        title = f"{title_org} {subs_code}" if "港华" in title_org else f"港华燃气 {subs_code}"
        return self.async_create_entry(
            title=title,
            data={
                CONF_ACCESS_TOKEN: self._access_token,
                CONF_REFRESH_TOKEN: self._refresh_token,
                CONF_TOKEN_EXPIRES_IN: self._token_expires_in,
                CONF_TOKEN_CREATE_TIME: self._token_create_time,
                CONF_SUBS_ID: subs_id,
                CONF_SUBS_CODE: subs_code,
                CONF_CLIENT_ID: self._client_id,
                CONF_ORG_ID: org_id or self._org_id,
                CONF_ORG_CODE: org_code or self._org_code,
                CONF_ORG_NAME: self._org_name,
                CONF_API_HOST: self._api_host,
                CONF_OAUTH_HOST: self._oauth_host,
            },
            options={
                CONF_SCAN_INTERVAL: scan_interval,
                CONF_TOKEN_REFRESH_INTERVAL: token_refresh_interval,
            },
        )

    # ------------------------------------------------------------------
    #  Setup flow: user -> region -> qr -> auth -> select_account/manual_account
    # ------------------------------------------------------------------

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Entry point: delegate directly to region selection."""
        return await self.async_step_region(user_input)

    async def async_step_region(
        self, user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Step 1: select gas company region or enter a custom clientid."""
        errors: dict[str, str] = {}

        if not self._region_candidates:
            session = async_get_clientsession(self.hass)
            api = self._make_api()
            self._region_candidates = await async_fetch_region_candidates(session, api)

        if user_input is not None:
            selected = str(user_input.get(CONF_REGION) or DEFAULT_CLIENT_ID).strip()
            custom_cid = str(user_input.get(CONF_CUSTOM_CLIENT_ID) or "").strip()
            client_id = custom_cid if selected == CUSTOM_REGION_VALUE else selected

            if not client_id:
                errors["base"] = "invalid_client_id"
            else:
                api = self._make_api(client_id=client_id)
                try:
                    env_resp = await api.get_env(client_id)
                except Exception:
                    _LOGGER.exception("Failed to validate clientid via /conf/env")
                    errors["base"] = "cannot_connect"
                    env_resp = {}

                if not errors:
                    result_code = str(env_resp.get("resultCode", "")).strip() if isinstance(env_resp, dict) else ""
                    datas = (
                        env_resp.get("datas")
                        if isinstance(env_resp, dict) and isinstance(env_resp.get("datas"), dict)
                        else (env_resp if isinstance(env_resp, dict) else {})
                    )
                    if result_code != "0":
                        errors["base"] = "invalid_client_id"
                    else:
                        channel_type = str(datas.get("channelType") or "").strip().lower()
                        appid = datas.get("appid")
                        if channel_type != "wechat" or not appid:
                            errors["base"] = "not_wechat_channel"
                        else:
                            api_host = str(datas.get("apiHost") or DEFAULT_API_BASE).strip()
                            oauth_host = str(datas.get("oauthHost") or DEFAULT_OAUTH_BASE).strip()
                            self._client_id = client_id
                            self._api_host = api_host
                            self._oauth_host = oauth_host

                            # Resolve org info from /org/orgList using validated hosts
                            api_validated = self._make_api(
                                client_id=client_id,
                                api_host=api_host,
                                oauth_host=oauth_host,
                            )
                            matched = next(
                                (c for c in self._region_candidates if c["client_id"] == client_id),
                                None,
                            )
                            try:
                                org_info = await api_validated.resolve_org_info(client_id)
                            except Exception:
                                _LOGGER.debug("resolve_org_info failed for %s", client_id, exc_info=True)
                                org_info = None

                            if org_info:
                                self._org_id = org_info["orgId"]
                                self._org_code = org_info["orgCode"] or (matched["org_code"] if matched else "")
                                self._org_name = (
                                    org_info["orgName"]
                                    or str(datas.get("clientName") or "").strip()
                                    or (matched["org_name"] if matched else "")
                                )
                            else:
                                self._org_id = matched["org_id"] if matched else ""
                                self._org_code = matched["org_code"] if matched else ""
                                self._org_name = (
                                    str(datas.get("clientName") or "").strip()
                                    or (matched["org_name"] if matched else "")
                                    or DEFAULT_ORG_NAME
                                )
                            return await self.async_step_qr()

        return self.async_show_form(
            step_id="region",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_REGION, default=DEFAULT_CLIENT_ID): SelectSelector(
                        SelectSelectorConfig(
                            options=self._region_options(),
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Optional(CONF_CUSTOM_CLIENT_ID, default=""): str,
                }
            ),
            errors=errors,
        )

    async def async_step_qr(
        self, user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Step 2: show OAuth QR code for WeChat authorization."""
        if user_input is not None:
            return await self.async_step_auth()

        api = self._make_api()
        try:
            self._oauth_url = await api.get_oauth_url()
        except Exception:
            _LOGGER.exception("Failed to get OAuth URL")
            return self.async_abort(reason="oauth_url_failed")

        return self.async_show_form(
            step_id="qr",
            description_placeholders={
                "oauth_url": self._oauth_url,
                "oauth_qr_markdown": self._oauth_qr_markdown(),
                "organisation": self._org_name or DEFAULT_ORG_NAME,
            },
            data_schema=vol.Schema({}),
        )

    async def async_step_auth(
        self, user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Step 3: exchange pasted authCode for tokens and discover bound accounts."""
        errors: dict[str, str] = {}

        if user_input is not None:
            auth_code = extract_auth_code(user_input.get(CONF_AUTH_CODE, ""))
            api = self._make_api()
            try:
                data = await api.exchange_token(auth_code)
            except Exception:
                _LOGGER.exception("Token exchange failed")
                errors["base"] = "exchange_failed"
                data = {}

            if isinstance(data, dict) and data.get("access_token"):
                self._access_token = api.access_token
                self._refresh_token = api.refresh_token
                self._token_expires_in = api.token_expires_in
                self._token_create_time = api.token_create_time

                self._discovered_accounts = []
                if self._org_id:
                    try:
                        self._discovered_accounts = await api.discover_bound_accounts(
                            self._org_id
                        )
                    except Exception:
                        _LOGGER.debug("Account auto-discovery failed", exc_info=True)
                        self._discovered_accounts = []

                if self._discovered_accounts:
                    return await self.async_step_select_account()
                return await self.async_step_manual_account()

            if not errors:
                errors["base"] = "auth_failed"

        return self.async_show_form(
            step_id="auth",
            description_placeholders={
                "oauth_url": self._oauth_url,
                "oauth_qr_markdown": self._oauth_qr_markdown(),
                "organisation": self._org_name or DEFAULT_ORG_NAME,
            },
            data_schema=vol.Schema({vol.Required(CONF_AUTH_CODE): str}),
            errors=errors,
        )

    async def async_step_select_account(
        self, user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Step 4a: pick a discovered bound gas account."""
        errors: dict[str, str] = {}

        if user_input is not None:
            chosen_subs_id = str(user_input.get(CONF_SUBS_ID) or "").strip()
            account = next(
                (a for a in self._discovered_accounts if a["subsId"] == chosen_subs_id),
                None,
            )
            if not account:
                errors["base"] = "subs_required"
            else:
                scan_interval = int(
                    user_input.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
                )
                token_refresh_interval = int(
                    user_input.get(
                        CONF_TOKEN_REFRESH_INTERVAL, DEFAULT_TOKEN_REFRESH_INTERVAL
                    )
                )
                return await self._create_entry_from_account(
                    subs_id=account["subsId"],
                    subs_code=account["subsCode"] or account["subsId"],
                    org_id=account.get("orgId") or self._org_id,
                    org_code=account.get("orgCode") or self._org_code,
                    scan_interval=scan_interval,
                    token_refresh_interval=token_refresh_interval,
                )

        options: list[SelectOptionDict] = []
        for acct in self._discovered_accounts:
            parts = [acct.get("subsCode") or acct["subsId"]]
            if acct.get("subsName"):
                parts.append(acct["subsName"])
            if acct.get("subsAddr"):
                parts.append(acct["subsAddr"])
            options.append(
                SelectOptionDict(value=acct["subsId"], label=" · ".join(parts))
            )

        default_account = self._discovered_accounts[0]["subsId"]
        return self.async_show_form(
            step_id="select_account",
            description_placeholders={
                "organisation": self._org_name or DEFAULT_ORG_NAME,
            },
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SUBS_ID, default=default_account): SelectSelector(
                        SelectSelectorConfig(
                            options=options,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Optional(
                        CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
                    ): vol.All(int, vol.Range(min=60, max=86400)),
                    vol.Optional(
                        CONF_TOKEN_REFRESH_INTERVAL,
                        default=DEFAULT_TOKEN_REFRESH_INTERVAL,
                    ): vol.All(int, vol.Range(min=300, max=7140)),
                }
            ),
            errors=errors,
        )

    async def async_step_manual_account(
        self, user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Step 4b: fallback manual entry of subsId and subsCode."""
        errors: dict[str, str] = {}

        if user_input is not None:
            subs_id = str(user_input.get(CONF_SUBS_ID) or "").strip()
            subs_code = str(user_input.get(CONF_SUBS_CODE) or "").strip()
            if not subs_id or not subs_code:
                errors["base"] = "subs_required"
            else:
                scan_interval = int(
                    user_input.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
                )
                token_refresh_interval = int(
                    user_input.get(
                        CONF_TOKEN_REFRESH_INTERVAL, DEFAULT_TOKEN_REFRESH_INTERVAL
                    )
                )
                return await self._create_entry_from_account(
                    subs_id=subs_id,
                    subs_code=subs_code,
                    org_id=self._org_id,
                    org_code=self._org_code,
                    scan_interval=scan_interval,
                    token_refresh_interval=token_refresh_interval,
                )

        return self.async_show_form(
            step_id="manual_account",
            description_placeholders={
                "organisation": self._org_name or DEFAULT_ORG_NAME,
            },
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SUBS_ID): str,
                    vol.Required(CONF_SUBS_CODE): str,
                    vol.Optional(
                        CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
                    ): vol.All(int, vol.Range(min=60, max=86400)),
                    vol.Optional(
                        CONF_TOKEN_REFRESH_INTERVAL,
                        default=DEFAULT_TOKEN_REFRESH_INTERVAL,
                    ): vol.All(int, vol.Range(min=300, max=7140)),
                }
            ),
            errors=errors,
        )

    # ------------------------------------------------------------------
    #  Re-authentication flow (triggered by ConfigEntryAuthFailed)
    # ------------------------------------------------------------------

    def _load_reauth_context(self) -> None:
        """Restore region/host settings from the existing config entry."""
        entry = self._get_reauth_entry()
        data = entry.data
        self._client_id = str(data.get(CONF_CLIENT_ID) or DEFAULT_CLIENT_ID).strip()
        self._api_host = str(data.get(CONF_API_HOST) or DEFAULT_API_BASE).strip()
        self._oauth_host = str(data.get(CONF_OAUTH_HOST) or DEFAULT_OAUTH_BASE).strip()
        self._org_id = str(data.get(CONF_ORG_ID) or "").strip()
        self._org_code = str(data.get(CONF_ORG_CODE) or DEFAULT_ORG_CODE).strip()
        self._org_name = str(data.get(CONF_ORG_NAME) or DEFAULT_ORG_NAME).strip()

    async def async_step_reauth(
        self, entry_data: dict[str, Any],
    ) -> ConfigFlowResult:
        """Start re-auth when the stored tokens are permanently invalid."""
        self._load_reauth_context()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Step 1 of reauth: show a fresh OAuth QR code."""
        self._load_reauth_context()
        if user_input is not None:
            return await self.async_step_reauth_token()

        api = self._make_api()
        try:
            self._oauth_url = await api.get_oauth_url()
        except Exception:
            _LOGGER.exception("Reauth: failed to get OAuth URL")
            return self.async_abort(reason="oauth_url_failed")

        return self.async_show_form(
            step_id="reauth_confirm",
            description_placeholders={
                "oauth_url": self._oauth_url,
                "oauth_qr_markdown": self._oauth_qr_markdown(),
                "organisation": self._org_name or DEFAULT_ORG_NAME,
            },
            data_schema=vol.Schema({}),
        )

    async def async_step_reauth_token(
        self, user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Step 2 of reauth: exchange new authCode and update the entry."""
        self._load_reauth_context()
        errors: dict[str, str] = {}

        if user_input is not None:
            auth_code = extract_auth_code(user_input.get(CONF_AUTH_CODE, ""))
            api = self._make_api()
            try:
                data = await api.exchange_token(auth_code)
            except Exception:
                _LOGGER.exception("Reauth: token exchange failed")
                errors["base"] = "exchange_failed"
                data = {}

            if isinstance(data, dict) and data.get("access_token"):
                entry = self._get_reauth_entry()
                new_data = {
                    **entry.data,
                    CONF_ACCESS_TOKEN: api.access_token,
                    CONF_REFRESH_TOKEN: api.refresh_token,
                    CONF_TOKEN_EXPIRES_IN: api.token_expires_in,
                    CONF_TOKEN_CREATE_TIME: api.token_create_time,
                    CONF_CLIENT_ID: self._client_id,
                    CONF_ORG_ID: self._org_id or entry.data.get(CONF_ORG_ID, ""),
                    CONF_ORG_CODE: self._org_code,
                    CONF_ORG_NAME: self._org_name,
                    CONF_API_HOST: self._api_host,
                    CONF_OAUTH_HOST: self._oauth_host,
                }
                return self.async_update_reload_and_abort(entry, data=new_data)

            if not errors:
                errors["base"] = "auth_failed"

        return self.async_show_form(
            step_id="reauth_token",
            description_placeholders={
                "oauth_url": self._oauth_url,
                "oauth_qr_markdown": self._oauth_qr_markdown(),
                "organisation": self._org_name or DEFAULT_ORG_NAME,
            },
            data_schema=vol.Schema({vol.Required(CONF_AUTH_CODE): str}),
            errors=errors,
        )


class TownGasOptionsFlow(OptionsFlow):
    """Options flow — lets the user change intervals after setup."""

    def __init__(self, config_entry: Any | None = None) -> None:
        self._compat_entry = config_entry

    @property
    def _entry(self) -> Any:
        return self._compat_entry if self._compat_entry is not None else self.config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show the options form."""
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data={
                    CONF_SCAN_INTERVAL: user_input[CONF_SCAN_INTERVAL],
                    CONF_TOKEN_REFRESH_INTERVAL: user_input[CONF_TOKEN_REFRESH_INTERVAL],
                },
            )

        current_scan = self._entry.options.get(
            CONF_SCAN_INTERVAL,
            self._entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )
        current_token = self._entry.options.get(
            CONF_TOKEN_REFRESH_INTERVAL,
            self._entry.data.get(CONF_TOKEN_REFRESH_INTERVAL, DEFAULT_TOKEN_REFRESH_INTERVAL),
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_SCAN_INTERVAL, default=current_scan): vol.All(
                        int, vol.Range(min=60, max=86400)
                    ),
                    vol.Optional(CONF_TOKEN_REFRESH_INTERVAL, default=current_token): vol.All(
                        int, vol.Range(min=300, max=7140)
                    ),
                }
            ),
        )
