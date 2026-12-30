"""Exercise polling and timer boundaries through Home Assistant state and Repairs."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_URL, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity_platform import async_get_platforms
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.nightscout_extended import coordinator as coordinator_module
from custom_components.nightscout_extended.api import (
    NightscoutAuthError,
    NightscoutClient,
    NightscoutConnectionError,
)
from custom_components.nightscout_extended.const import DOMAIN
from custom_components.nightscout_extended.diagnostics import async_get_config_entry_diagnostics
from custom_components.nightscout_extended.sgv_history import SGVHistory
from signal_site import (
    FORECAST,
    LEGACY_TREATMENTS,
    PROPERTIES,
    READING,
    TOKEN,
    TREATMENTS_V1,
    URL,
    VERSION,
    _mock_disabled_ages,
    _mock_site,
    _mock_v1_sgv,
    _ms,
    _refresh,
    _state,
)

POLL_TIME = "2026-01-08T12:27:00+00:00"
STATUS_PATH = f"{URL}/api/v1/status.json"
THRESHOLDS = {"bgLow": 55, "bgTargetBottom": 80, "bgTargetTop": 180, "bgHigh": 260}
SETTINGS = {
    "units": "mg/dl",
    "thresholds": THRESHOLDS,
    "alarmUrgentLow": True,
    "alarmLow": True,
    "alarmHigh": True,
    "alarmUrgentHigh": True,
}


def _entry(hass, *, options=None):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=URL, title="Parity Site",
        data={CONF_URL: URL, CONF_API_KEY: TOKEN}, options=options,
    )
    entry.add_to_hass(hass)
    return entry


async def _load(hass, *, options=None):
    entry = _entry(hass, options=options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _issue(hass, entry, reason):
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{reason}_{entry.entry_id}")


def _mock_status_site(mocker, settings):
    """Replace the site's HTTP responses, including its single status route."""
    mocker.clear_requests()
    mocker.get(STATUS_PATH, json={"settings": settings})
    mocker.get(f"{URL}{VERSION}", status=404)
    properties = {"bgnow": {"last": 153, "mills": _ms(READING)}}
    mocker.get(f"{URL}/api/v2/properties/bgnow", json=properties)
    mocker.get(f"{URL}{PROPERTIES}", json=properties)
    mocker.get(f"{URL}{TREATMENTS_V1}", json=[])
    _mock_disabled_ages(mocker)
    _mock_v1_sgv(mocker)


async def test_malformed_status_response_clears_chart_limits_until_recovery(
    hass, aioclient_mock, freezer, monkeypatch,
):
    freezer.move_to(POLL_TIME)
    now = 0
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: now)
    _mock_status_site(aioclient_mock, SETTINGS)
    entry = await _load(hass)
    canonical = _state(hass, "glucose").attributes["thresholds_mgdl"]

    _mock_status_site(aioclient_mock, [])
    now += 300
    await _refresh(hass, entry)
    reading = _state(hass, "glucose")
    assert reading.state == "153"
    assert reading.attributes["thresholds_status"] == "thresholds_invalid"
    assert reading.attributes["alarm_thresholds_mgdl"] is None
    assert _issue(hass, entry, "thresholds_invalid") is not None
    assert _issue(hass, entry, "status_units_invalid") is not None

    _mock_status_site(aioclient_mock, SETTINGS)
    now += 300
    await _refresh(hass, entry)
    assert _state(hass, "glucose").attributes["thresholds_mgdl"] == canonical
    assert _issue(hass, entry, "thresholds_invalid") is None
    assert _issue(hass, entry, "status_units_invalid") is None


def test_threshold_outside_float_range_is_rejected():
    assert coordinator_module.finite_threshold_mgdl(10**400) is None
    assert coordinator_module.finite_threshold_mgdl(1e308) == 1e308


async def test_out_of_range_timeago_deadline_preserves_urgent_display(hass, aioclient_mock, freezer):
    freezer.move_to(POLL_TIME)
    _mock_status_site(aioclient_mock, {
        **SETTINGS,
        "alarmTimeagoWarn": True,
        "alarmTimeagoWarnMins": "1e308",
        "alarmTimeagoUrgent": True,
        "alarmTimeagoUrgentMins": 20,
    })
    await _load(hass)
    reading = _state(hass, "glucose")
    assert reading.state == "153"
    assert reading.attributes["timeago_warn_minutes"] == 1e308
    assert reading.attributes["timeago"] == "urgent"


async def test_invalid_saved_override_disables_alarm_but_keeps_chart_limits(hass, aioclient_mock, freezer):
    freezer.move_to(POLL_TIME)
    _mock_status_site(aioclient_mock, SETTINGS)
    await _load(hass, options={"alarm_urgent_low_mgdl": 0})
    attrs = _state(hass, "glucose").attributes
    assert attrs["thresholds_mgdl"] == {"urgent_low": 55, "low": 80, "high": 180, "urgent_high": 260}
    assert attrs["alarm_thresholds_mgdl"] is None


async def test_treatment_repair_and_cached_diagnostics_survive_outage_until_empty_poll(
    hass, aioclient_mock, freezer, monkeypatch,
):
    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock)
    fetch = AsyncMock(side_effect=[
        [LEGACY_TREATMENTS[0], None],
        NightscoutConnectionError("synthetic treatment outage"),
        [],
    ])
    monkeypatch.setattr(NightscoutClient, "_async_get_treatment_rows", fetch)
    entry = await _load(hass)
    initial = await async_get_config_entry_diagnostics(hass, entry)
    assert initial["treatment_issues"] == {"treatment_time_invalid": 1}
    assert initial["values_present"]["treatments"] is True
    assert _issue(hass, entry, "malformed_treatments") is not None
    assert _state(hass, "last_carbs").state == "30"

    await _refresh(hass, entry)
    assert _state(hass, "last_carbs").state == STATE_UNAVAILABLE
    assert _state(hass, "glucose").state == "153"
    offline = await async_get_config_entry_diagnostics(hass, entry)
    assert offline["treatment_issues"] == initial["treatment_issues"]
    assert offline["values_present"]["treatments"] is True
    assert _issue(hass, entry, "malformed_treatments") is not None

    await _refresh(hass, entry)
    assert _state(hass, "last_carbs").state == STATE_UNKNOWN
    recovered = await async_get_config_entry_diagnostics(hass, entry)
    assert recovered["treatment_issues"] == {}
    assert recovered["values_present"]["treatments"] is False
    assert _issue(hass, entry, "malformed_treatments") is None


async def test_treatment_failure_on_initial_poll_leaves_no_cached_values(hass, aioclient_mock, freezer, monkeypatch):
    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock)
    monkeypatch.setattr(NightscoutClient, "async_get_treatments", AsyncMock(
        side_effect=NightscoutConnectionError("synthetic first treatment poll failure"),
    ))
    entry = await _load(hass)
    assert _state(hass, "glucose").state == "153"
    assert _state(hass, "last_carbs").state == STATE_UNAVAILABLE
    report = await async_get_config_entry_diagnostics(hass, entry)
    assert report["treatment_issues"] == {}
    assert report["values_present"]["treatments"] is False


@pytest.mark.parametrize(("owner", "method"), [
    pytest.param(NightscoutClient, "async_get_treatments", id="treatments"),
    pytest.param(SGVHistory, "async_select_current", id="current-sgv"),
])
async def test_forbidden_required_read_during_setup_requests_reauth(
    hass, aioclient_mock, freezer, monkeypatch, owner, method,
):
    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock, v3=True, v3_reading=POLL_TIME)
    monkeypatch.setattr(owner, method, AsyncMock(side_effect=NightscoutAuthError("denied", status=403)))
    entry = _entry(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert hass.states.get("sensor.parity_site_glucose") is None
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert flow["context"]["entry_id"] == entry.entry_id
    hass.config_entries.flow.async_abort(flow["flow_id"])


async def test_current_sgv_read_failure_is_scoped_and_recovers(hass, aioclient_mock, freezer, monkeypatch, caplog):
    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock, v3=True, v3_reading=POLL_TIME)
    entry = await _load(hass)
    assert _state(hass, "glucose").state == "153"
    with monkeypatch.context() as failures:
        failures.setattr(entry.runtime_data.history, "async_select_current", AsyncMock(side_effect=[
            NightscoutAuthError("denied", status=403),
            NightscoutConnectionError("synthetic current SGV outage"),
        ]))
        for _ in range(2):
            await _refresh(hass, entry)
            assert _state(hass, "glucose").state == STATE_UNAVAILABLE
            assert _state(hass, "insulin_on_board").state == "1.35"
            assert _state(hass, "last_carbs").state == "30"
    assert caplog.text.count("Nightscout current SGV could not be refreshed") == 1
    await _refresh(hass, entry)
    assert _state(hass, "glucose").state == "153"


async def test_unexpected_child_read_error_reaches_ha_update_boundary(hass, aioclient_mock, freezer, monkeypatch):
    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock)
    entry = await _load(hass)
    coordinator = entry.runtime_data
    error = RuntimeError("synthetic client implementation error")
    with monkeypatch.context() as failures:
        failures.setattr(coordinator.client, "async_get_age_markers", AsyncMock(side_effect=error))
        await coordinator.async_refresh()
        assert coordinator.last_exception is error
        assert not coordinator.last_update_success
        assert _state(hass, "glucose").state == STATE_UNAVAILABLE
    await _refresh(hass, entry)
    assert _state(hass, "glucose").state == "153"


async def test_forecast_expires_at_utc_deadline_without_new_measurement(hass, aioclient_mock, freezer):
    deadline, later = (datetime.fromisoformat(time) for time, _ in FORECAST)
    freezer.move_to(deadline - timedelta(seconds=3))
    _mock_site(aioclient_mock)
    entry = await _load(hass)
    assert _state(hass, "forecast_in_15_minutes").state == "207"
    assert _state(hass, "forecast_in_30_minutes").state == "231"
    calls = len(aioclient_mock.mock_calls)

    freezer.move_to(deadline)
    async_fire_time_changed(hass, deadline)
    await hass.async_block_till_done()
    forecast = _state(hass, "forecast_in_15_minutes")
    assert forecast.state == STATE_UNKNOWN
    assert forecast.attributes["source_time"] == READING
    assert forecast.attributes["forecast_time"] == deadline.isoformat()
    assert _state(hass, "forecast_in_30_minutes").attributes["forecast_time"] == later.isoformat()
    assert _state(hass, "glucose").state == "153"
    assert len(aioclient_mock.mock_calls) == calls
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_reservoir_without_source_metadata_then_unavailable(hass, aioclient_mock, freezer):
    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock, pump_enabled=True, pump_property={"pump": {"reservoir": 8.25}})
    entry = await _load(hass)
    reading = _state(hass, "insulin_remaining")
    assert reading.state == "8.25"
    assert "source_time" not in reading.attributes and "uploader" not in reading.attributes

    _mock_site(aioclient_mock, pump_enabled=True)
    await _refresh(hass, entry)
    assert _state(hass, "insulin_remaining").state == STATE_UNAVAILABLE
    [sensor] = [
        platform.entities[reading.entity_id]
        for platform in async_get_platforms(hass, DOMAIN)
        if reading.entity_id in platform.entities
    ]
    assert sensor.extra_state_attributes == {}


async def test_expired_forecast_30_clears_points_and_keeps_timestamps(hass, aioclient_mock, freezer):
    _, later = (datetime.fromisoformat(time) for time, _ in FORECAST)
    freezer.move_to(later - timedelta(seconds=3))
    _mock_site(aioclient_mock)
    entry = await _load(hass)
    assert len(_state(hass, "forecast_in_30_minutes").attributes["forecast"]) == len(FORECAST)

    freezer.move_to(later)
    async_fire_time_changed(hass, later)
    await hass.async_block_till_done()
    forecast = _state(hass, "forecast_in_30_minutes")
    assert forecast.state == STATE_UNKNOWN
    assert forecast.attributes["forecast"] == []
    assert forecast.attributes["source_time"] == READING
    assert forecast.attributes["forecast_time"] == later.isoformat()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_misordered_site_thresholds_fail_closed_unless_override_restores_order(
    hass, aioclient_mock, freezer,
):
    freezer.move_to(POLL_TIME)
    inverted = {**THRESHOLDS, "bgTargetBottom": 190, "bgTargetTop": 170}
    _mock_status_site(aioclient_mock, {**SETTINGS, "thresholds": inverted})
    entry = await _load(hass)
    attrs = _state(hass, "glucose").attributes
    assert "thresholds_mgdl" not in attrs
    assert attrs["thresholds_status"] == "thresholds_invalid"
    assert attrs["alarm_thresholds_mgdl"] is None
    assert _issue(hass, entry, "thresholds_invalid") is not None
    assert await hass.config_entries.async_unload(entry.entry_id)

    hass.config_entries.async_update_entry(entry, options={"alarm_low_mgdl": 80})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    overridden = _state(hass, "glucose").attributes
    assert "thresholds_mgdl" not in overridden
    assert overridden["thresholds_status"] == "thresholds_invalid"
    assert overridden["alarm_thresholds_mgdl"] == {
        "urgent_low": 55.0, "low": 80.0, "high": 170.0, "urgent_high": 260.0,
    }


async def test_local_sgv_storage_error_reports_repair_and_recovers(
    hass, aioclient_mock, freezer, monkeypatch, caplog,
):
    from custom_components.nightscout_extended.sgv_history import SGVStorageError

    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock, v3=True, v3_reading=POLL_TIME)
    entry = await _load(hass)
    history = entry.runtime_data.history
    caplog.clear()

    with monkeypatch.context() as failures:
        failures.setattr(history, "async_refresh", AsyncMock(side_effect=SGVStorageError("synthetic disk error")))
        await _refresh(hass, entry)
        assert _state(hass, "glucose").state == STATE_UNAVAILABLE
        assert _state(hass, "insulin_on_board").state == "1.35"
        assert _issue(hass, entry, "sgv_storage_error") is not None
        assert "Nightscout local SGV storage could not be refreshed" in caplog.text
        assert "Nightscout SGV history could not be refreshed" not in caplog.text

    with monkeypatch.context() as failures:
        failures.setattr(
            history, "async_select_current", AsyncMock(side_effect=SGVStorageError("synthetic read error")),
        )
        await _refresh(hass, entry)
        assert _state(hass, "glucose").state == STATE_UNAVAILABLE
        assert _issue(hass, entry, "sgv_storage_error") is not None

    await _refresh(hass, entry)
    assert _state(hass, "glucose").state == "153"
    assert _issue(hass, entry, "sgv_storage_error") is None
    assert "Nightscout local SGV storage recovered" in caplog.text

    # Total outage including local storage still surfaces the Repairs issue.
    with monkeypatch.context() as failures:
        failures.setattr(history, "async_refresh", AsyncMock(side_effect=SGVStorageError("synthetic disk error")))
        failures.setattr(
            entry.runtime_data.client, "async_get_data", AsyncMock(side_effect=NightscoutConnectionError("down")),
        )
        failures.setattr(
            entry.runtime_data.client, "async_get_treatments",
            AsyncMock(side_effect=NightscoutConnectionError("down")),
        )
        failures.setattr(
            entry.runtime_data.client, "async_get_age_markers",
            AsyncMock(side_effect=NightscoutConnectionError("down")),
        )
        await entry.runtime_data.async_refresh()
        assert not entry.runtime_data.last_update_success
        assert _issue(hass, entry, "sgv_storage_error") is not None


@pytest.mark.parametrize(
    ("warn", "urgent", "exp_15_at", "exp_30_at"),
    [
        pytest.param(
            False, False,
            "2026-01-08T12:15:02+00:00", "2026-01-08T12:30:02+00:00",
            id="neither",
        ),
        pytest.param(
            True, False,
            "2026-01-08T12:10:00.001000+00:00", "2026-01-08T12:10:00.001000+00:00",
            id="warn-only",
        ),
        pytest.param(
            False, True,
            "2026-01-08T12:15:02+00:00", "2026-01-08T12:20:00.001000+00:00",
            id="urgent-only",
        ),
        pytest.param(
            True, True,
            "2026-01-08T12:10:00.001000+00:00", "2026-01-08T12:10:00.001000+00:00",
            id="both",
        ),
    ],
)
async def test_forecast_expiry_timeago_all_4_flag_combinations(
    hass, aioclient_mock, freezer, warn, urgent, exp_15_at, exp_30_at,
):
    deadline_15 = datetime.fromisoformat(exp_15_at)
    deadline_30 = datetime.fromisoformat(exp_30_at)
    start = min(deadline_15, deadline_30) - timedelta(milliseconds=1)
    freezer.move_to(start)
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        STATUS_PATH,
        json={
            "settings": {
                **SETTINGS,
                "alarmTimeagoWarn": warn,
                "alarmTimeagoWarnMins": 10,
                "alarmTimeagoUrgent": urgent,
                "alarmTimeagoUrgentMins": 20,
            }
        },
    )
    aioclient_mock.get(f"{URL}{VERSION}", status=404)
    props = {
        "bgnow": {"last": 153, "mills": _ms(READING)},
        "ar2": {"forecast": {"predicted": [{"mills": _ms(t), "mgdl": bg} for t, bg in FORECAST]}},
    }
    aioclient_mock.get(f"{URL}/api/v2/properties/bgnow", json={"bgnow": props["bgnow"]})
    aioclient_mock.get(f"{URL}{PROPERTIES}", json=props)
    aioclient_mock.get(f"{URL}{TREATMENTS_V1}", json=[])
    _mock_disabled_ages(aioclient_mock)
    _mock_v1_sgv(aioclient_mock)

    entry = await _load(hass)
    assert _state(hass, "forecast_in_15_minutes").state == "207"
    assert _state(hass, "forecast_in_30_minutes").state == "231"
    assert len(_state(hass, "forecast_in_30_minutes").attributes["forecast"]) == len(FORECAST)

    freezer.move_to(deadline_15)
    async_fire_time_changed(hass, deadline_15)
    await hass.async_block_till_done()
    assert _state(hass, "forecast_in_15_minutes").state == STATE_UNKNOWN
    if deadline_30 == deadline_15:
        fc30 = _state(hass, "forecast_in_30_minutes")
        assert fc30.state == STATE_UNKNOWN
        assert fc30.attributes["forecast"] == []
    else:
        fc30_before = _state(hass, "forecast_in_30_minutes")
        assert fc30_before.state == "231"
        assert len(fc30_before.attributes["forecast"]) == len(FORECAST)

        freezer.move_to(deadline_30 - timedelta(milliseconds=1))
        async_fire_time_changed(hass, deadline_30 - timedelta(milliseconds=1))
        await hass.async_block_till_done()
        assert _state(hass, "forecast_in_30_minutes").state == "231"

        freezer.move_to(deadline_30)
        async_fire_time_changed(hass, deadline_30)
        await hass.async_block_till_done()
        fc30_after = _state(hass, "forecast_in_30_minutes")
        assert fc30_after.state == STATE_UNKNOWN
        assert fc30_after.attributes["forecast"] == []

    assert await hass.config_entries.async_unload(entry.entry_id)

