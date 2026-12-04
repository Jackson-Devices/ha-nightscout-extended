"""Config flow for Nightscout Extended."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    API_VERSIONS,
    ApiVersion,
    NightscoutAuthError,
    NightscoutClient,
    NightscoutConnectionError,
    NightscoutStatusError,
)
from .const import (
    CONF_RESERVOIR_UPLOADER,
    ALARM_THRESHOLD_OPTIONS,
    CONF_API_VERSION,
    CONF_SCAN_INTERVAL,
    CONF_SGV_HISTORY_DAYS,
    CONF_USE_API_SECRET,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MIN_SCAN_INTERVAL,
    UNIT_MGDL,
)
from .coordinator import finite_threshold_mgdl, status_units, thresholds_ordered
from .sgv_history import DEFAULT_HISTORY_DAYS, MAX_HISTORY_DAYS, MIN_HISTORY_DAYS

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
ALARM_THRESHOLD = NumberSelector(
    NumberSelectorConfig(mode=NumberSelectorMode.BOX, step="any", unit_of_measurement=UNIT_MGDL)
)


def _normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if "://" not in url:
        url = f"https://{url}"
    return url


class NightscoutExtendedConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ask for the Nightscout URL and a token or API secret."""

    VERSION = 1

    async def _validate(
        self, url: str, credential: str | None, api_version: ApiVersion = "auto",
    ) -> tuple[dict[str, Any], bool, str | None]:
        """Returns (status, uses_api_secret, error key)."""
        client = NightscoutClient(
            async_get_clientsession(self.hass), url, credential, api_version=api_version,
        )
        try:
            status = await client.async_get_status()
        except NightscoutAuthError:
            return {}, False, "invalid_auth"
        except NightscoutStatusError:
            return {}, False, "status_units_invalid"
        except NightscoutConnectionError:
            return {}, False, "cannot_connect"
        if status_units(status) is None:
            return {}, False, "status_units_invalid"
        return status, client.uses_api_secret, None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = _normalize_url(user_input[CONF_URL])
            if not urlparse(url).netloc:
                errors[CONF_URL] = "invalid_url"
            else:
                await self.async_set_unique_id(url.lower())
                self._abort_if_unique_id_configured()
                credential = user_input.get(CONF_API_KEY) or None
                status, uses_secret, error = await self._validate(url, credential)
                if error:
                    errors["base"] = error
                else:
                    title = (status.get("settings") or {}).get("customTitle") or urlparse(url).netloc
                    return self.async_create_entry(
                        title=title,
                        data={CONF_URL: url, CONF_API_KEY: credential, CONF_USE_API_SECRET: uses_secret},
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_URL): str, vol.Optional(CONF_API_KEY): PASSWORD}),
                user_input,
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            credential = user_input.get(CONF_API_KEY) or None
            _, uses_secret, error = await self._validate(
                entry.data[CONF_URL], credential, entry.options.get(CONF_API_VERSION, "auto"),
            )
            if error:
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_API_KEY: credential, CONF_USE_API_SECRET: uses_secret},
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Optional(CONF_API_KEY): PASSWORD}),
            description_placeholders={"url": entry.data[CONF_URL]},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return NightscoutExtendedOptionsFlow()


class NightscoutExtendedOptionsFlow(OptionsFlow):
    """Set the update interval and optional HA threshold overrides."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        current_options = self.config_entry.options
        errors: dict[str, str] = {}
        if user_input is not None:
            options = dict(current_options)
            uploader = user_input.get(CONF_RESERVOIR_UPLOADER)
            if uploader and uploader.strip():
                options[CONF_RESERVOIR_UPLOADER] = uploader
            else:
                options.pop(CONF_RESERVOIR_UPLOADER, None)
            options[CONF_SCAN_INTERVAL] = int(user_input[CONF_SCAN_INTERVAL])
            options[CONF_API_VERSION] = user_input.get(CONF_API_VERSION, current_options.get(CONF_API_VERSION, "auto"))
            days = float(user_input.get(CONF_SGV_HISTORY_DAYS, current_options.get(CONF_SGV_HISTORY_DAYS, DEFAULT_HISTORY_DAYS)))
            if not days.is_integer() or not MIN_HISTORY_DAYS <= days <= MAX_HISTORY_DAYS:
                errors[CONF_SGV_HISTORY_DAYS] = "invalid_history_days"
            else:
                options[CONF_SGV_HISTORY_DAYS] = int(days)
            overrides = {}
            for key, option in ALARM_THRESHOLD_OPTIONS.items():
                options.pop(option, None)
                if option not in user_input:
                    continue
                value = finite_threshold_mgdl(user_input[option])
                if value is None or value <= 0:
                    errors[option] = "invalid_alarm_threshold"
                    continue
                overrides[key] = options[option] = value

            coordinator = getattr(self.config_entry, "runtime_data", None)
            site_thresholds = coordinator.site_alarm_thresholds_mgdl if coordinator else {}
            if overrides and not thresholds_ordered(site_thresholds | overrides):
                errors["base"] = "alarm_threshold_order"
            if not errors:
                return self.async_create_entry(data=options)

        values = current_options if user_input is None else user_input
        fields = {
            vol.Optional(
                CONF_RESERVOIR_UPLOADER,
                description={"suggested_value": values.get(CONF_RESERVOIR_UPLOADER, "")},
            ): TextSelector(),
            vol.Required(
                CONF_SCAN_INTERVAL,
                default=values.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_SCAN_INTERVAL, max=900, step=10,
                    unit_of_measurement="s", mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_API_VERSION, default=values.get(CONF_API_VERSION, "auto"),
            ): vol.In(API_VERSIONS),
            vol.Required(
                CONF_SGV_HISTORY_DAYS, default=values.get(CONF_SGV_HISTORY_DAYS, DEFAULT_HISTORY_DAYS),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_HISTORY_DAYS, max=MAX_HISTORY_DAYS, step=1,
                    unit_of_measurement="d", mode=NumberSelectorMode.BOX,
                )
            ),
        }
        for option in ALARM_THRESHOLD_OPTIONS.values():
            value = finite_threshold_mgdl(values.get(option))
            description = {"suggested_value": value} if value is not None else None
            fields[vol.Optional(option, description=description)] = ALARM_THRESHOLD

        return self.async_show_form(step_id="init", data_schema=vol.Schema(fields), errors=errors)
