"""Runs the integration inside Home Assistant's test harness against a fake Nightscout."""

import json
from pathlib import Path

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.nightscout_extended.api import PROPERTIES
from custom_components.nightscout_extended.const import CONF_USE_API_SECRET, DOMAIN

URL = "https://ns.example.com"
TREATMENTS = json.loads((Path(__file__).parent.parent / "tests" / "fixtures" / "treatments.json").read_text())
PROPS = json.loads((Path(__file__).parent.parent / "tests" / "fixtures" / "properties.json").read_text())
STATUS = {"version": "15.0.9", "settings": {"units": "mg/dl", "customTitle": "Example NS"}}


def _mock(aioclient_mock: AiohttpClientMocker, status=STATUS, ok=True, properties=PROPS):
    code = 200 if ok else 401
    aioclient_mock.get(f"{URL}/api/v1/status.json", json=status if ok else {}, status=code)
    aioclient_mock.get(f"{URL}/api/v2/properties/bgnow", json=properties if ok else {}, status=code)
    aioclient_mock.get(
        f"{URL}/api/v2/properties/{PROPERTIES}", json=properties if ok else {}, status=code
    )
    aioclient_mock.get(f"{URL}/api/v1/treatments.json", json=TREATMENTS if ok else [], status=code)
    aioclient_mock.get(f"{URL}/api/v1/entries.json", json=[] if ok else {}, status=code)


async def test_config_flow_creates_entry(hass: HomeAssistant, aioclient_mock):
    _mock(aioclient_mock)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "ns.example.com/", CONF_API_KEY: "readable-abc"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Example NS"
    assert result["data"] == {CONF_URL: URL, CONF_API_KEY: "readable-abc", CONF_USE_API_SECRET: False}


async def test_config_flow_bad_auth(hass: HomeAssistant, aioclient_mock):
    _mock(aioclient_mock, ok=False)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: URL, CONF_API_KEY: "nope"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


@pytest.mark.parametrize(("units", "glucose", "unit"), [("mg/dl", "155", "mg/dL"), ("mmol", "8.6", "mmol/L")])
async def test_sensors(hass: HomeAssistant, aioclient_mock, units, glucose, unit):
    _mock(aioclient_mock, status={"version": "15.0.9", "settings": {"units": units}})
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=URL, title="NS",
        data={CONF_URL: URL, CONF_API_KEY: "readable-abc", CONF_USE_API_SECRET: False},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    g = hass.states.get("sensor.ns_glucose")
    assert round(float(g.state), 1) == float(glucose) and g.attributes["unit_of_measurement"] == unit
    assert hass.states.get("sensor.ns_insulin_on_board").state == "1.35"
    assert round(float(hass.states.get("sensor.ns_carbs_on_board").state), 1) == 28.9
    assert hass.states.get("sensor.ns_glucose_trend").state == "forty_five_up"
    f30 = hass.states.get("sensor.ns_forecast_in_30_minutes")
    assert len(f30.attributes["forecast"]) == 6
    assert hass.states.get("sensor.ns_last_reading").state == "2026-01-01T13:00:00+00:00"
    assert hass.states.get("sensor.ns_current_basal") is None  # disabled by default

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_diagnostics_have_no_credentials_url_or_health_values(hass: HomeAssistant, aioclient_mock):
    from custom_components.nightscout_extended.diagnostics import async_get_config_entry_diagnostics

    _mock(aioclient_mock)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=URL, title="NS",
        data={CONF_URL: URL, CONF_API_KEY: "readable-abc", CONF_USE_API_SECRET: False},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    diag = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
    for leaked in ("readable-abc", "ns.example.com", "155", "1.35", "28.9", "Example NS"):
        assert leaked not in diag, leaked


DEVICE_PROPS = {
    **PROPS,
    "cage": {"found": True, "age": 50, "treatmentDate": 1767096000000, "level": 1, "display": "50h",
             "notes": "left arm"},
    "pump": {"data": {"level": 1, "title": "Warning, Pump Reservoir Low",
                      "clock": {"value": "2026-01-01T12:58:00.000Z", "display": "2m ago", "level": -3},
                      "reservoir": {"value": 7.5, "display": "7.50U", "level": 1},
                      "battery": {"value": 25, "unit": "percent", "display": "25%", "level": 1},
                      "status": {"value": "normal", "display": "normal"}}},
    "loop": {"display": {"symbol": "⚠", "code": "warning", "label": "Warning"}, "lastLoop": None},
}
DEVICE_ENTITIES = ("cannula_age", "sensor_age", "insulin_age", "pump_battery_age", "uploader_battery",
                   "pump_reservoir", "pump_battery", "pump_status", "openaps_status", "loop_status")


async def test_device_entities_exist_only_for_plugins_the_site_runs(hass: HomeAssistant, aioclient_mock):
    status = {"version": "15.0.9", "settings": {"units": "mg/dl", "enable": ["careportal", "cage", "pump", "loop"]}}
    _mock(aioclient_mock, status=status, properties=DEVICE_PROPS)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=URL, title="NS",
                            data={CONF_URL: URL, CONF_API_KEY: "readable-abc", CONF_USE_API_SECRET: False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    present = {key for key in DEVICE_ENTITIES if hass.states.get(f"sensor.ns_{key}") is not None}
    assert present == {"cannula_age", "pump_reservoir", "pump_battery", "pump_status", "loop_status"}
    cage = hass.states.get("sensor.ns_cannula_age")
    assert cage.state == "50"
    assert cage.attributes["unit_of_measurement"] == "h"
    assert cage.attributes["site_display"] == "50h"
    assert cage.attributes["level"] == "warning"
    assert cage.attributes["changed_at"] == "2025-12-30T12:00:00+00:00"
    assert hass.states.get("sensor.ns_pump_reservoir").state == "7.5"
    assert hass.states.get("sensor.ns_pump_battery").state == "25"
    assert hass.states.get("sensor.ns_pump_battery").attributes["unit_of_measurement"] == "%"
    assert hass.states.get("sensor.ns_pump_status").state == "normal"
    assert hass.states.get("sensor.ns_loop_status").state == "warning"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("enable", [None, "cage pump", {"cage": True}])
async def test_no_device_entities_without_a_readable_enable_list(hass: HomeAssistant, aioclient_mock, enable):
    settings = {"units": "mg/dl", **({} if enable is None else {"enable": enable})}
    _mock(aioclient_mock, status={"version": "15.0.9", "settings": settings}, properties=DEVICE_PROPS)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=URL, title="NS",
                            data={CONF_URL: URL, CONF_API_KEY: "readable-abc", CONF_USE_API_SECRET: False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert all(hass.states.get(f"sensor.ns_{key}") is None for key in DEVICE_ENTITIES)
    assert hass.states.get("sensor.ns_glucose").state == "155"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_device_entity_without_served_value_is_unknown(hass: HomeAssistant, aioclient_mock):
    status = {"version": "15.0.9", "settings": {"units": "mg/dl", "enable": ["sage", "upbat"]}}
    _mock(aioclient_mock, status=status, properties=PROPS)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=URL, title="NS",
                            data={CONF_URL: URL, CONF_API_KEY: "readable-abc", CONF_USE_API_SECRET: False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for key in ("sensor_age", "uploader_battery"):
        state = hass.states.get(f"sensor.ns_{key}")
        assert state.state == "unknown"
        assert "site_display" not in state.attributes
    assert await hass.config_entries.async_unload(entry.entry_id)


async def _setup(hass, aioclient_mock):
    _mock(aioclient_mock)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=URL, title="NS",
        data={CONF_URL: URL, CONF_API_KEY: "readable-abc", CONF_USE_API_SECRET: False},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_last_treatment_sensors_and_calendar(hass: HomeAssistant, aioclient_mock, freezer):
    freezer.move_to("2026-01-01T17:00:00+00:00")
    await _setup(hass, aioclient_mock)

    carbs = hass.states.get("sensor.ns_last_carbs")
    assert carbs.state == "30" and carbs.attributes["time"].startswith("2026-01-01T12:00:00")
    assert hass.states.get("sensor.ns_last_insulin").state == "0.5"  # the 15:30 correction

    cal = hass.states.get("calendar.ns_treatments")
    assert cal.state == "off"  # nothing happening at 17:00
    assert cal.attributes["message"].startswith("Planned meal: Dinner")  # the next event

    resp = await hass.services.async_call(
        "calendar", "get_events",
        {"entity_id": "calendar.ns_treatments", "start_date_time": "2026-01-01T00:00:00+00:00",
         "end_date_time": "2026-01-02T00:00:00+00:00"},
        blocking=True, return_response=True,
    )
    summaries = [e["summary"] for e in resp["calendar.ns_treatments"]["events"]]
    assert summaries == [
        "Meal Bolus: 30 g carbs", "Meal Bolus: 2.5 U insulin", "Correction Bolus: 0.5 U insulin",
        "Planned meal: Dinner · 45 g carbs, not eaten yet", "Temporary Target",
    ]


@pytest.mark.parametrize("expected_lingering_timers", [True])  # the calendar trigger's own 15-min refresh
async def test_calendar_trigger_fires_before_planned_meal(hass: HomeAssistant, aioclient_mock, freezer):
    from homeassistant.setup import async_setup_component
    from pytest_homeassistant_custom_component.common import async_fire_time_changed, async_mock_service
    from homeassistant.util import dt as dt_util

    freezer.move_to("2026-01-01T17:00:00+00:00")
    await _setup(hass, aioclient_mock)
    calls = async_mock_service(hass, "test", "meal_alarm")
    assert await async_setup_component(hass, "automation", {"automation": {
        "triggers": [{"trigger": "calendar", "event": "start", "entity_id": "calendar.ns_treatments",
                      "offset": "-0:10:00"}],
        "conditions": [{"condition": "template",
                        "value_template": "{{ trigger.calendar_event.summary.startswith('Planned meal') }}"}],
        "actions": [{"action": "test.meal_alarm", "data": {"message": "{{ trigger.calendar_event.summary }}"}}],
    }})
    await hass.async_block_till_done()

    for minute in ("17:20", "17:40", "17:49"):
        freezer.move_to(f"2026-01-01T{minute}:00+00:00")
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
    assert calls == []  # not yet

    freezer.move_to("2026-01-01T17:50:05+00:00")
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0].data["message"].startswith("Planned meal: Dinner")


async def _setup(hass: HomeAssistant, aioclient_mock, status=STATUS, properties=PROPS):
    _mock(aioclient_mock, status=status, properties=properties)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=URL, title="NS",
        data={CONF_URL: URL, CONF_API_KEY: "readable-abc", CONF_USE_API_SECRET: False},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_glucose_sensor_exposes_site_thresholds(hass: HomeAssistant, aioclient_mock):
    status = {"version": "15.0.9", "settings": {
        "units": "mg/dl",
        "thresholds": {"bgHigh": 250, "bgTargetTop": 170, "bgTargetBottom": 75, "bgLow": "bad"},
    }}
    await _setup(hass, aioclient_mock, status)
    attrs = hass.states.get("sensor.ns_glucose").attributes
    # bgLow is unusable, so Nightscout's default fills that one in.
    assert attrs["thresholds_mgdl"] == {"urgent_low": 55.0, "low": 75.0, "high": 170.0, "urgent_high": 250.0}
    assert attrs["direction"] == "FortyFiveUp"  # existing attributes are kept


async def test_glucose_thresholds_default_when_status_has_none(hass: HomeAssistant, aioclient_mock):
    await _setup(hass, aioclient_mock)
    assert hass.states.get("sensor.ns_glucose").attributes["thresholds_mgdl"] == {
        "urgent_low": 55.0, "low": 80.0, "high": 180.0, "urgent_high": 260.0
    }


async def test_glucose_sensors_expose_canonical_mgdl_and_source_time(
    hass: HomeAssistant, aioclient_mock
):
    properties = json.loads(json.dumps(PROPS))
    properties["bgnow"]["mean"] = 180
    properties["bgnow"]["last"] = 180
    properties["bgnow"]["sgvs"][0]["mgdl"] = 180
    properties["bgnow"]["sgvs"][0]["scaled"] = 180
    properties["delta"]["absolute"] = 9.5
    properties["delta"]["mgdl"] = 9.5
    properties["delta"]["scaled"] = 9.5
    properties["ar2"]["forecast"]["predicted"][-1]["mgdl"] = 180.5
    properties["ar2"]["forecast"]["predicted"][-1]["scaled"] = 180.5

    await _setup(hass, aioclient_mock, properties=properties)

    glucose = hass.states.get("sensor.ns_glucose")
    assert glucose.attributes["native_mgdl"] == 180
    assert glucose.attributes["source_time"] == "2026-01-01T13:00:00+00:00"
    assert hass.states.get("sensor.ns_glucose_change").attributes["native_mgdl"] == 9.5
    assert hass.states.get("sensor.ns_forecast_in_15_minutes").attributes["native_mgdl"] == 169
    assert hass.states.get("sensor.ns_forecast_in_30_minutes").attributes["native_mgdl"] == 180.5


async def test_card_is_served_and_loaded_on_dashboards(hass: HomeAssistant, hass_client, aioclient_mock, monkeypatch):
    from homeassistant.setup import async_setup_component

    from custom_components.nightscout_extended import card

    added: list[str] = []
    monkeypatch.setattr(card, "add_extra_js_url", lambda _hass, url: added.append(url))
    assert await async_setup_component(hass, "http", {})
    hass.config.components.add("frontend")  # the test harness has no frontend package
    await _setup(hass, aioclient_mock)

    manifest = Path(__file__).parent.parent / "custom_components" / DOMAIN / "manifest.json"
    version = json.loads(manifest.read_text())["version"]
    assert added == [f"{card.CARD_URL}?v={version}"]
    client = await hass_client()
    resp = await client.get(card.CARD_URL)
    assert resp.status == 200
    assert 'customElements.define("nightscout-glucose-card"' in await resp.text()


async def test_card_skipped_without_frontend(hass: HomeAssistant, aioclient_mock, monkeypatch):
    from custom_components.nightscout_extended import card

    added: list[str] = []
    monkeypatch.setattr(card, "add_extra_js_url", lambda _hass, url: added.append(url))
    entry = await _setup(hass, aioclient_mock)
    assert added == []  # no crash, and the sensors still load
    assert hass.states.get("sensor.ns_glucose") is not None
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(("version", "tested"), [
    ("15.0.9", True), ("14.1.0", True), ("14.2.6", True),
    ("15.0.10", False), ("15.1.0", False), ("16.0.0", False), ("13.0.1", False), ("15.0.9-dev", False),
    ("15.0.9 ", False), ("dev", False), (None, False), (15, False),
])
async def test_untested_release_raises_a_repair_issue(hass: HomeAssistant, aioclient_mock, version, tested):
    """A release the parity suite has not run is shown as such, never silently treated as tested."""
    from homeassistant.helpers import issue_registry as ir

    status = {"settings": {"units": "mg/dl"}} | ({} if version is None else {"version": version})
    entry = await _setup(hass, aioclient_mock, status)
    attrs = hass.states.get("sensor.ns_glucose").attributes
    assert attrs["site_release_tested"] is tested
    assert attrs["site_release"] == (version if isinstance(version, str) else None)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"untested_release_{entry.entry_id}")
    if tested:
        assert issue is None
    else:
        assert issue is not None and issue.severity == ir.IssueSeverity.WARNING
        assert issue.translation_key == "untested_release"
        assert issue.translation_placeholders == {
            "title": "NS", "version": version if isinstance(version, str) else "unknown",
            "oldest": "14.1.0", "newest": "15.0.9"}


async def test_release_issue_clears_when_the_site_reports_a_tested_release(
    hass: HomeAssistant, aioclient_mock, freezer,
):
    from homeassistant.helpers import issue_registry as ir

    entry = await _setup(hass, aioclient_mock, {"version": "15.1.0", "settings": {"units": "mg/dl"}})
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, f"untested_release_{entry.entry_id}") is not None
    coordinator = entry.runtime_data
    coordinator.status = {"version": "15.0.9", "settings": {"units": "mg/dl"}}
    coordinator.update_release_issue()
    assert issues.async_get_issue(DOMAIN, f"untested_release_{entry.entry_id}") is None
    assert await hass.config_entries.async_remove(entry.entry_id)


async def test_alarm_and_freshness_sensors_start_disabled(hass: HomeAssistant, aioclient_mock):
    # Optional entities are registered disabled by the integration, as Home Assistant's own integrations do; the
    # user enables them in the entity settings.
    from homeassistant.helpers import entity_registry as er

    entry = await _setup(hass, aioclient_mock)
    registry = er.async_get(hass)
    for key in ("glucose_alarm", "glucose_freshness"):
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{URL}_{key}")
        assert entity_id is not None, key
        assert registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(entity_id) is None
    # The glucose sensor itself is enabled and numeric.
    assert hass.states.get("sensor.ns_glucose") is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
