"""Exercise threshold status through Home Assistant entry and poll paths."""

from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nightscout_extended import coordinator as coordinator_module
from custom_components.nightscout_extended.api import PROPERTIES, NightscoutConnectionError
from custom_components.nightscout_extended.const import DOMAIN

from signal_site import _mock_disabled_ages, _mock_v1_sgv


URL = "https://nightscout.example"
TOKEN = "synthetic-status-token"
THRESHOLDS = {"bgLow": 55, "bgTargetBottom": 80, "bgTargetTop": 180, "bgHigh": 260}
STATUS = {
    "settings": {
        "units": "mg/dl",
        "thresholds": THRESHOLDS,
        "alarmUrgentLow": True,
        "alarmLow": True,
        "alarmHigh": True,
        "alarmUrgentHigh": True,
    },
}


def _entry(hass, aioclient_mock, status=STATUS, *, overrides=None):
    aioclient_mock.get(f"{URL}/api/v1/status.json", json=status)
    aioclient_mock.get(f"{URL}/api/v3/version", json={}, status=404)
    aioclient_mock.get(f"{URL}/api/v2/properties/bgnow", json={})
    aioclient_mock.get(
        f"{URL}/api/v2/properties/{PROPERTIES}", json={"bgnow": {"last": 155, "mills": 1767268800000}}
    )
    aioclient_mock.get(f"{URL}/api/v1/treatments.json", json=[])
    _mock_disabled_ages(aioclient_mock, site_url=URL)
    _mock_v1_sgv(aioclient_mock, site_url=URL)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=URL, title="NS", data={CONF_URL: URL, CONF_API_KEY: TOKEN},
        options=overrides or {},
    )
    entry.add_to_hass(hass)
    return entry


def _issue(hass, entry, key):
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{key}_{entry.entry_id}")


@pytest.mark.parametrize(
    ("thresholds", "keys"),
    [
        pytest.param(None, list(THRESHOLDS), id="missing-thresholds"),
        pytest.param([], list(THRESHOLDS), id="nonobject-thresholds"),
        pytest.param(
            {"bg_low": 55, "bg_target_bottom": 80, "bg_target_top": 180, "bg_high": 260},
            list(THRESHOLDS), id="swagger-snake-case-only",
        ),
        pytest.param({**THRESHOLDS, "bgLow": "63.5", "bg_low": 55}, ["bgLow"], id="numeric-string"),
        pytest.param(
            {**THRESHOLDS, "bgTargetBottom": True, "bgHigh": None},
            ["bgTargetBottom", "bgHigh"], id="boolean-and-null",
        ),
        pytest.param(
            {key: val for key, val in THRESHOLDS.items() if key != "bgHigh"}, ["bgHigh"], id="missing-key",
        ),
    ],
)
async def test_synthetic_invalid_thresholds_omit_attribute_and_warn_once(
    hass, aioclient_mock, monkeypatch, caplog, thresholds, keys,
):
    now = 0
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: now)
    settings = {"units": "mg/dl"}
    if thresholds is not None:
        settings["thresholds"] = thresholds
    entry = _entry(hass, aioclient_mock, {"settings": settings})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    reading = hass.states.get("sensor.ns_glucose")
    assert reading.state == "155"
    assert reading.attributes["source_time"] == "2026-01-01T12:00:00+00:00"
    assert "thresholds_mgdl" not in reading.attributes
    assert reading.attributes["thresholds_status"] == "thresholds_invalid"
    issue = _issue(hass, entry, "thresholds_invalid")
    assert issue.translation_key == "thresholds_invalid"
    assert issue.translation_placeholders == {"keys": ", ".join(keys)}

    now += 300
    await entry.runtime_data.async_refresh()
    warnings = [rec for rec in caplog.records if rec.getMessage().startswith("thresholds_invalid:")]
    assert len(warnings) == 1
    assert warnings[0].levelname == "WARNING"
    assert TOKEN not in caplog.text


@pytest.mark.parametrize(
    "status",
    [
        pytest.param({}, id="missing-settings"),
        pytest.param([], id="nonobject-response"),
        pytest.param({"settings": None}, id="null-settings"),
        pytest.param({"settings": ["bad"]}, id="nonobject-settings"),
        pytest.param({"settings": {"thresholds": THRESHOLDS}}, id="missing-units"),
        pytest.param({"settings": {"units": False, "thresholds": THRESHOLDS}}, id="boolean-units"),
        pytest.param({"settings": {"units": "mmol/L", "thresholds": THRESHOLDS}}, id="unsupported-units"),
        pytest.param({"settings": {"units": "unknown", "thresholds": THRESHOLDS}}, id="unknown-units"),
    ],
)
async def test_synthetic_invalid_units_leave_setup_retry_with_reason(hass, aioclient_mock, caplog, status):
    entry = _entry(hass, aioclient_mock, status)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_domain == DOMAIN
    assert entry.error_reason_translation_key == "status_units_invalid"
    assert entry.reason == "Nightscout did not report supported glucose units"
    assert _issue(hass, entry, "status_units_invalid").translation_key == "status_units_invalid"
    if not isinstance(status, dict) or not isinstance(status.get("settings"), dict):
        assert _issue(hass, entry, "thresholds_invalid").translation_placeholders == {
            "keys": ", ".join(THRESHOLDS)
        }
    assert TOKEN not in caplog.text


async def test_threshold_numbers_are_served_values_and_units_are_case_insensitive(
    hass, aioclient_mock, monkeypatch,
):
    now = 0
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: now)
    settings = {
        **STATUS["settings"], "units": "MMOL",
        "thresholds": {**THRESHOLDS, "bgLow": -20.5, "bgTargetBottom": 0},
    }
    entry = _entry(hass, aioclient_mock, {"settings": settings})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    reading = hass.states.get("sensor.ns_glucose")
    assert reading.attributes["unit_of_measurement"] == "mmol/L"
    assert reading.attributes["thresholds_mgdl"] == {
        "urgent_low": -20.5, "low": 0.0, "high": 180.0, "urgent_high": 260.0,
    }
    assert entry.runtime_data.alarm_settings["units"] == "mmol"
    assert _issue(hass, entry, "thresholds_invalid") is None

    invalid = {"settings": {**settings, "thresholds": {**THRESHOLDS, "bgHigh": float("inf")}}}
    monkeypatch.setattr(entry.runtime_data.client, "async_get_status", AsyncMock(return_value=invalid))
    now += 300
    await entry.runtime_data.async_refresh()
    assert _issue(hass, entry, "thresholds_invalid").translation_placeholders == {"keys": "bgHigh"}
    assert "thresholds_mgdl" not in hass.states.get("sensor.ns_glucose").attributes


async def test_local_alarm_override_remains_independent_of_invalid_chart_threshold(hass, aioclient_mock):
    status = deepcopy(STATUS)
    del status["settings"]["thresholds"]["bgLow"]
    entry = _entry(hass, aioclient_mock, status, overrides={"alarm_urgent_low_mgdl": 45})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    attrs = hass.states.get("sensor.ns_glucose").attributes
    assert attrs["thresholds_status"] == "thresholds_invalid"
    assert "thresholds_mgdl" not in attrs
    assert attrs["alarm_thresholds_mgdl"] == {"urgent_low": 45.0, "low": 80.0, "high": 180.0, "urgent_high": 260.0}


async def test_status_failure_retains_chart_until_recovery_and_reports_stale_at_two_hours(
    hass, aioclient_mock, monkeypatch, caplog,
):
    now = 0
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: now)
    entry = _entry(hass, aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    failed = AsyncMock(side_effect=NightscoutConnectionError("synthetic status-only failure"))
    monkeypatch.setattr(coordinator.client, "async_get_status", failed)
    expected = hass.states.get("sensor.ns_glucose").attributes["thresholds_mgdl"]

    now = 299
    await coordinator.async_refresh()
    assert failed.await_count == 0
    now = 300
    await coordinator.async_refresh()
    assert failed.await_count == 1
    assert coordinator.alarm_settings is None

    now = 7199
    await coordinator.async_refresh()
    assert _issue(hass, entry, "status_stale") is None
    now = 7260
    await coordinator.async_refresh()
    assert failed.await_count == 2  # A retry is still in cooldown, but staleness becomes visible.
    assert _issue(hass, entry, "status_stale").translation_key == "status_stale"
    assert coordinator.last_update_success
    reading = hass.states.get("sensor.ns_glucose")
    assert reading.state == "155"
    assert reading.attributes["thresholds_mgdl"] == expected

    changed = deepcopy(STATUS)
    changed["settings"]["units"] = "mmol"
    changed["settings"]["thresholds"]["bgHigh"] = 270
    recovered = AsyncMock(return_value=changed)
    monkeypatch.setattr(coordinator.client, "async_get_status", recovered)
    now = 7499
    await coordinator.async_refresh()
    recovered.assert_awaited_once()
    assert _issue(hass, entry, "status_stale") is None
    assert _issue(hass, entry, "status_units_changed").translation_key == "status_units_changed"
    reading = hass.states.get("sensor.ns_glucose")
    assert reading.attributes["unit_of_measurement"] == "mg/dL"
    assert reading.attributes["site_units"] == "mmol"
    assert reading.attributes["thresholds_mgdl"]["urgent_high"] == 270
    assert coordinator.alarm_settings["units"] == "mmol"
    assert TOKEN not in caplog.text


async def test_synthetic_invalid_refresh_recovers_without_discarding_healthy_sgv(hass, aioclient_mock, monkeypatch):
    now = 0
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: now)
    entry = _entry(hass, aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    status = AsyncMock(side_effect=[{"settings": ["bad"]}, STATUS])
    monkeypatch.setattr(entry.runtime_data.client, "async_get_status", status)
    now += 300
    await entry.runtime_data.async_refresh()
    reading = hass.states.get("sensor.ns_glucose")
    assert reading.state == "155"
    assert reading.attributes["thresholds_status"] == "thresholds_invalid"
    assert reading.attributes["unit_of_measurement"] == "mg/dL"
    assert reading.attributes["simple_alarm"] is None
    assert _issue(hass, entry, "status_units_invalid") is not None

    now += 300
    await entry.runtime_data.async_refresh()
    attrs = hass.states.get("sensor.ns_glucose").attributes
    assert attrs["thresholds_mgdl"]["urgent_low"] == 55
    assert "thresholds_status" not in attrs
    assert _issue(hass, entry, "thresholds_invalid") is None
    assert _issue(hass, entry, "status_units_invalid") is None


@pytest.mark.parametrize(
    "thresholds",
    [
        pytest.param({"bgLow": 80, "bgTargetBottom": 80, "bgTargetTop": 180, "bgHigh": 260}, id="equal-low"),
        pytest.param({"bgLow": 55, "bgTargetBottom": 180, "bgTargetTop": 180, "bgHigh": 260}, id="equal-target"),
        pytest.param({"bgLow": 55, "bgTargetBottom": 80, "bgTargetTop": 260, "bgHigh": 260}, id="equal-high"),
        pytest.param({"bgLow": 85, "bgTargetBottom": 80, "bgTargetTop": 180, "bgHigh": 260}, id="inverted-low"),
        pytest.param({"bgLow": 55, "bgTargetBottom": 190, "bgTargetTop": 170, "bgHigh": 260}, id="inverted-target"),
        pytest.param({"bgLow": 55, "bgTargetBottom": 80, "bgTargetTop": 270, "bgHigh": 260}, id="inverted-high"),
    ],
)
async def test_misordered_site_thresholds_all_adjacent_violations(hass, aioclient_mock, thresholds):
    status = deepcopy(STATUS)
    status["settings"]["thresholds"] = thresholds
    entry = _entry(hass, aioclient_mock, status)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    attrs = hass.states.get("sensor.ns_glucose").attributes
    assert "thresholds_mgdl" not in attrs
    assert attrs["thresholds_status"] == "thresholds_invalid"
    assert attrs["alarm_thresholds_mgdl"] is None
    issue = _issue(hass, entry, "thresholds_invalid")
    assert issue is not None
    assert issue.translation_placeholders == {"keys": ", ".join(THRESHOLDS)}

