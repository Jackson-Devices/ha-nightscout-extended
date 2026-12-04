"""Polls Nightscout."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from datetime import timedelta
from itertools import pairwise
from math import isfinite
from time import monotonic
from typing import Literal, TypedDict

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    NightscoutAuthError,
    NightscoutClient,
    NightscoutConnectionError,
    NightscoutData,
    NightscoutStatusError,
)
from .const import (
    ALARM_THRESHOLD_OPTIONS,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    UNIT_MGDL,
    UNIT_MMOL,
)

_LOGGER = logging.getLogger(__name__)
_STATUS_REFRESH_SECONDS = 300  # The shipped cadence for the local alarm settings.
_STATUS_STALE_SECONDS = 7200
_STATUS_ISSUES = ("thresholds_invalid", "status_units_invalid", "status_units_changed", "status_stale")

type SiteUnits = Literal["mg/dl", "mmol"]

_THRESHOLD_FIELDS = {
    "urgent_low": "bgLow",
    "low": "bgTargetBottom",
    "high": "bgTargetTop",
    "urgent_high": "bgHigh",
}
_ALARM_FLAG_FIELDS = {
    "urgent_low": "alarmUrgentLow",
    "low": "alarmLow",
    "high": "alarmHigh",
    "urgent_high": "alarmUrgentHigh",
}

type NightscoutConfigEntry = ConfigEntry[NightscoutCoordinator]


class AlarmSettings(TypedDict):
    """Settings for the HA threshold indication."""

    units: SiteUnits
    thresholds_mgdl: dict[str, float]
    enabled: dict[str, bool]


def status_units(status: Mapping) -> SiteUnits | None:
    """Read the stock display unit without guessing or coercing unknown input."""
    settings = status.get("settings")
    units = settings.get("units") if isinstance(settings, Mapping) else None
    if isinstance(units, str):
        units = units.lower()
        if units == "mg/dl":
            return "mg/dl"
        if units == "mmol":
            return "mmol"
    return None


def finite_threshold_mgdl(value: object) -> float | None:
    """Accept only finite numeric values for alarm thresholds."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if isfinite(number) else None


_JS_DECIMAL = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def timeago_limit_minutes(value: object, default: float) -> float | None:
    """A Time Ago limit as lib/plugins/timeago.js uses it: `Mins || default`, then JavaScript arithmetic.

    Environment overrides are served as strings (ALARM_TIMEAGO_WARN_MINS=20 serves "20"), defaults as numbers.
    Returns None when the result is not a finite number: stock's `age > NaN` is never true, so it never fires.
    """
    if value is None or value is False or value == "" or (isinstance(value, (int, float)) and not value):
        value = default  # JavaScript falsy: null, false, 0, NaN, ""
    if isinstance(value, bool):
        number = float(value)
    elif isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):  # Number(string): surrounding whitespace ignored, decimal notation only
        text = value.strip()
        number = 0.0 if not text else float(text) if _JS_DECIMAL.fullmatch(text) else float("nan")
    else:
        return None
    return number if isfinite(number) else None


def thresholds_ordered(thresholds: Mapping[str, float]) -> bool:
    """Check known thresholds in Nightscout's raw mg/dL order."""
    values = (thresholds[key] for key in ALARM_THRESHOLD_OPTIONS if key in thresholds)
    return all(lower < upper for lower, upper in pairwise(values))


def _read_thresholds(status: Mapping) -> tuple[dict[str, float], list[str]]:
    settings = status.get("settings")
    raw = settings.get("thresholds") if isinstance(settings, Mapping) else None
    thresholds = {}
    invalid_fields = []
    for key, field in _THRESHOLD_FIELDS.items():
        value = finite_threshold_mgdl(raw.get(field)) if isinstance(raw, Mapping) else None
        if value is None:
            invalid_fields.append(field)
        else:
            thresholds[key] = value
    return thresholds, invalid_fields


def _async_set_status_issue(
    hass: HomeAssistant, entry_id: str, reason: str, active: bool, keys: list[str] | None = None
) -> None:
    issue_id = f"{reason}_{entry_id}"
    existing = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    if not active:
        if existing is not None:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    details = ", ".join(keys) if keys else "Nightscout status"
    if existing is None or not existing.active:
        _LOGGER.warning("%s: %s", reason, details)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=reason,
        translation_placeholders={"keys": details} if keys else None,
    )


def async_initial_status_units(hass: HomeAssistant, entry_id: str, status: dict) -> SiteUnits:
    """Require a known unit at setup and report malformed status through Repairs."""
    units = status_units(status)
    if units is None:
        _, invalid_fields = _read_thresholds(status)
        _async_set_status_issue(hass, entry_id, "thresholds_invalid", bool(invalid_fields), invalid_fields)
        _async_set_status_issue(hass, entry_id, "status_units_invalid", True)
        raise ConfigEntryNotReady("status_units_invalid")
    return units


def async_clear_status_issues(hass: HomeAssistant, entry_id: str) -> None:
    """Clear entry-specific status issues when Home Assistant removes the entry."""
    for reason in _STATUS_ISSUES:
        _async_set_status_issue(hass, entry_id, reason, False)


class NightscoutCoordinator(DataUpdateCoordinator[NightscoutData]):
    """Fetches all values in one request."""

    config_entry: NightscoutConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: NightscoutConfigEntry,
        client: NightscoutClient,
        status: dict,
        initial_units: SiteUnits,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ),
        )
        self.client = client
        self._initial_units = initial_units
        self._site_units = initial_units
        self.units = UNIT_MMOL if initial_units == "mmol" else UNIT_MGDL
        self._status_checked_at = monotonic()
        self._status_refresh_due = self._status_checked_at + _STATUS_REFRESH_SECONDS
        self._async_apply_status(status)

    @property
    def _site_settings(self) -> dict:
        settings = self.status.get("settings")
        return settings if isinstance(settings, dict) else {}

    @property
    def site_alarm_thresholds_mgdl(self) -> dict[str, float]:
        """Read known thresholds for options validation without chart defaults."""
        return self._status_thresholds.copy() if self._alarm_status_available else {}

    @property
    def alarm_settings(self) -> AlarmSettings | None:
        """Read current site units and enable flags, with local threshold overrides."""
        settings = self._site_settings
        units = self._site_units
        if not self._alarm_status_available or units is None:
            return None

        enabled = {}
        for key, field in _ALARM_FLAG_FIELDS.items():
            flag = settings.get(field)
            if not isinstance(flag, bool):
                return None
            enabled[key] = flag

        thresholds = self.site_alarm_thresholds_mgdl
        for key, option in ALARM_THRESHOLD_OPTIONS.items():
            if option in self.config_entry.options:
                value = finite_threshold_mgdl(self.config_entry.options[option])
                if value is None or value <= 0:
                    return None
                thresholds[key] = value

        if len(thresholds) != len(ALARM_THRESHOLD_OPTIONS) or not thresholds_ordered(thresholds):
            return None
        return {"units": units, "thresholds_mgdl": thresholds, "enabled": enabled}

    @property
    def site_units(self) -> SiteUnits | None:
        return self._site_units

    @property
    def timeago_minutes(self) -> dict[str, float | None] | None:
        """Nightscout's Time Ago limits (lib/plugins/timeago.js checkStatus); None for a disabled limit."""
        settings = self._site_settings
        out: dict[str, float | None] = {}
        for key, flag, minutes, default in (
            ("warn", "alarmTimeagoWarn", "alarmTimeagoWarnMins", 15),
            ("urgent", "alarmTimeagoUrgent", "alarmTimeagoUrgentMins", 30),
        ):
            enabled = settings.get(flag)
            if not isinstance(enabled, bool):
                return None
            out[key] = timeago_limit_minutes(settings.get(minutes), default) if enabled else None
        return out

    @property
    def thresholds_mgdl(self) -> dict[str, float] | None:
        """Return all four site thresholds in raw mg/dL when stock settings are valid."""
        if len(self._status_thresholds) != len(_THRESHOLD_FIELDS):
            return None
        return self._status_thresholds.copy()

    def _async_apply_status(self, status: dict) -> None:
        self.status = status
        self._status_thresholds, invalid_fields = _read_thresholds(status)
        entry_id = self.config_entry.entry_id
        _async_set_status_issue(self.hass, entry_id, "thresholds_invalid", bool(invalid_fields), invalid_fields)

        units = status_units(status)
        self._alarm_status_available = units is not None
        _async_set_status_issue(self.hass, entry_id, "status_units_invalid", units is None)
        if units is not None:
            self._site_units = units
            self._status_checked_at = monotonic()
            _async_set_status_issue(self.hass, entry_id, "status_units_changed", units != self._initial_units)
            _async_set_status_issue(self.hass, entry_id, "status_stale", False)

    async def _async_refresh_status(self) -> None:
        if monotonic() >= self._status_refresh_due:
            uses_api_secret = self.client.uses_api_secret
            try:
                status = await self.client.async_get_status()
            except NightscoutStatusError:
                self.client.set_uses_api_secret(uses_api_secret)
                self._async_apply_status({})
            except (NightscoutAuthError, NightscoutConnectionError):
                # A failed status-only read must not invalidate healthy readings or chart bands.
                self.client.set_uses_api_secret(uses_api_secret)
                self._alarm_status_available = False
            else:
                self._async_apply_status(status)
            finally:
                self._status_refresh_due = monotonic() + _STATUS_REFRESH_SECONDS
        if monotonic() - self._status_checked_at >= _STATUS_STALE_SECONDS:
            _async_set_status_issue(self.hass, self.config_entry.entry_id, "status_stale", True)

    async def _async_update_data(self) -> NightscoutData:
        try:
            data = await self.client.async_get_data()
        except NightscoutAuthError as err:
            raise ConfigEntryAuthFailed("Nightscout rejected the token or API secret") from err
        except NightscoutConnectionError as err:
            raise UpdateFailed(f"Could not read Nightscout: {err}") from err
        await self._async_refresh_status()
        self._update_treatment_issue(data)
        return data

    def _update_treatment_issue(self, data: NightscoutData) -> None:
        issue_id = f"malformed_treatments_{self.config_entry.entry_id}"
        if data.treatment_issues:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="malformed_treatments",
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
