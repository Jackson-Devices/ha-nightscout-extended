"""Polls Nightscout."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import timedelta
from itertools import pairwise
from math import inf, isfinite
import re
from time import monotonic
from typing import Any, Literal, TypedDict

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .release import TESTED_RELEASES, ReleaseBehaviour, behaviour_for
from .api import NightscoutAuthError, NightscoutClient, NightscoutConnectionError, NightscoutData
from .const import (
    ALARM_THRESHOLD_OPTIONS,
    CONF_SCAN_INTERVAL,
    CONF_TREATMENT_BOLUS_FLOOR,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_THRESHOLDS_MGDL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)
_STATUS_REFRESH_SECONDS = 300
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

    units: Literal["mg/dl", "mmol"]
    thresholds_mgdl: dict[str, float]
    enabled: dict[str, bool]
    mgdl_per_mmol: float  # the connected release's MMOL_TO_MGDL (release.py)
    # The page's own alarm switches and thresholds as the site serves them (no local overrides): the browser
    # starts from these (lib/client/browser-settings.js) and checks a raised alarm against them.
    site_flags: dict[str, bool]
    site_thresholds_mgdl: dict[str, float]
    # treatmentnotify's alarm snooze (alarm.treatment_snooze_until): whether the server runs it, and its bolus floor.
    treatment_snooze: dict[str, Any]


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


class NightscoutCoordinator(DataUpdateCoordinator[NightscoutData]):
    """Fetches all values in one request."""

    config_entry: NightscoutConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: NightscoutConfigEntry, client: NightscoutClient, units: str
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
        self.units = units
        self.status: dict = {}
        self._status_refresh_due = monotonic() + _STATUS_REFRESH_SECONDS
        self._alarm_status_available = True

    @property
    def _site_settings(self) -> dict:
        settings = self.status.get("settings")
        return settings if isinstance(settings, dict) else {}

    @property
    def site_alarm_thresholds_mgdl(self) -> dict[str, float]:
        """Read known thresholds for options validation without chart defaults."""
        raw = self._site_settings.get("thresholds")
        if not self._alarm_status_available or not isinstance(raw, dict):
            return {}
        return {
            key: number
            for key, field in _THRESHOLD_FIELDS.items()
            if (number := finite_threshold_mgdl(raw.get(field))) is not None
        }

    @property
    def release(self) -> ReleaseBehaviour:
        """The connected release's page behaviour for values the integration recomputes."""
        return behaviour_for(self.status.get("version"))

    @property
    def release_issue_id(self) -> str:
        return f"untested_release_{self.config_entry.entry_id}"

    def update_release_issue(self) -> None:
        """Raise a repair issue while the server reports a release the parity suite has not run, clear it after.

        Values the integration recomputes then follow the nearest release's rules (release.py), which nothing has
        shown to match that server's own page."""
        release = self.release
        if release.tested:
            ir.async_delete_issue(self.hass, DOMAIN, self.release_issue_id)
            return
        ordered = sorted(TESTED_RELEASES, key=lambda v: tuple(int(part) for part in v.split(".")))
        ir.async_create_issue(
            self.hass, DOMAIN, self.release_issue_id, is_fixable=False, is_persistent=False,
            severity=ir.IssueSeverity.WARNING, translation_key="untested_release",
            translation_placeholders={"title": self.config_entry.title, "version": release.reported or "unknown",
                                      "oldest": ordered[0], "newest": ordered[-1]},
        )

    @property
    def alarm_settings(self) -> AlarmSettings | None:
        """Read current site units, whether the site runs simplealarms and its enable flags, with local threshold
        overrides."""
        settings = self._site_settings
        units = settings.get("units")
        if not self._alarm_status_available or units not in ("mg/dl", "mmol"):
            return None

        # The server runs simplealarms only when its enable list names it (lib/plugins/index.js isEnabled); a site
        # that sets no threshold and no ALARM_TYPES gets AR2 ("predict") alone (lib/settings.js prepareAlarmTypes).
        enable = settings.get("enable")
        if not isinstance(enable, list):
            return None
        plugin_enabled = "simplealarms" in enable

        enabled = {}
        site_flags = {}
        for key, field in _ALARM_FLAG_FIELDS.items():
            flag = settings.get(field)
            if not isinstance(flag, bool):
                return None
            site_flags[key] = flag
            enabled[key] = flag and plugin_enabled

        site_thresholds = self.site_alarm_thresholds_mgdl
        if len(site_thresholds) != len(ALARM_THRESHOLD_OPTIONS):
            return None
        thresholds = dict(site_thresholds)
        for key, option in ALARM_THRESHOLD_OPTIONS.items():
            if option in self.config_entry.options:
                value = finite_threshold_mgdl(self.config_entry.options[option])
                if value is None or value <= 0:
                    return None
                thresholds[key] = value

        if len(thresholds) != len(ALARM_THRESHOLD_OPTIONS) or not thresholds_ordered(thresholds):
            return None
        # treatmentnotify runs where enable names it (lib/settings.js enables it with careportal, pushover or
        # maker). Its includeBolusesOver is not served, so it comes from the options; None when not set. Releases
        # before it (14.1.0) count every bolus, as a floor of -inf does.
        floor = finite_threshold_mgdl(self.config_entry.options.get(CONF_TREATMENT_BOLUS_FLOOR))
        if not self.release.treatment_bolus_floor:
            floor = -inf
        return {"units": units, "thresholds_mgdl": thresholds, "enabled": enabled,
                "mgdl_per_mmol": self.release.mgdl_per_mmol, "site_flags": site_flags,
                "site_thresholds_mgdl": site_thresholds,
                "treatment_snooze": {"enabled": "treatmentnotify" in enable, "include_boluses_over": floor}}

    @property
    def site_units(self) -> str | None:
        units = self._site_settings.get("units")
        return units if isinstance(units, str) else None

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
    def thresholds_mgdl(self) -> dict[str, float]:
        """The site's alarm thresholds (BG_LOW, BG_TARGET_BOTTOM/TOP, BG_HIGH) in mg/dL.

        Nightscout reports them in mg/dL whatever the display unit; its defaults fill gaps.
        """
        raw = self._site_settings.get("thresholds")
        out = dict(DEFAULT_THRESHOLDS_MGDL)
        if isinstance(raw, dict):
            for key, field in _THRESHOLD_FIELDS.items():
                # Served values are used as served, including 0 (for example BG_LOW=0).
                value = finite_threshold_mgdl(raw.get(field))
                if value is not None:
                    out[key] = value
        return out

    async def _async_refresh_status(self) -> None:
        if monotonic() < self._status_refresh_due:
            return
        uses_api_secret = self.client.uses_api_secret
        try:
            self.status = await self.client.async_get_status()
        except (NightscoutAuthError, NightscoutConnectionError):
            # A failed status-only read must not invalidate healthy readings or chart bands.
            self.client.set_uses_api_secret(uses_api_secret)
            self._alarm_status_available = False
        else:
            self._alarm_status_available = True
            self.update_release_issue()
        finally:
            self._status_refresh_due = monotonic() + _STATUS_REFRESH_SECONDS

    async def _async_update_data(self) -> NightscoutData:
        try:
            data = await self.client.async_get_data()
        except NightscoutAuthError as err:
            raise ConfigEntryAuthFailed("Nightscout rejected the token or API secret") from err
        except NightscoutConnectionError as err:
            raise UpdateFailed(f"Could not read Nightscout: {err}") from err
        await self._async_refresh_status()
        return data
