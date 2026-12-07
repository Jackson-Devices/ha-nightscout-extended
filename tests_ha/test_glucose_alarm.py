"""Exercise the Nightscout alarm on the live HA glucose entity."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from homeassistant.const import CONF_URL, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import async_get_platforms
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.nightscout_extended.api import PROPERTIES, parse_properties
from custom_components.nightscout_extended.const import CONF_SCAN_INTERVAL, CONF_TREATMENT_BOLUS_FLOOR, DOMAIN
from custom_components.nightscout_extended import sensor

# The glucose alarm and freshness sensors start disabled (entity_registry_enabled_default=False); these tests
# exercise them, so every entity is enabled here as a user would enable them.
pytestmark = pytest.mark.usefixtures("entity_registry_enabled_by_default")

URL = "https://ns.example.com"
GLUCOSE = "sensor.ns_glucose"
ALARM = "sensor.ns_glucose_alarm"
BASE = datetime(2026, 1, 1, 12, tzinfo=UTC)
SITE_THRESHOLDS = {"bgLow": 55, "bgTargetBottom": 80, "bgTargetTop": 180, "bgHigh": 250}
SITE_ALARMS = {"alarmUrgentLow": True, "alarmLow": True, "alarmHigh": True, "alarmUrgentHigh": True}
# A site with thresholds set runs simplealarms (lib/settings.js prepareAlarmTypes); its status lists it in enable.
SITE_ENABLE = ["careportal", "simplealarms", "bgnow", "delta", "direction", "timeago"]


def _row(mgdl, seconds=0):
    source = BASE + timedelta(seconds=seconds)
    return {"mgdl": mgdl, "mills": int(source.timestamp() * 1000)}


def _properties(mgdl, seconds=0, *, raw=None):
    reading = _row(mgdl, seconds)
    return {
        "bgnow": {
            "last": mgdl,
            "mills": reading["mills"],
            "sgvs": [reading] if raw is None else raw,
        },
        "delta": {"mgdl": 12},
        "direction": {"value": "FortyFiveUp"},
    }


async def _setup(
    hass: HomeAssistant, aioclient_mock, props, *, units="mg/dl", site_alarms=None, enable=None,
    treatments=(), entries=(), options=None, version="15.0.6",
):
    status = {
        "version": version,
        "settings": {
            "units": units,
            "thresholds": SITE_THRESHOLDS,
            "enable": SITE_ENABLE if enable is None else enable,
            **(SITE_ALARMS if site_alarms is None else site_alarms),
        },
    }
    aioclient_mock.get(f"{URL}/api/v1/status.json", json=status)
    aioclient_mock.get(f"{URL}/api/v2/properties/bgnow", json=props)
    aioclient_mock.get(f"{URL}/api/v2/properties/{PROPERTIES}", json=props)
    aioclient_mock.get(f"{URL}/api/v1/treatments.json", json=list(treatments))
    aioclient_mock.get(f"{URL}/api/v1/entries.json", json=entries if isinstance(entries, dict) else list(entries))

    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=URL, title="NS",
        data={CONF_URL: URL}, options={CONF_SCAN_INTERVAL: 3600, **(options or {})},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.parametrize(
    ("units", "reading", "disabled", "expected"),
    [
        ("mg/dl", 401, None, "urgent_high"),
        ("mg/dl", 250, None, "high"),
        ("mg/dl", 180, None, "none"),
        ("mg/dl", 55, None, "low"),
        ("mg/dl", 54, None, "urgent_low"),
        ("mg/dl", 80, None, "none"),
        ("mg/dl", 401, "alarmUrgentHigh", "high"),
        ("mg/dl", 54, "alarmUrgentLow", "low"),
        ("mmol", 181, None, "none"),
        ("mmol", 182, None, "high"),
    ],
)
async def test_simple_alarm_uses_stock_rules(hass, aioclient_mock, freezer, units, reading, disabled, expected):
    freezer.move_to(BASE)
    flags = {**SITE_ALARMS, **({disabled: False} if disabled else {})}
    entry = await _setup(hass, aioclient_mock, _properties(reading), units=units, site_alarms=flags)

    state = hass.states.get(GLUCOSE)
    assert state.attributes["simple_alarm"] == expected
    assert state.attributes["simple_alarm_until"] == "2026-01-01T12:10:00+00:00"
    assert state.attributes["native_mgdl"] == reading
    assert state.attributes["source_time"] == BASE.isoformat()
    assert state.attributes["delta"] == 12
    assert state.attributes["direction"] == "FortyFiveUp"
    assert state.attributes["thresholds_mgdl"] == state.attributes["alarm_thresholds_mgdl"] == {
        "urgent_low": 55, "low": 80, "high": 180, "urgent_high": 250,
    }
    if units == "mg/dl":
        assert state.state == str(reading)
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("reading", [40, 54, 55, 79, 181, 250, 251, 401])
@pytest.mark.parametrize("enable", [
    # A stock site with no threshold and no ALARM_TYPES set: AR2 only (lib/settings.js prepareAlarmTypes).
    ["careportal", "iob", "cob", "ar2", "basal", "treatmentnotify", "bgnow", "delta", "direction", "timeago"],
    [],
    ["simplealarm", "simple", "simplealarms "],
])
async def test_no_threshold_alarm_where_the_site_does_not_run_simplealarms(
    hass, aioclient_mock, freezer, reading, enable,
):
    """Stock runs a server plugin only when the enable list names it exactly (lib/plugins/index.js isEnabled)."""
    freezer.move_to(BASE)
    entry = await _setup(hass, aioclient_mock, _properties(reading), enable=enable)

    state = hass.states.get(GLUCOSE)
    assert state.attributes["simple_alarm"] == "none"
    assert state.attributes["simple_alarm_until"] == "2026-01-01T12:10:00+00:00"
    assert await hass.config_entries.async_unload(entry.entry_id)


AR2_SITE = [*SITE_ENABLE, "ar2"]


@pytest.mark.parametrize(
    ("reading", "ar2", "enable", "flags", "elapsed_ms", "simple", "site"),
    [
        # AR2's urgent request beats simplealarms' warning (lib/notifications.js findHighestAlarm).
        (56, {"level": 2, "eventName": "low"}, AR2_SITE, None, 0, "low", "urgent_low"),
        (249, {"level": 2, "eventName": "high"}, AR2_SITE, None, 0, "high", "urgent_high"),
        # Same level: AR2 comes first in the server's plugin order, so its side wins.
        (60, {"level": 1, "eventName": ""}, AR2_SITE, None, 0, "low", "warning"),
        (54, {"level": 2, "eventName": ""}, AR2_SITE, None, 0, "urgent_low", "urgent"),
        # simplealarms' urgent request beats AR2's warning.
        (54, {"level": 1, "eventName": "low"}, AR2_SITE, None, 0, "urgent_low", "urgent_low"),
        # A site that runs AR2 alone (no thresholds set): only the forecast alarm.
        (120, {"level": 1, "eventName": ""}, ["ar2", "bgnow", "delta"], None, 0, "none", "warning"),
        (120, None, ["ar2", "bgnow", "delta"], None, 0, "none", "none"),
        # The page shows an urgent alarm only if its switch covers the reading: from the target bottom up for a
        # high, up to the target top for a low (lib/client/index.js isAlarmForHigh, isAlarmForLow).
        (120, {"level": 2, "eventName": ""}, AR2_SITE,
         {**SITE_ALARMS, "alarmUrgentHigh": False}, 0, "none", "urgent"),
        (120, {"level": 2, "eventName": ""}, AR2_SITE,
         {**SITE_ALARMS, "alarmUrgentHigh": False, "alarmUrgentLow": False}, 0, "none", "none"),
        (70, {"level": 2, "eventName": "low"}, AR2_SITE,
         {**SITE_ALARMS, "alarmUrgentLow": False}, 0, "low", "none"),
        (200, {"level": 1, "eventName": "high"}, AR2_SITE, {**SITE_ALARMS, "alarmHigh": False}, 0, "none", "none"),
        # AR2 raises nothing once the last SGV is more than 10 minutes old (lib/plugins/ar2.js checkNotifications).
        (120, {"level": 1, "eventName": ""}, ["ar2"], None, 600_000, None, "warning"),
        (120, {"level": 1, "eventName": ""}, ["ar2"], None, 600_001, None, "none"),
        # Levels the plugin does not raise, and unreadable ones, are no request.
        (120, {"level": 0}, ["ar2"], None, 0, "none", "none"),
        (120, {"level": True}, ["ar2"], None, 0, "none", "none"),
        (120, {"level": "2"}, ["ar2"], None, 0, "none", "none"),
    ],
)
async def test_site_alarm_is_the_alarm_the_page_raises(
    hass, aioclient_mock, freezer, reading, ar2, enable, flags, elapsed_ms, simple, site,
):
    freezer.move_to(BASE + timedelta(milliseconds=elapsed_ms))
    props = _properties(reading)
    if ar2 is not None:
        props["ar2"] = ar2
    entry = await _setup(hass, aioclient_mock, props, enable=enable, site_alarms=flags)

    state = hass.states.get(GLUCOSE)
    assert state.attributes["simple_alarm"] == simple
    assert state.attributes["site_alarm"] == site
    # The glucose alarm entity carries the same alarm as its state; the glucose sensor stays numeric.
    assert state.state == str(reading)
    alarm = hass.states.get(ALARM)
    assert alarm.state == site
    assert alarm.attributes["until"] == (state.attributes["site_alarm_until"] if site != "none" else None)
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("enable", [None, "simplealarms", {"simplealarms": True}])
async def test_unreadable_enable_list_suppresses_the_threshold_alarm(hass, aioclient_mock, freezer, enable):
    freezer.move_to(BASE)
    props = _properties(401)
    status = {"version": "15.0.6", "settings": {"units": "mg/dl", "thresholds": SITE_THRESHOLDS, **SITE_ALARMS,
                                                **({} if enable is None else {"enable": enable})}}
    aioclient_mock.get(f"{URL}/api/v1/status.json", json=status)
    aioclient_mock.get(f"{URL}/api/v2/properties/bgnow", json=props)
    aioclient_mock.get(f"{URL}/api/v2/properties/{PROPERTIES}", json=props)
    aioclient_mock.get(f"{URL}/api/v1/treatments.json", json=[])
    aioclient_mock.get(f"{URL}/api/v1/entries.json", json=[])
    entry = MockConfigEntry(domain=DOMAIN, unique_id=URL, title="NS", data={CONF_URL: URL},
                            options={CONF_SCAN_INTERVAL: 3600})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(GLUCOSE)
    assert state.state == "401"
    assert state.attributes["simple_alarm"] is None
    assert state.attributes["simple_alarm_until"] is None
    assert state.attributes["site_alarm"] is None
    assert state.attributes["site_alarm_until"] is None
    alarm = hass.states.get(ALARM)
    assert alarm.state == "unknown"
    assert alarm.attributes["until"] is None
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("raw", "elapsed", "site_alarms", "expected", "state", "error_code"),
    [
        ([_row(401), _row(39)], 1, None, "urgent_high", "401", None),
        ([_row(401), _row(39, -1)], 1, None, "urgent_high", "401", None),
        ([_row(39, 3), _row(401)], 2, None, "urgent_high", "401", None),
        ([_row(401, 3)], 2, None, None, "401", None),
        # Nightscout's display shows the newest raw entry: a newer CGM error code 38 shows as "38??" and is not
        # a glucose value, so the older 401 must not stay on screen (lib/client/index.js updateCurrentSGV).
        ([_row(38, 1), _row(401)], 2, None, None, "unknown", 38),
        ([_row(420)], 1, None, None, "401", None),
        ([_row(401, 1)], 2, None, None, "401", None),
        ([], 0, None, None, "401", None),
        ([{"mgdl": 39}, _row(401)], 0, None, None, "401", None),
        ([_row(401)], 600, None, None, "401", None),
        ([_row(401)], 0, {}, None, "401", None),
    ],
)
async def test_alarm_uses_latest_raw_sgv_and_fails_closed(
    hass, aioclient_mock, freezer, raw, elapsed, site_alarms, expected, state, error_code,
):
    freezer.move_to(BASE + timedelta(seconds=elapsed))
    entry = await _setup(hass, aioclient_mock, _properties(401, raw=raw), site_alarms=site_alarms)

    glucose = hass.states.get(GLUCOSE)
    assert glucose.state == state
    assert glucose.attributes.get("cgm_error_code") == error_code
    assert glucose.attributes["simple_alarm"] == expected
    if expected is None:
        assert glucose.attributes["simple_alarm_until"] is None
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("prior_reading", "raw_time_seconds"), [(None, 0), (155, 120), (401, 120), (401, 0)],
)
async def test_stock_39_uses_current_numeric_and_preserves_forecast_anchor(
    hass, aioclient_mock, freezer, prior_reading, raw_time_seconds,
):
    source_time = BASE + timedelta(seconds=raw_time_seconds)
    freezer.move_to(source_time + timedelta(seconds=1))
    current = {**_row(39, raw_time_seconds), "direction": "Flat"}
    if prior_reading is None:
        properties = {"bgnow": {"sgvs": [current]}}
    else:
        properties = _properties(prior_reading, raw=[current, _row(prior_reading)])
        properties["ar2"] = {"forecast": {"predicted": [_row(170, 902), _row(180, 1802)]}}
    # Stock's direction property describes the newest SGV, here the 39 (lib/sandbox.js lastEntry).
    properties["direction"] = {"value": "Flat"}
    entry = await _setup(hass, aioclient_mock, properties)

    state = hass.states.get(GLUCOSE)
    assert state.state == "39"
    assert state.attributes["native_mgdl"] == 39
    assert state.attributes["source_time"] == source_time.isoformat()
    assert hass.states.get("sensor.ns_last_reading").state == source_time.isoformat()
    assert state.attributes["direction"] == "Flat"
    # Stock keeps serving its change of the valid readings beside a newest 39 (bgnow.js calcDelta).
    assert state.attributes["delta"] == (None if prior_reading is None else 12)
    assert state.attributes["simple_alarm"] is None
    assert state.attributes["simple_alarm_until"] is None
    if prior_reading is not None:
        assert entry.runtime_data.data.forecast_source_time == BASE
        assert hass.states.get("sensor.ns_forecast_in_15_minutes").state == "170"
        forecast = hass.states.get("sensor.ns_forecast_in_30_minutes")
        assert forecast.state == "180"
        assert forecast.attributes["forecast"][0]["time"] == (BASE + timedelta(seconds=902)).isoformat()
    else:
        assert entry.runtime_data.data.forecast_source_time is None
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(("reading", "expected"), [(401, "urgent_high"), (120, "none")])
async def test_simple_alarm_expires_without_polling(hass, aioclient_mock, freezer, reading, expected):
    freezer.move_to(BASE)
    entry = await _setup(hass, aioclient_mock, _properties(reading))
    before_calls = len(aioclient_mock.mock_calls)

    before_expiry = BASE + timedelta(minutes=9, seconds=59)
    freezer.move_to(before_expiry)
    async_fire_time_changed(hass, before_expiry)
    await hass.async_block_till_done()
    attrs = hass.states.get(GLUCOSE).attributes
    assert attrs["simple_alarm"] == expected
    assert attrs["simple_alarm_until"] == (BASE + timedelta(minutes=10)).isoformat()
    assert hass.states.get(ALARM).state == expected

    expiry = BASE + timedelta(minutes=10)
    freezer.move_to(expiry)
    async_fire_time_changed(hass, expiry)
    await hass.async_block_till_done()
    state = hass.states.get(GLUCOSE)
    assert state.state == str(reading)
    assert state.attributes["simple_alarm"] is None
    assert state.attributes["simple_alarm_until"] is None
    alarm = hass.states.get(ALARM)
    assert alarm.state == "none"
    assert alarm.attributes["until"] is None
    assert len(aioclient_mock.mock_calls) == before_calls
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_alarm_expiry_ignores_replaced_and_unloaded_callbacks(hass, aioclient_mock, freezer, monkeypatch):
    handlers = []
    original_tracker = sensor.async_track_point_in_utc_time

    def track(hass, action, when):
        handlers.append(action)
        return original_tracker(hass, action, when)

    monkeypatch.setattr(sensor, "async_track_point_in_utc_time", track)
    freezer.move_to(BASE)
    entry = await _setup(hass, aioclient_mock, _properties(401))
    # One expiry each for the glucose sensor's alarm attributes and the glucose alarm entity.
    assert len(handlers) == 2

    newer = BASE + timedelta(minutes=4)
    freezer.move_to(newer)
    entry.runtime_data.async_set_updated_data(parse_properties(_properties(60, seconds=240), now=newer))
    await hass.async_block_till_done()
    assert len(handlers) == 4
    assert hass.states.get(GLUCOSE).attributes["simple_alarm"] == "low"
    assert hass.states.get(ALARM).state == "low"

    old_expiry = BASE + timedelta(minutes=10)
    freezer.move_to(old_expiry)
    with patch.object(sensor.NightscoutSensor, "async_write_ha_state") as write:
        handlers[0](old_expiry)
        handlers[1](old_expiry)
        write.assert_not_called()
    assert hass.states.get(GLUCOSE).attributes["simple_alarm"] == "low"
    assert hass.states.get(ALARM).state == "low"

    assert await hass.config_entries.async_unload(entry.entry_id)
    unloaded_state = hass.states.get(GLUCOSE)
    assert unloaded_state is None or unloaded_state.state == STATE_UNAVAILABLE
    assert all(GLUCOSE not in platform.entities for platform in async_get_platforms(hass, DOMAIN))

    new_expiry = newer + timedelta(minutes=10)
    freezer.move_to(new_expiry)
    with patch.object(sensor.NightscoutSensor, "async_write_ha_state") as write:
        handlers[2](new_expiry)
        handlers[3](new_expiry)
        write.assert_not_called()
    assert hass.states.get(GLUCOSE) is unloaded_state


async def test_glucose_alarm_entity_is_an_enum_of_the_page_alarms(hass, aioclient_mock, freezer):
    freezer.move_to(BASE)
    entry = await _setup(hass, aioclient_mock, _properties(250))
    alarm = hass.states.get(ALARM)
    assert alarm.state == "high"
    assert alarm.attributes["device_class"] == "enum"
    assert alarm.attributes["options"] == ["urgent_high", "high", "warning", "urgent", "low", "urgent_low", "none"]
    assert "unit_of_measurement" not in alarm.attributes
    assert "state_class" not in alarm.attributes
    # The glucose sensor stays a plain number for graphs and long-term statistics.
    glucose = hass.states.get(GLUCOSE)
    assert glucose.state == "250"
    assert glucose.attributes["state_class"] == "measurement"
    assert await hass.config_entries.async_unload(entry.entry_id)


# lib/settings.js enables treatmentnotify wherever careportal runs; the served enable list names it.
NOTIFY_ENABLE = [*SITE_ENABLE, "treatmentnotify"]


def _treatment(minutes_ago, event_type="BG Check", **fields):
    when = BASE - timedelta(minutes=minutes_ago)
    return {"_id": f"{event_type}-{minutes_ago}", "eventType": event_type,
            "created_at": when.isoformat().replace("+00:00", "Z"), **fields}


@pytest.mark.parametrize(("treatments", "mbg_minutes_ago", "options", "snoozed_until"), [
    ([], None, None, None),
    ([_treatment(1)], None, None, BASE + timedelta(minutes=9)),
    ([_treatment(11)], None, None, None),
    ([_treatment(1, "Temp Basal", enteredBy="loop://iPhone")], None, None, None),
    ([_treatment(1, "Correction Bolus", enteredBy="openaps://rig", insulin=1)], None,
     {CONF_TREATMENT_BOLUS_FLOOR: 0}, BASE + timedelta(minutes=9)),
    # Nightscout does not serve includeBolusesOver: unset, a bolus alone may not snooze on the server.
    ([_treatment(1, "Meal Bolus", insulin=1)], None, None, None),
    ([_treatment(1, "Meal Bolus", insulin=1)], None, {CONF_TREATMENT_BOLUS_FLOOR: 1}, BASE + timedelta(minutes=9)),
    ([_treatment(1, "Meal Bolus", insulin=1)], None, {CONF_TREATMENT_BOLUS_FLOOR: 1.5}, None),
    ([_treatment(1, "Announcement", isAnnouncement=True)], None, None, None),
    ([_treatment(300, "Site Change")], 2, None, BASE + timedelta(minutes=8)),
    ([], 2, None, None),
])
async def test_recent_treatment_snoozes_the_page_alarm(
    hass, aioclient_mock, freezer, treatments, mbg_minutes_ago, options, snoozed_until,
):
    freezer.move_to(BASE)
    entries = [] if mbg_minutes_ago is None else [
        {"type": "mbg", "mbg": 70, "date": int((BASE - timedelta(minutes=mbg_minutes_ago)).timestamp() * 1000)}]
    entry = await _setup(hass, aioclient_mock, _properties(40), enable=NOTIFY_ENABLE,
                         treatments=treatments, entries=entries, options=options)
    glucose = hass.states.get(GLUCOSE)
    alarm = hass.states.get(ALARM)
    # The simplealarms request stands; the page shows no alarm while the server snoozes it.
    assert glucose.attributes["simple_alarm"] == "urgent_low"
    assert glucose.state == "40"
    if snoozed_until is None:
        assert alarm.state == "urgent_low"
        assert alarm.attributes["snoozed_until"] is None
        assert glucose.attributes["site_alarm"] == "urgent_low"
        assert glucose.attributes["site_alarm_snoozed_until"] is None
        assert await hass.config_entries.async_unload(entry.entry_id)
        return
    assert alarm.state == "none"
    assert alarm.attributes["until"] is None
    assert alarm.attributes["snoozed_until"] == snoozed_until.isoformat()
    assert glucose.attributes["site_alarm"] == "none"
    assert glucose.attributes["site_alarm_until"] == snoozed_until.isoformat()
    assert glucose.attributes["site_alarm_snoozed_until"] == snoozed_until.isoformat()

    # The alarm comes back when the treatment is no longer recent, without polling.
    before_calls = len(aioclient_mock.mock_calls)
    just_before = snoozed_until - timedelta(seconds=1)
    freezer.move_to(just_before)
    async_fire_time_changed(hass, just_before)
    await hass.async_block_till_done()
    assert hass.states.get(ALARM).state == "none"
    freezer.move_to(snoozed_until)
    async_fire_time_changed(hass, snoozed_until)
    await hass.async_block_till_done()
    assert hass.states.get(ALARM).state == "urgent_low"
    assert hass.states.get(ALARM).attributes["snoozed_until"] is None
    assert hass.states.get(GLUCOSE).attributes["site_alarm"] == "urgent_low"
    # And the alarm itself still ends when the reading is 10 minutes old (simplealarms), also without polling.
    alarm_end = BASE + timedelta(minutes=10)
    freezer.move_to(alarm_end)
    async_fire_time_changed(hass, alarm_end)
    await hass.async_block_till_done()
    assert hass.states.get(ALARM).state == "none"
    assert len(aioclient_mock.mock_calls) == before_calls
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(("version", "options", "snoozed"), [
    ("14.1.0", None, True),
    ("14.1.0", {CONF_TREATMENT_BOLUS_FLOOR: 5}, True),
    ("14.2.0", {CONF_TREATMENT_BOLUS_FLOOR: 5}, False),
    ("14.2.0", None, False),
])
async def test_14_1_0_counts_every_bolus(hass, aioclient_mock, freezer, version, options, snoozed):
    # 14.1.0's treatmentnotify has no includeBolusesOver: a bolus of any size snoozes, whatever is configured.
    freezer.move_to(BASE)
    entry = await _setup(hass, aioclient_mock, _properties(40), enable=NOTIFY_ENABLE, version=version,
                         treatments=[_treatment(1, "Meal Bolus", insulin=1)], options=options)
    alarm = hass.states.get(ALARM)
    assert alarm.state == ("none" if snoozed else "urgent_low")
    assert alarm.attributes["snoozed_until"] == ((BASE + timedelta(minutes=9)).isoformat() if snoozed else None)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_no_snooze_where_the_site_does_not_run_treatmentnotify(hass, aioclient_mock, freezer):
    freezer.move_to(BASE)
    entry = await _setup(hass, aioclient_mock, _properties(40), treatments=[_treatment(1)])
    assert hass.states.get(ALARM).state == "urgent_low"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unreadable_meter_bg_response_fails_closed(hass, aioclient_mock, freezer):
    freezer.move_to(BASE)
    entry = await _setup(hass, aioclient_mock, _properties(40), enable=NOTIFY_ENABLE)
    assert hass.states.get(ALARM).state == "urgent_low"
    # An entries response that is not a list fails the whole read: no alarm state is shown from partial data.
    props = _properties(40)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/v1/status.json", json={"version": "15.0.6", "settings": {
        "units": "mg/dl", "thresholds": SITE_THRESHOLDS, "enable": NOTIFY_ENABLE, **SITE_ALARMS}})
    aioclient_mock.get(f"{URL}/api/v2/properties/{PROPERTIES}", json=props)
    aioclient_mock.get(f"{URL}/api/v1/treatments.json", json=[])
    aioclient_mock.get(f"{URL}/api/v1/entries.json", json={"status": 500})
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert entry.runtime_data.last_update_success is False
    assert hass.states.get(ALARM).state == STATE_UNAVAILABLE
    assert hass.states.get(GLUCOSE).state == STATE_UNAVAILABLE
    assert await hass.config_entries.async_unload(entry.entry_id)


FRESHNESS = "sensor.ns_glucose_freshness"


@pytest.mark.parametrize(("mgdl", "state", "text"), [
    (120, "120", None),
    (40, "40", None),
    (400, "400", None),
    (39.9, "39.9", "LOW"),
    (39.6, "39.6", "LOW"),
    (39, "39", "LOW"),
    (401, "401", "HIGH"),
    (450.5, "450.5", "HIGH"),
])
async def test_glucose_is_the_served_number_and_the_page_text_is_on_the_alarm(
    hass, aioclient_mock, freezer, mgdl, state, text,
):
    # The glucose sensor is the number Nightscout serves, at every value; what the page prints instead of it
    # (lib/client/index.js updateCurrentSGV) is the glucose alarm sensor's page_text.
    freezer.move_to(BASE + timedelta(seconds=1))
    entry = await _setup(hass, aioclient_mock, _properties(mgdl))
    assert hass.states.get(GLUCOSE).state == state
    assert hass.states.get(ALARM).attributes["page_text"] == text
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(("code", "text"), [
    (9, ""), (10, "???"), (1, "?SN"), (2, "?MD"), (3, "?NA"), (5, "?NC"), (6, "?CD"), (12, "?RF"), (4, "4??"),
    (38, "38??"),
])
async def test_cgm_error_code_page_text(hass, aioclient_mock, freezer, code, text):
    freezer.move_to(BASE + timedelta(seconds=1))
    properties = _properties(120, raw=[{**_row(code), "direction": "Flat"}, _row(120, -300)])
    entry = await _setup(hass, aioclient_mock, properties)
    assert hass.states.get(GLUCOSE).attributes["cgm_error_code"] == code
    assert hass.states.get(ALARM).attributes["page_text"] == text
    assert await hass.config_entries.async_unload(entry.entry_id)


def _timeago(warn=True, warn_mins=None, urgent=True, urgent_mins=None):
    settings = {"alarmTimeagoWarn": warn, "alarmTimeagoUrgent": urgent}
    if warn_mins is not None:
        settings["alarmTimeagoWarnMins"] = warn_mins
    if urgent_mins is not None:
        settings["alarmTimeagoUrgentMins"] = urgent_mins
    return settings


@pytest.mark.parametrize(("site", "age_ms", "expected"), [
    # lib/plugins/timeago.js checkStatus: stale once more than the limit old, urgent before warn.
    (_timeago(), 15 * 60000, "current"),
    (_timeago(), 15 * 60000 + 1, "warn"),
    (_timeago(), 30 * 60000, "warn"),
    (_timeago(), 30 * 60000 + 1, "urgent"),
    (_timeago(warn=False), 20 * 60000, "current"),
    (_timeago(warn=False), 30 * 60000 + 1, "urgent"),
    (_timeago(urgent=False), 90 * 60000, "warn"),
    (_timeago(warn=False, urgent=False), 600 * 60000, "current"),
    # Environment overrides are served as strings; JavaScript arithmetic applies.
    (_timeago(warn_mins="20", urgent_mins="45"), 20 * 60000 + 1, "warn"),
    (_timeago(warn_mins="20", urgent_mins="45"), 20 * 60000, "current"),
    (_timeago(warn_mins=0, urgent_mins=0), 15 * 60000 + 1, "warn"),  # 0 || default
    (_timeago(warn_mins="x"), 600 * 60000, "urgent"),  # NaN never fires
])
async def test_freshness_is_nightscout_timeago(hass, aioclient_mock, freezer, site, age_ms, expected):
    freezer.move_to(BASE + timedelta(milliseconds=age_ms))
    entry = await _setup(hass, aioclient_mock, _properties(120), site_alarms={**SITE_ALARMS, **site})
    state = hass.states.get(FRESHNESS)
    assert state.state == expected
    assert state.attributes["device_class"] == "enum"
    assert state.attributes["options"] == ["current", "warn", "urgent"]
    assert state.attributes["source_time"] == BASE.isoformat()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_freshness_changes_without_polling(hass, aioclient_mock, freezer):
    freezer.move_to(BASE)
    entry = await _setup(hass, aioclient_mock, _properties(120), site_alarms={**SITE_ALARMS, **_timeago()})
    calls = len(aioclient_mock.mock_calls)
    state = hass.states.get(FRESHNESS)
    assert state.state == "current"
    warn_at = BASE + timedelta(minutes=15, milliseconds=1)
    assert state.attributes["next_change"] == warn_at.isoformat()
    assert (state.attributes["warn_minutes"], state.attributes["urgent_minutes"]) == (15, 30)
    for when, expected in ((warn_at - timedelta(milliseconds=1), "current"), (warn_at, "warn"),
                           (BASE + timedelta(minutes=30, milliseconds=1), "urgent")):
        freezer.move_to(when)
        async_fire_time_changed(hass, when)
        await hass.async_block_till_done()
        assert hass.states.get(FRESHNESS).state == expected, when
    assert hass.states.get(FRESHNESS).attributes["next_change"] is None
    assert len(aioclient_mock.mock_calls) == calls
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_freshness_is_unknown_without_readable_time_ago_settings(hass, aioclient_mock, freezer):
    freezer.move_to(BASE)
    entry = await _setup(hass, aioclient_mock, _properties(120),
                         site_alarms={**SITE_ALARMS, "alarmTimeagoWarn": "true", "alarmTimeagoUrgent": True})
    assert hass.states.get(FRESHNESS).state == "unknown"
    assert await hass.config_entries.async_unload(entry.entry_id)
