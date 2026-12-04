"""Diagnostics for Nightscout Extended.

People attach these to public GitHub issues, so they hold no credentials, no URL and no health values:
only which values Nightscout returned.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant

from .const import CONF_RESERVOIR_UPLOADER
from .coordinator import NightscoutConfigEntry

TO_REDACT = {CONF_API_KEY, CONF_URL, CONF_RESERVOIR_UPLOADER, "customTitle", "baseURL"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: NightscoutConfigEntry) -> dict[str, Any]:
    coordinator = entry.runtime_data
    status = coordinator.status or {}
    data = coordinator.data
    values = asdict(data) if data else {}
    issues = values.pop("treatment_issues", {})
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": async_redact_data(dict(entry.options), TO_REDACT),
        "nightscout": {
            "version": status.get("version"),
            "units": (status.get("settings") or {}).get("units"),
            "enabled_plugins": (status.get("settings") or {}).get("enable"),
        },
        "values_present": (
            {k: (len(v) if isinstance(v, list) else v is not None) for k, v in values.items()}
            if data else None
        ),
        "treatment_issues": issues,
    }
