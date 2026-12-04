"""Polls Nightscout."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from itertools import pairwise
from math import floor, isfinite
import re
from time import monotonic
from typing import Literal, TypedDict

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .age import AGE_EVENT_TYPES
from .api import (
    NightscoutAuthError,
    NightscoutClient,
    NightscoutConnectionError,
    NightscoutData,
    ReservoirReading,
    _apply_v3_glucose,
)
from .sgv_history import SGVHistory
from .const import (
    CONF_RESERVOIR_UPLOADER,
    ALARM_THRESHOLD_OPTIONS,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_THRESHOLDS_MGDL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)
_STATUS_REFRESH_SECONDS = 300
_READ_ERRORS = (NightscoutAuthError, NightscoutConnectionError)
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



def reservoir_binding_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, str]]:
    """Keep the one-time uploader selection private and tied to the config entry."""
    return Store(hass, 1, f"{DOMAIN}.reservoir.{entry_id}", private=True, atomic_writes=True)


class NightscoutCoordinator(DataUpdateCoordinator[NightscoutData]):
    """Refresh the calculated values, treatments and SGV sources for one site."""

    config_entry: NightscoutConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: NightscoutConfigEntry, client: NightscoutClient,
        units: str, history: SGVHistory,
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
        self.history = history
        self._poll_lock = asyncio.Lock()
        self.calculations_available = False
        self.glucose_available = False
        self.treatments_available = False
        self._failed_groups: set[str] = set()
        self._cancel_freshness: Callable[[], None] | None = None
        self.units = units
        self.status: dict = {}
        self._reservoir_binding = reservoir_binding_store(hass, entry.entry_id)
        self._reservoir_uploader: str | None = None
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
    def alarm_settings(self) -> AlarmSettings | None:
        """Read current site units and enable flags, with local threshold overrides."""
        settings = self._site_settings
        units = settings.get("units")
        if not self._alarm_status_available or units not in ("mg/dl", "mmol"):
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
        finally:
            self._status_refresh_due = monotonic() + _STATUS_REFRESH_SECONDS

    def _timeago_deadlines(self, when: datetime | None) -> dict[str, datetime]:
        limits = self.timeago_minutes
        if when is None or limits is None:
            return {}
        deadlines = {}
        for level, minutes in limits.items():
            if minutes is None:
                continue
            try:
                # The stock comparison is strict and operates on whole milliseconds.
                deadlines[level] = when + timedelta(milliseconds=floor(minutes * 60_000) + 1)
            except OverflowError:
                continue
        return deadlines

    def timeago(self, when: datetime | None, now: datetime) -> str | None:
        """Report the stock display freshness, urgent before warn."""
        if self.timeago_minutes is None:
            return None
        deadlines = self._timeago_deadlines(when)
        for level in ("urgent", "warn"):
            if level in deadlines and now >= deadlines[level]:
                return level
        return "current"

    def forecast_deadline(self, minutes: int) -> datetime | None:
        data = self.data
        if data is None or (point := data.forecast_at(minutes)) is None:
            return None
        deadlines = self._timeago_deadlines(data.forecast_source_time)
        return min((point.time, *deadlines.values()))

    @callback
    def _schedule_freshness(self) -> None:
        if self._cancel_freshness is not None:
            self._cancel_freshness()
            self._cancel_freshness = None
        if self.data is None:
            return
        now = dt_util.utcnow()
        deadlines = [*self._timeago_deadlines(self.data.glucose_time).values()]
        deadlines.extend(
            deadline for horizon in (15, 30)
            if (deadline := self.forecast_deadline(horizon)) is not None
        )
        next_deadline = min((deadline for deadline in deadlines if deadline > now), default=None)
        if next_deadline is not None:
            self._cancel_freshness = async_track_point_in_utc_time(
                self.hass, self._freshness_changed, next_deadline,
            )

    @callback
    def _freshness_changed(self, _when: datetime) -> None:
        self._cancel_freshness = None
        self.async_update_listeners()

    @callback
    def async_update_listeners(self) -> None:
        self._schedule_freshness()
        super().async_update_listeners()

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        async with self._poll_lock:
            if self._cancel_freshness is not None:
                self._cancel_freshness()
                self._cancel_freshness = None

    async def _async_update_data(self) -> NightscoutData:
        async with self._poll_lock:
            return await self._async_poll()

    async def _async_poll(self) -> NightscoutData:
        now = dt_util.utcnow()
        properties, treatments, history, age_markers = await asyncio.gather(
            self.client.async_get_data(calculated_only=True),
            self.client.async_get_treatments(now - timedelta(hours=48), now + timedelta(days=62)),
            self.history.async_refresh(now),
            self.client.async_get_age_markers(AGE_EVENT_TYPES, now),
            return_exceptions=True,
        )
        failed_groups: set[str] = set()
        for name, result in (
            ("calculated values", properties), ("treatments", treatments), ("SGV history", history),
            ("age markers", age_markers),
        ):
            if not isinstance(result, BaseException):
                continue
            if not isinstance(result, _READ_ERRORS):
                raise result
            failed_groups.add(name)
            if (
                isinstance(result, NightscoutAuthError)
                and name != "age markers"
                and (name != "SGV history" or self.client.uses_v3)
                and (
                    result.status != 403
                    or self.config_entry.state is ConfigEntryState.SETUP_IN_PROGRESS
                )
            ):
                raise ConfigEntryAuthFailed("Nightscout rejected the token or API secret") from result

        for name in failed_groups - self._failed_groups:
            _LOGGER.warning("Nightscout %s could not be refreshed", name)
        self._failed_groups = failed_groups
        if len(failed_groups) == 4:
            raise UpdateFailed("No Nightscout data source responded successfully")

        self.calculations_available = isinstance(properties, NightscoutData)
        self.treatments_available = isinstance(treatments, list)
        raw_available = not isinstance(history, BaseException)
        self.glucose_available = raw_available if self.client.uses_v3 else self.calculations_available

        data = properties if isinstance(properties, NightscoutData) else NightscoutData()
        if self.client.uses_v3:
            sample = (
                self.history.select_current(now, data.glucose_time, data.glucose)
                if raw_available
                else None
            )
            _apply_v3_glucose(data, sample)

        if isinstance(treatments, list):
            data.treatments = treatments
        elif self.data is not None:
            # Retain the previous successful range for the calendar's independent fallback.
            data.treatments = self.data.treatments
        await self._async_refresh_status()
        data.age_markers = age_markers if isinstance(age_markers, dict) else None
        try:
            data.reservoir = await self._async_get_reservoir(now)
        except (NightscoutAuthError, NightscoutConnectionError, HomeAssistantError, OSError):
            # A device-status permission, response or storage failure is local to the reservoir.
            data.reservoir = None
        return data

    async def _async_get_reservoir(self, poll_time: datetime) -> ReservoirReading | None:
        explicit = self.config_entry.options.get(CONF_RESERVOIR_UPLOADER)
        if explicit:
            return await self.client.async_get_reservoir(poll_time, explicit)

        if self._reservoir_uploader is None:
            saved = await self._reservoir_binding.async_load()
            if saved is not None:
                device = saved.get("device") if isinstance(saved, dict) else None
                if not isinstance(device, str) or not device.strip():
                    return None
                self._reservoir_uploader = device

        reading = await self.client.async_get_reservoir(poll_time, self._reservoir_uploader)
        if reading is None or self._reservoir_uploader is not None:
            return reading
        if self.hass.is_stopping:
            return None

        # Store handles certain write errors internally. Read back a new Store
        # instance so an in-memory pending write cannot enable automatic selection.
        binding = {"device": reading.uploader}
        await self._reservoir_binding.async_save(binding)
        if await reservoir_binding_store(self.hass, self.config_entry.entry_id).async_load() != binding:
            return None
        self._reservoir_uploader = reading.uploader
        return reading
