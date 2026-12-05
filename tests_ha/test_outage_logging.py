"""Exercise outage transitions through the native HA coordinator and entry manager."""

import logging
from unittest.mock import AsyncMock

from homeassistant.config_entries import ConfigEntryState, SOURCE_REAUTH
from homeassistant.const import CONF_API_KEY, CONF_URL, STATE_UNAVAILABLE
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nightscout_extended import coordinator as coordinator_module
from custom_components.nightscout_extended.api import (
    NightscoutAuthError,
    NightscoutClient,
    NightscoutConnectionError,
    NightscoutStatusError,
)
from custom_components.nightscout_extended.const import DOMAIN
from custom_components.nightscout_extended.sgv_history import SGVHistory

from signal_site import TOKEN, URL, _mock_site, _refresh, _state
from test_coordinator_contracts import POLL_TIME, SETTINGS, _issue, _load, _mock_status_site

PRIVATE_DETAIL = (
    "synthetic-patient-marker https://site.example.invalid/?token=synthetic-log-token "
    "synthetic-reading-marker"
)
FETCH_ERROR = f"Error fetching {DOMAIN} data: No Nightscout data source responded successfully"
FETCH_RECOVERY = f"Fetching {DOMAIN} data recovered"
AUTH_ERROR = f"Authentication failed while fetching {DOMAIN} data: Nightscout rejected the token or API secret"


def _warning(source):
    return logging.WARNING, f"Nightscout {source} could not be refreshed"


def _recovery(source):
    return logging.INFO, f"Nightscout {source} recovered"


def _coordinator_records(caplog, *, repairs=()):
    """Read every INFO or higher coordinator record, including HA native output."""
    records = []
    for record in caplog.records:
        if record.name != coordinator_module.__name__ or record.levelno < logging.INFO:
            continue
        message = record.getMessage()
        assert all(part not in message for part in PRIVATE_DETAIL.split())
        if message.partition(":")[0] not in repairs:
            records.append((record.levelno, message))
    return records


def _switchable_failures(monkeypatch, coordinator, failures):
    for group, owner, method in (
        ("calculated values", coordinator.client, "async_get_data"),
        ("treatments", coordinator.client, "async_get_treatments"),
        ("SGV history", coordinator.history, "async_refresh"),
        ("age markers", coordinator.client, "async_get_age_markers"),
    ):
        original = getattr(owner, method)

        async def read(*args, source=group, fetch=original, **kwargs):
            if source in failures:
                raise NightscoutConnectionError(PRIVATE_DETAIL)
            return await fetch(*args, **kwargs)

        monkeypatch.setattr(owner, method, read)


async def _refresh_offline(hass, entry):
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert not entry.runtime_data.last_update_success
    assert _state(hass, "glucose").state == STATE_UNAVAILABLE


async def test_partial_total_and_repeated_outages(hass, aioclient_mock, freezer, monkeypatch, caplog):
    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock, v3=True, v3_reading=POLL_TIME)
    entry = await _load(hass)
    failures = {"treatments", "age markers"}
    _switchable_failures(monkeypatch, entry.runtime_data, failures)
    caplog.set_level(logging.INFO)
    caplog.clear()

    for _ in range(2):
        await _refresh(hass, entry)
        assert _state(hass, "glucose").state == "153"
        assert _state(hass, "last_carbs").state == STATE_UNAVAILABLE
    assert sorted(_coordinator_records(caplog)) == sorted([_warning("treatments"), _warning("age markers")])
    caplog.clear()

    failures.update({"calculated values", "SGV history"})
    for _ in range(2):
        await _refresh_offline(hass, entry)
    assert _coordinator_records(caplog) == [(logging.ERROR, FETCH_ERROR)]
    caplog.clear()

    failures.difference_update({"SGV history", "age markers"})
    for _ in range(2):
        await _refresh(hass, entry)
        assert _state(hass, "glucose").state == "153"
        assert _state(hass, "insulin_on_board").state == STATE_UNAVAILABLE
        assert _state(hass, "last_carbs").state == STATE_UNAVAILABLE
    assert sorted(_coordinator_records(caplog)) == sorted([
        _warning("calculated values"),
        _recovery("age markers"),
        (logging.INFO, FETCH_RECOVERY),
    ])
    caplog.clear()

    failures.clear()
    for _ in range(2):
        await _refresh(hass, entry)
        assert _state(hass, "insulin_on_board").state == "1.35"
        assert _state(hass, "last_carbs").state == "30"
    assert sorted(_coordinator_records(caplog)) == sorted([_recovery("calculated values"), _recovery("treatments")])
    caplog.clear()

    failures.add("treatments")
    await _refresh(hass, entry)
    failures.clear()
    await _refresh(hass, entry)
    assert _coordinator_records(caplog) == [_warning("treatments"), _recovery("treatments")]


async def test_clean_total_outage_has_only_ha_transitions(hass, aioclient_mock, freezer, monkeypatch, caplog):
    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock)
    entry = await _load(hass)
    failures = {"calculated values", "treatments", "SGV history", "age markers"}
    _switchable_failures(monkeypatch, entry.runtime_data, failures)
    caplog.set_level(logging.INFO)
    caplog.clear()

    for _ in range(2):
        await _refresh_offline(hass, entry)
        failures.clear()
        await _refresh(hass, entry)
        assert _state(hass, "glucose").state == "153"
        failures.update({"calculated values", "treatments", "SGV history", "age markers"})
    assert _coordinator_records(caplog) == [(logging.ERROR, FETCH_ERROR), (logging.INFO, FETCH_RECOVERY)] * 2


async def test_current_sgv_waits_until_history_allows_retry(hass, aioclient_mock, freezer, monkeypatch, caplog):
    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock, v3=True, v3_reading=POLL_TIME)
    entry = await _load(hass)
    history = entry.runtime_data.history
    failures = set()
    _switchable_failures(monkeypatch, entry.runtime_data, failures)
    select = AsyncMock(wraps=history.async_select_current, side_effect=NightscoutConnectionError(PRIVATE_DETAIL))
    monkeypatch.setattr(history, "async_select_current", select)
    caplog.set_level(logging.INFO)
    caplog.clear()

    for _ in range(2):
        await _refresh(hass, entry)
        assert _state(hass, "glucose").state == STATE_UNAVAILABLE
        assert _state(hass, "insulin_on_board").state == "1.35"
    failures.add("SGV history")
    await _refresh(hass, entry)
    assert select.await_count == 2
    assert _state(hass, "glucose").state == STATE_UNAVAILABLE
    failures.clear()
    await _refresh(hass, entry)
    assert select.await_count == 3
    assert _state(hass, "glucose").state == STATE_UNAVAILABLE
    select.side_effect = None
    await _refresh(hass, entry)
    assert _state(hass, "glucose").state == "153"
    assert _coordinator_records(caplog) == [
        _warning("current SGV"),
        _warning("SGV history"),
        _recovery("SGV history"),
        _recovery("current SGV"),
    ]


async def test_status_outage_and_repair_validation(hass, aioclient_mock, freezer, monkeypatch, caplog):
    freezer.move_to(POLL_TIME)
    now = 0
    monkeypatch.setattr(coordinator_module, "monotonic", lambda: now)
    _mock_status_site(aioclient_mock, SETTINGS)
    entry = await _load(hass)
    status = AsyncMock(side_effect=[
        NightscoutConnectionError(PRIVATE_DETAIL),
        NightscoutAuthError(PRIVATE_DETAIL, status=403),
        NightscoutStatusError(PRIVATE_DETAIL),
        {"settings": {"units": "synthetic-invalid-unit"}},
        {"settings": SETTINGS},
    ])
    monkeypatch.setattr(entry.runtime_data.client, "async_get_status", status)
    failures = set()
    _switchable_failures(monkeypatch, entry.runtime_data, failures)
    caplog.set_level(logging.INFO)
    caplog.clear()

    now = 300
    await _refresh(hass, entry)
    assert _state(hass, "glucose").attributes["alarm_thresholds_mgdl"] is None
    assert _issue(hass, entry, "status_stale") is None
    await _refresh(hass, entry)
    assert status.await_count == 1
    assert _coordinator_records(caplog) == [_warning("status")]
    caplog.clear()

    failures.update({"calculated values", "treatments", "SGV history", "age markers"})
    await _refresh_offline(hass, entry)
    failures.intersection_update({"treatments"})
    await _refresh(hass, entry)
    assert _state(hass, "last_carbs").state == STATE_UNAVAILABLE
    assert _state(hass, "glucose").attributes["alarm_thresholds_mgdl"] is None
    assert status.await_count == 1
    assert _coordinator_records(caplog) == [
        (logging.ERROR, FETCH_ERROR), _warning("treatments"), (logging.INFO, FETCH_RECOVERY),
    ]
    failures.clear()
    caplog.clear()
    await _refresh(hass, entry)
    assert _coordinator_records(caplog) == [_recovery("treatments")]
    caplog.clear()

    now = 7200
    await _refresh(hass, entry)
    assert _issue(hass, entry, "status_stale") is not None
    for now in (7500, 7800):
        await _refresh(hass, entry)
        assert _issue(hass, entry, "status_units_invalid") is not None
        assert _issue(hass, entry, "status_stale") is not None
        assert _state(hass, "glucose").state == "153"
    repairs = ("status_stale", "status_units_invalid", "thresholds_invalid")
    assert not _coordinator_records(caplog, repairs=repairs)

    now = 8100
    await _refresh(hass, entry)
    assert _issue(hass, entry, "status_units_invalid") is None
    assert _issue(hass, entry, "status_stale") is None
    assert _state(hass, "glucose").attributes["alarm_thresholds_mgdl"] is not None
    assert _coordinator_records(caplog, repairs=repairs) == [_recovery("status")]
    assert "synthetic-invalid-unit" not in caplog.text


async def test_pump_reservoir_outage_only_recovers_on_read(hass, aioclient_mock, freezer, monkeypatch, caplog):
    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock, pump_enabled=True, pump_property={"pump": {"reservoir": 8.25}})
    entry = await _load(hass)
    client = entry.runtime_data.client
    reservoir = AsyncMock(wraps=client.async_get_reservoir, side_effect=NightscoutConnectionError(PRIVATE_DETAIL))
    monkeypatch.setattr(client, "async_get_reservoir", reservoir)
    caplog.set_level(logging.INFO)
    caplog.clear()

    for _ in range(2):
        await _refresh(hass, entry)
        assert _state(hass, "insulin_remaining").state == STATE_UNAVAILABLE
        assert _state(hass, "glucose").state == "153"
    entry.runtime_data.status["settings"]["enable"].remove("pump")
    await _refresh(hass, entry)
    assert reservoir.await_count == 2
    assert _coordinator_records(caplog) == [_warning("pump reservoir")]

    entry.runtime_data.status["settings"]["enable"].append("pump")
    reservoir.side_effect = None
    await _refresh(hass, entry)
    assert _state(hass, "insulin_remaining").state == "8.25"
    assert _coordinator_records(caplog) == [_warning("pump reservoir"), _recovery("pump reservoir")]


async def test_entry_reloads_do_not_leak_outage_state(hass, aioclient_mock, freezer, monkeypatch, caplog):
    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock, v3=True, v3_reading=POLL_TIME)
    first = await _load(hass)
    second = MockConfigEntry(
        domain=DOMAIN, title="Second synthetic site", unique_id="second-synthetic-entry",
        data={CONF_URL: URL, CONF_API_KEY: TOKEN},
    )
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()
    caplog.set_level(logging.INFO)
    caplog.clear()

    failure = AsyncMock(side_effect=NightscoutConnectionError(PRIVATE_DETAIL))
    monkeypatch.setattr(first.runtime_data.client, "async_get_treatments", failure)
    monkeypatch.setattr(second.runtime_data.client, "async_get_treatments", failure)
    await _refresh(hass, first)
    await _refresh(hass, second)
    assert _coordinator_records(caplog) == [_warning("treatments"), _warning("treatments")]
    caplog.clear()

    assert await hass.config_entries.async_unload(first.entry_id)
    assert await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done()
    await _refresh(hass, first)
    await _refresh(hass, second)
    assert not _coordinator_records(caplog)


async def test_initial_total_outage_is_reported_by_ha_entry_manager(hass, aioclient_mock, freezer, monkeypatch, caplog):
    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock, v3=True, v3_reading=POLL_TIME)
    entry = MockConfigEntry(
        domain=DOMAIN, title="Synthetic site", unique_id=URL, data={CONF_URL: URL, CONF_API_KEY: TOKEN},
    )
    entry.add_to_hass(hass)
    failure = AsyncMock(side_effect=NightscoutConnectionError(PRIVATE_DETAIL))
    caplog.set_level(logging.INFO)
    with monkeypatch.context() as failures:
        failures.setattr(NightscoutClient, "async_get_data", failure)
        failures.setattr(NightscoutClient, "async_get_treatments", failure)
        failures.setattr(NightscoutClient, "async_get_age_markers", failure)
        failures.setattr(SGVHistory, "async_refresh", failure)
        assert not await hass.config_entries.async_setup(entry.entry_id)
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert entry.error_reason_translation_key == "nightscout_update_failed"
        assert not _coordinator_records(caplog, repairs=("thresholds_invalid",))
        assert "No Nightscout data source responded successfully" in caplog.text
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert not _coordinator_records(caplog, repairs=("thresholds_invalid",))
    assert PRIVATE_DETAIL not in caplog.text


async def test_native_reauth_transition_keeps_private_exceptions_out(
    hass, aioclient_mock, freezer, monkeypatch, caplog,
):
    freezer.move_to(POLL_TIME)
    _mock_site(aioclient_mock)
    entry = await _load(hass)
    caplog.set_level(logging.INFO)
    caplog.clear()
    monkeypatch.setattr(entry.runtime_data.client, "async_get_treatments", AsyncMock(
        side_effect=NightscoutAuthError(PRIVATE_DETAIL, status=401),
    ))
    await _refresh_offline(hass, entry)
    assert _coordinator_records(caplog) == [(logging.ERROR, AUTH_ERROR)]
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    hass.config_entries.flow.async_abort(flow["flow_id"])
