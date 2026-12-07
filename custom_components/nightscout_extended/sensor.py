"""Sensors for Nightscout Extended."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfBloodGlucoseConcentration, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from homeassistant.util import dt as dt_util

from .alarm import (
    FRESHNESS_STATES,
    PAGE_ALARMS,
    evaluate_page_alarm,
    evaluate_simple_alarm,
    page_text,
    timeago_status,
    treatment_snooze_until,
)
from .api import NightscoutData
from .const import UNIT_MMOL
from .coordinator import NightscoutConfigEntry, NightscoutCoordinator
from .entity import device_info

MGDL = UnitOfBloodGlucoseConcentration.MILLIGRAMS_PER_DECILITER
MMOL = UnitOfBloodGlucoseConcentration.MILLIMOLE_PER_LITER

# Every trend name Nightscout's page labels (lib/plugins/direction.js dir2Char) -> HA state keys (snake_case).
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
    value_fn: Callable[[NightscoutData], Any]
    attrs_fn: Callable[[NightscoutData], dict[str, Any]] | None = None
    glucose: bool = False  # follows the site's mg/dL or mmol/L setting
    plugin: str | None = None  # created only where the site's enable list names this Nightscout plugin


def _forecast_attrs(data: NightscoutData) -> dict[str, Any]:
    return {
        "forecast": [
            {"time": p.time.isoformat(), "mgdl": round(p.mgdl)} for p in data.forecast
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


def _pill(key: str) -> Callable[[NightscoutData], Any]:
    def fn(data: NightscoutData) -> Any:
        pill = data.pills.get(key)
        return pill.value if pill else None
    return fn


def _pill_attrs(key: str) -> Callable[[NightscoutData], dict[str, Any] | None]:
    def fn(data: NightscoutData) -> dict[str, Any] | None:
        pill = data.pills.get(key)
        return dict(pill.attrs) if pill else None
    return fn


def _age(key: str, plugin: str) -> NightscoutSensorDescription:
    """A device age in whole hours, as the site's plugin computed it."""
    return NightscoutSensorDescription(
        key=key, translation_key=key, plugin=plugin,
        device_class=SensorDeviceClass.DURATION, native_unit_of_measurement=UnitOfTime.HOURS,
        suggested_unit_of_measurement=UnitOfTime.HOURS, suggested_display_precision=0,
        value_fn=_pill(key), attrs_fn=_pill_attrs(key),
    )


def _loop(key: str, plugin: str) -> NightscoutSensorDescription:
    return NightscoutSensorDescription(
        key=key, translation_key=key, plugin=plugin, value_fn=_pill(key), attrs_fn=_pill_attrs(key),
    )


# Device values from Nightscout's plugins (api.parse_device_pills), passed through as the server computed them.
DEVICE_SENSORS: tuple[NightscoutSensorDescription, ...] = (
    _age("cannula_age", "cage"),
    _age("sensor_age", "sage"),
    _age("insulin_age", "iage"),
    _age("pump_battery_age", "bage"),
    NightscoutSensorDescription(
        key="uploader_battery", translation_key="uploader_battery", plugin="upbat",
        device_class=SensorDeviceClass.BATTERY, native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_pill("uploader_battery"), attrs_fn=_pill_attrs("uploader_battery"),
    ),
    NightscoutSensorDescription(
        key="pump_reservoir", translation_key="pump_reservoir", plugin="pump",
        native_unit_of_measurement="U", state_class=SensorStateClass.MEASUREMENT,
        value_fn=_pill("pump_reservoir"), attrs_fn=_pill_attrs("pump_reservoir"),
    ),
    NightscoutSensorDescription(
        key="pump_battery", translation_key="pump_battery", plugin="pump",
        device_class=SensorDeviceClass.BATTERY, native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_pill("pump_battery"), attrs_fn=_pill_attrs("pump_battery"),
    ),
    NightscoutSensorDescription(
        key="pump_status", translation_key="pump_status", plugin="pump",
        value_fn=_pill("pump_status"), attrs_fn=_pill_attrs("pump_status"),
    ),
    _loop("openaps_status", "openaps"),
    _loop("loop_status", "loop"),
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
        # Nightscout's COB pill shows tenths of a gram (lib/plugins/cob.js updateVisualisation).
        suggested_display_precision=1,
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
    ),
    NightscoutSensorDescription(
        key="forecast_30",
        translation_key="forecast_30",
        glucose=True,
        device_class=SensorDeviceClass.BLOOD_GLUCOSE_CONCENTRATION,
        value_fn=_forecast(30),
        attrs_fn=_forecast_attrs,
    ),
    # The alarm the site's own page raises for the newest reading (alarm.evaluate_page_alarm), and what the page
    # prints instead of the number (LOW, HIGH, a CGM error code), as an entity of its own: the glucose sensor is
    # always the served number. Disabled until the user enables it, as Home Assistant does for optional entities.
    NightscoutSensorDescription(
        key="glucose_alarm",
        translation_key="glucose_alarm",
        device_class=SensorDeviceClass.ENUM,
        options=list(PAGE_ALARMS),
        entity_registry_enabled_default=False,
        value_fn=lambda d: None,  # computed by the entity: it needs the site's alarm settings and the clock
    ),
    # Nightscout's Time Ago status for the newest entry (alarm.timeago_status): current, or the stale-data alarm
    # the page raises. Disabled until the user enables it.
    NightscoutSensorDescription(
        key="glucose_freshness",
        translation_key="glucose_freshness",
        device_class=SensorDeviceClass.ENUM,
        options=list(FRESHNESS_STATES),
        entity_registry_enabled_default=False,
        value_fn=lambda d: None,  # computed by the entity: it needs the site's Time Ago limits and the clock
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NightscoutConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    # The server runs a plugin only when its enable list names it (lib/plugins/index.js isEnabled).
    enable = (coordinator.status.get("settings") or {}).get("enable")
    enabled = set(enable) if isinstance(enable, list) else set()
    devices = [d for d in DEVICE_SENSORS if d.plugin in enabled]
    async_add_entities(NightscoutSensor(coordinator, description) for description in (*SENSORS, *devices))


class NightscoutSensor(CoordinatorEntity[NightscoutCoordinator], SensorEntity):
    """One Nightscout value."""

    _attr_has_entity_name = True
    entity_description: NightscoutSensorDescription

    def __init__(self, coordinator: NightscoutCoordinator, description: NightscoutSensorDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._cancel_alarm_expiry: Callable[[], None] | None = None
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_{description.key}"
        if description.glucose:
            # Nightscout reports mg/dL; show the site's own unit, HA converts.
            self._attr_native_unit_of_measurement = MGDL
            self._attr_suggested_unit_of_measurement = MMOL if coordinator.units == UNIT_MMOL else MGDL
            self._attr_suggested_display_precision = 1 if coordinator.units == UNIT_MMOL else 0
        self._attr_device_info = device_info(coordinator)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._tracks_alarm:
            self.async_on_remove(self._async_cancel_alarm_expiry)
            self._async_schedule_alarm_expiry()

    @callback
    def _handle_coordinator_update(self) -> None:
        if self._tracks_alarm:
            self._async_schedule_alarm_expiry()
        super()._handle_coordinator_update()

    @property
    def _tracks_alarm(self) -> bool:
        """Whether this entity shows an alarm that ends on its own and must be rewritten when it does."""
        return self.entity_description.key in ("glucose", "glucose_alarm", "glucose_freshness")

    def _simple_alarm(self, settings: dict[str, Any] | None) -> tuple[str | None, datetime | None]:
        if not self.available:
            return None, None
        data = self.coordinator.data
        if (data.alarm_glucose, data.alarm_glucose_time) != (data.glucose, data.glucose_time):
            return None, None
        return evaluate_simple_alarm(
            data.alarm_glucose, data.alarm_glucose_time, settings, dt_util.utcnow(),
        )

    def _page_alarm(self, settings: dict[str, Any] | None) -> tuple[str | None, datetime | None]:
        """The alarm the site's own page raises for the newest reading (alarm.evaluate_page_alarm)."""
        return self._page_alarm_snoozed(settings)[:2]

    def _page_alarm_snoozed(
        self, settings: dict[str, Any] | None,
    ) -> tuple[str | None, datetime | None, datetime | None]:
        """The page's alarm, until when, and until when a recent treatment snoozes an alarm (else None)."""
        if not self.available:
            return None, None, None
        data = self.coordinator.data
        now = dt_util.utcnow()
        snooze = treatment_snooze_until(data.treatments, data.mbg_time, settings and settings["treatment_snooze"], now)
        args = (self._simple_alarm(settings), data.forecast_alarm_level, data.forecast_alarm_event,
                data.alarm_glucose, data.alarm_glucose_time, settings, now)
        alarm, until = evaluate_page_alarm(*args, snooze)
        snoozed = snooze if snooze is not None and evaluate_page_alarm(*args)[0] not in (None, "none") else None
        return alarm, until, snoozed

    def _freshness(self) -> tuple[str | None, datetime | None]:
        """Nightscout's Time Ago status for the newest entry and when it next changes (alarm.timeago_status)."""
        if not self.available:
            return None, None
        return timeago_status(self.coordinator.data.alarm_glucose_time, self.coordinator.timeago_minutes,
                              dt_util.utcnow())

    @callback
    def _async_cancel_alarm_expiry(self) -> None:
        cancel = self._cancel_alarm_expiry
        self._cancel_alarm_expiry = None
        if cancel is not None:
            cancel()

    @callback
    def _async_schedule_alarm_expiry(self) -> None:
        self._async_cancel_alarm_expiry()
        settings = self.coordinator.alarm_settings
        now = dt_util.utcnow()
        changes = ((self._freshness(),) if self.entity_description.key == "glucose_freshness"
                   else (self._simple_alarm(settings), self._page_alarm(settings)))
        expiries = [when for _, when in changes if when is not None and when > now]
        if not expiries:
            return
        expiry = min(expiries)

        @callback
        def expire(_when: datetime) -> None:
            if self._cancel_alarm_expiry is not cancel:
                return
            self._cancel_alarm_expiry = None
            self.async_write_ha_state()
            # The next change: freshness goes from warn to urgent, a snooze ends before its alarm does.
            self._async_schedule_alarm_expiry()

        cancel = async_track_point_in_utc_time(self.hass, expire, expiry)
        self._cancel_alarm_expiry = cancel

    @property
    def native_value(self) -> float | int | str | datetime | None:
        if self.entity_description.key == "glucose_alarm":
            return self._page_alarm(self.coordinator.alarm_settings)[0]
        if self.entity_description.key == "glucose_freshness":
            return self._freshness()[0]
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
            native_mgdl = self.entity_description.value_fn(data)
            if (
                isinstance(native_mgdl, (int, float))
                and not isinstance(native_mgdl, bool)
                and isfinite(native_mgdl)
            ):
                attrs = {**(attrs or {}), "native_mgdl": native_mgdl}
        if self.entity_description.key == "glucose":
            # For the bundled card: colour the reading by the site's own alarm levels.
            attrs = {**(attrs or {}), "thresholds_mgdl": self.coordinator.thresholds_mgdl}
            if data.glucose_time is not None:
                attrs["source_time"] = data.glucose_time.isoformat()
            settings = self.coordinator.alarm_settings
            alarm, expiry = self._simple_alarm(settings)
            attrs["simple_alarm"] = alarm
            attrs["simple_alarm_until"] = expiry.isoformat() if expiry is not None else None
            # What the site's page raises: simplealarms and AR2 together, as the card's badge shows it.
            page_alarm, page_until, snoozed = self._page_alarm_snoozed(settings)
            attrs["site_alarm"] = page_alarm
            attrs["site_alarm_until"] = page_until.isoformat() if page_until is not None else None
            # A recent treatment snoozes the alarm (treatmentnotify.js): until when, else None.
            attrs["site_alarm_snoozed_until"] = snoozed.isoformat() if snoozed is not None else None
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
            # For the card: how the connected release's page converts mmol/L and shows insulin (release.py).
            release = self.coordinator.release
            attrs["site_mgdl_per_mmol"] = release.mgdl_per_mmol
            attrs["site_insulin_display"] = release.insulin_display
            # Whether the parity suite has run the integration against exactly this release (release.py).
            attrs["site_release"] = release.reported
            attrs["site_release_tested"] = release.tested
            if data.cgm_error_code is not None:
                attrs["cgm_error_code"] = data.cgm_error_code
            if (timeago := self.coordinator.timeago_minutes) is not None:
                attrs["timeago_warn_minutes"] = timeago["warn"]
                attrs["timeago_urgent_minutes"] = timeago["urgent"]
        if self.entity_description.key == "glucose_alarm":
            alarm, until, snoozed = self._page_alarm_snoozed(self.coordinator.alarm_settings)
            attrs = {"until": until.isoformat() if until is not None and alarm != "none" else None,
                     "snoozed_until": snoozed.isoformat() if snoozed is not None else None,
                     # What the page prints instead of the number: LOW, HIGH, a CGM error code ("" for 9).
                     "page_text": page_text(data.alarm_glucose) if self.available else None}
        if self.entity_description.key == "glucose_freshness":
            status, change = self._freshness()
            timeago = self.coordinator.timeago_minutes or {}
            reading = data.alarm_glucose_time if self.available else None
            attrs = {"warn_minutes": timeago.get("warn"), "urgent_minutes": timeago.get("urgent"),
                     "source_time": reading.isoformat() if reading is not None else None,
                     "next_change": change.isoformat() if change is not None else None}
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
            attrs["site_mgdl_per_mmol"] = self.coordinator.release.mgdl_per_mmol
        return attrs
