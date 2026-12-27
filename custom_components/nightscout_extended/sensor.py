"""Sensors for Nightscout Extended."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfBloodGlucoseConcentration, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_point_in_utc_time

from homeassistant.util import dt as dt_util

from .alarm import evaluate_simple_alarm
from .age import AGE_SIGNALS, AgeSignal
from .api import NightscoutData
from .const import UNIT_MMOL
from .coordinator import AlarmSettings, NightscoutConfigEntry, NightscoutCoordinator
from .entity import NightscoutEntity

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

# The coordinator fetches data shared by the read-only sensors.
PARALLEL_UPDATES = 0

MGDL = UnitOfBloodGlucoseConcentration.MILLIGRAMS_PER_DECILITER
MMOL = UnitOfBloodGlucoseConcentration.MILLIMOLE_PER_LITER

# Nightscout's trend names (direction plugin) -> HA state keys, which must be snake_case.
DIRECTIONS = {
    "TripleUp": "triple_up",
    "DoubleUp": "double_up",
    "SingleUp": "single_up",
    "FortyFiveUp": "forty_five_up",
    "Flat": "flat",
    "FortyFiveDown": "forty_five_down",
    "SingleDown": "single_down",
    "DoubleDown": "double_down",
    "TripleDown": "triple_down",
    "NOT COMPUTABLE": "not_computable",
    "RATE OUT OF RANGE": "rate_out_of_range",
    "NONE": "none",
}


@dataclass(frozen=True, kw_only=True)
class NightscoutSensorDescription(SensorEntityDescription):
    value_fn: Callable[[NightscoutData], float | int | str | datetime | None]
    attrs_fn: Callable[[NightscoutData], dict[str, Any]] | None = None
    glucose: bool = False  # follows the site's mg/dL or mmol/L setting
    available_fn: Callable[[NightscoutData], bool] | None = None
    forecast_minutes: int | None = None


def _forecast_attrs(data: NightscoutData) -> dict[str, Any]:
    return {
        "forecast": [
            {"time": p.time.isoformat(), "mgdl": p.mgdl} for p in data.forecast
        ],
        "model": "AR2",
    }


def _last(attr: str) -> Callable[[NightscoutData], float | None]:
    def fn(data: NightscoutData) -> float | None:
        t = data.last_treatment(attr, dt_util.utcnow())
        return getattr(t, attr) if t else None
    return fn


def _last_attrs(attr: str) -> Callable[[NightscoutData], dict[str, Any]]:
    def fn(data: NightscoutData) -> dict[str, Any]:
        t = data.last_treatment(attr, dt_util.utcnow())
        if t is None:
            return {"time": None}
        return {"time": t.time.isoformat(), "event_type": t.event_type, "notes": t.notes}
    return fn


def _forecast(minutes: int) -> Callable[[NightscoutData], float | None]:
    def fn(data: NightscoutData) -> float | None:
        point = data.forecast_at(minutes)
        return point.mgdl if point else None
    return fn


def _age_description(signal: AgeSignal) -> NightscoutSensorDescription:
    def hours(data: NightscoutData) -> int | None:
        marker = (data.age_markers or {}).get(signal.plugin)
        return marker.hours if marker is not None else None

    def attributes(data: NightscoutData) -> dict[str, Any]:
        marker = (data.age_markers or {}).get(signal.plugin)
        if marker is None:
            return {}
        attrs = {"source_time": marker.time.isoformat(), "source_plugin": signal.plugin}
        if marker.event_type is not None:
            attrs["event_type"] = marker.event_type
        return attrs

    return NightscoutSensorDescription(
        key=signal.key,
        translation_key=signal.key,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        value_fn=hours,
        attrs_fn=attributes,
        available_fn=lambda data: data.age_markers is not None,
    )


SENSORS: tuple[NightscoutSensorDescription, ...] = (
    NightscoutSensorDescription(
        key="glucose",
        translation_key="glucose",
        glucose=True,
        device_class=SensorDeviceClass.BLOOD_GLUCOSE_CONCENTRATION,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.glucose,
        attrs_fn=lambda d: {"direction": d.direction, "delta": d.delta},
    ),
    NightscoutSensorDescription(
        key="glucose_delta",
        translation_key="glucose_delta",
        glucose=True,
        device_class=SensorDeviceClass.BLOOD_GLUCOSE_CONCENTRATION,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.delta,
    ),
    NightscoutSensorDescription(
        key="glucose_trend",
        translation_key="glucose_trend",
        device_class=SensorDeviceClass.ENUM,
        options=list(DIRECTIONS.values()),
        value_fn=lambda d: DIRECTIONS.get(d.direction or ""),
    ),
    NightscoutSensorDescription(
        key="last_reading",
        translation_key="last_reading",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: d.glucose_time,
    ),
    NightscoutSensorDescription(
        key="iob",
        translation_key="iob",
        native_unit_of_measurement="U",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda d: d.iob,
        attrs_fn=lambda d: {"source": d.iob_source},
    ),
    NightscoutSensorDescription(
        key="cob",
        translation_key="cob",
        native_unit_of_measurement="g",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: d.cob,
        attrs_fn=lambda d: {"source": d.cob_source},
    ),
    NightscoutSensorDescription(
        key="last_carbs",
        translation_key="last_carbs",
        native_unit_of_measurement="g",
        suggested_display_precision=0,
        value_fn=_last("carbs"),
        attrs_fn=_last_attrs("carbs"),
    ),
    NightscoutSensorDescription(
        key="last_insulin",
        translation_key="last_insulin",
        native_unit_of_measurement="U",
        suggested_display_precision=2,
        value_fn=_last("insulin"),
        attrs_fn=_last_attrs("insulin"),
    ),
    NightscoutSensorDescription(
        key="basal",
        translation_key="basal",
        native_unit_of_measurement="U/h",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
        value_fn=lambda d: d.basal,
    ),
    NightscoutSensorDescription(
        key="forecast_15",
        translation_key="forecast_15",
        glucose=True,
        device_class=SensorDeviceClass.BLOOD_GLUCOSE_CONCENTRATION,
        value_fn=_forecast(15),
        forecast_minutes=15,
    ),
    NightscoutSensorDescription(
        key="forecast_30",
        translation_key="forecast_30",
        glucose=True,
        device_class=SensorDeviceClass.BLOOD_GLUCOSE_CONCENTRATION,
        value_fn=_forecast(30),
        forecast_minutes=30,
        attrs_fn=_forecast_attrs,
    ),
    *(_age_description(signal) for signal in AGE_SIGNALS),
)


def _reservoir_attributes(data: NightscoutData) -> dict[str, Any]:
    reading = data.reservoir
    if reading is None:
        return {}
    attrs = {}
    if reading.source_time is not None:
        attrs["source_time"] = reading.source_time.isoformat()
    if reading.uploader is not None:
        attrs["uploader"] = reading.uploader
    return attrs


_RESERVOIR_SENSOR = NightscoutSensorDescription(
    key="insulin_remaining",
    translation_key="insulin_remaining",
    native_unit_of_measurement="U",
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda data: data.reservoir.units if data.reservoir is not None else None,
    attrs_fn=_reservoir_attributes,
    available_fn=lambda data: data.reservoir is not None,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NightscoutConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(NightscoutSensor(coordinator, description) for description in (*SENSORS, _RESERVOIR_SENSOR))


class NightscoutSensor(NightscoutEntity, SensorEntity):
    """One Nightscout value."""

    _unrecorded_attributes = frozenset({"uploader"})
    entity_description: NightscoutSensorDescription

    def __init__(self, coordinator: NightscoutCoordinator, description: NightscoutSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self._cancel_alarm_expiry: Callable[[], None] | None = None
        if description.glucose:
            # Nightscout reports mg/dL; show the site's own unit, HA converts.
            self._attr_native_unit_of_measurement = MGDL
            self._attr_suggested_unit_of_measurement = MMOL if coordinator.units == UNIT_MMOL else MGDL
            self._attr_suggested_display_precision = 1 if coordinator.units == UNIT_MMOL else 0

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.entity_description.key == "glucose":
            self.async_on_remove(self._async_cancel_alarm_expiry)
            self._async_schedule_alarm_expiry()

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.entity_description.key == "glucose":
            self._async_schedule_alarm_expiry()
        super()._handle_coordinator_update()

    def _simple_alarm(self, settings: AlarmSettings | None) -> tuple[str | None, datetime | None]:
        if not self.available:
            return None, None
        data = self.coordinator.data
        if (data.alarm_glucose, data.alarm_glucose_time) != (data.glucose, data.glucose_time):
            return None, None
        return evaluate_simple_alarm(
            data.alarm_glucose,
            data.alarm_glucose_time,
            dict(settings) if settings is not None else None,
            dt_util.utcnow(),
        )

    @callback
    def _async_cancel_alarm_expiry(self) -> None:
        cancel = self._cancel_alarm_expiry
        self._cancel_alarm_expiry = None
        if cancel is not None:
            cancel()

    @callback
    def _async_schedule_alarm_expiry(self) -> None:
        self._async_cancel_alarm_expiry()
        _, expiry = self._simple_alarm(self.coordinator.alarm_settings)
        if expiry is None:
            return

        @callback
        def expire(_when: datetime) -> None:
            if self._cancel_alarm_expiry is not cancel:
                return
            self._cancel_alarm_expiry = None
            self.async_write_ha_state()

        cancel = async_track_point_in_utc_time(self.hass, expire, expiry)
        self._cancel_alarm_expiry = cancel

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        check = self.entity_description.available_fn
        if check is not None:
            return check(self.coordinator.data)
        key = self.entity_description.key
        if key in ("last_carbs", "last_insulin"):
            return self.coordinator.treatments_available
        if key in ("glucose", "last_reading", "glucose_trend", "glucose_delta"):
            return self.coordinator.glucose_available
        return self.coordinator.calculations_available

    def _forecast_expired(self, minutes: int) -> bool:
        deadline = self.coordinator.forecast_deadline(minutes)
        return deadline is None or dt_util.utcnow() >= deadline

    @property
    def native_value(self) -> float | int | str | datetime | None:
        if (minutes := self.entity_description.forecast_minutes) is not None and self._forecast_expired(minutes):
            return None
        value = self.entity_description.value_fn(self.coordinator.data)
        if isinstance(value, float) and value.is_integer():
            return int(value)  # Nightscout's mg/dL values are whole numbers; avoid "155.0"
        return value

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        data = self.coordinator.data
        attrs = (
            self.entity_description.attrs_fn(data)
            if self.entity_description.attrs_fn
            else None
        )
        if self.entity_description.glucose:
            native_mgdl = self.native_value
            if (
                isinstance(native_mgdl, (int, float))
                and not isinstance(native_mgdl, bool)
                and isfinite(native_mgdl)
            ):
                attrs = {**(attrs or {}), "native_mgdl": native_mgdl}
        if (minutes := self.entity_description.forecast_minutes) is not None:
            point = data.forecast_at(minutes)
            source = data.forecast_source_time
            if attrs is not None and "forecast" in attrs:
                deadline = self.coordinator.forecast_deadline(minutes)
                if deadline is not None and dt_util.utcnow() >= deadline:
                    attrs = {**attrs, "forecast": []}
            attrs = {
                **(attrs or {}),
                "source_time": source.isoformat() if source else None,
                "forecast_time": point.time.isoformat() if point else None,
            }
        if self.entity_description.key == "glucose":
            # For the bundled card: colour the reading by the site's own alarm levels.
            attrs = dict(attrs or {})
            thresholds = self.coordinator.thresholds_mgdl
            if thresholds is None:
                attrs["thresholds_status"] = "thresholds_invalid"
            else:
                attrs["thresholds_mgdl"] = thresholds
            if data.glucose_time is not None:
                attrs["source_time"] = data.glucose_time.isoformat()
            settings = self.coordinator.alarm_settings
            alarm, expiry = self._simple_alarm(settings)
            attrs["simple_alarm"] = alarm
            attrs["simple_alarm_until"] = expiry.isoformat() if expiry is not None else None
            attrs["alarm_thresholds_mgdl"] = settings["thresholds_mgdl"] if settings is not None else None
            # For the card's default colour mode: Nightscout's display theme, passed through unchanged.
            site_settings = self.coordinator.status.get("settings")
            theme = site_settings.get("theme") if isinstance(site_settings, dict) else None
            if isinstance(theme, str):
                attrs["site_theme"] = theme
            # For the card's text and freshness: the site's display unit, a newest raw CGM error code, and
            # Nightscout's Time Ago limits (None for a disabled limit).
            if (units := self.coordinator.site_units) is not None:
                attrs["site_units"] = units
            if data.cgm_error_code is not None:
                attrs["cgm_error_code"] = data.cgm_error_code
            if (revision := self.coordinator.history.revision) is not None:
                attrs["sgv_history_revision"] = revision
            if (freshness := self.coordinator.timeago(data.glucose_time, dt_util.utcnow())) is not None:
                attrs["timeago"] = freshness
            if (timeago := self.coordinator.timeago_minutes) is not None:
                attrs["timeago_warn_minutes"] = timeago["warn"]
                attrs["timeago_urgent_minutes"] = timeago["urgent"]
        if self.entity_description.key == "glucose_delta":
            # Nightscout's own change text and the means it is computed from (bgnow.js calcDelta).
            attrs = {
                **(attrs or {}),
                "site_display": data.delta_display,
                "recent_mean_mgdl": data.delta_recent_mean,
                "previous_mean_mgdl": data.delta_previous_mean,
            }
            if (units := self.coordinator.site_units) is not None:
                attrs["site_units"] = units
        return attrs
