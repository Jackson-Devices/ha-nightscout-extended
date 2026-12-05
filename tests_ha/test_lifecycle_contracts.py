"""Home Assistant lifecycle and registered service contracts."""

from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_API_KEY, CONF_URL, STATE_UNAVAILABLE, EntityStateAttribute
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_platform as ep, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nightscout_extended import async_unload_entry
from custom_components.nightscout_extended.api import NightscoutConnectionError
from custom_components.nightscout_extended.calendar import NightscoutTreatmentsCalendar
from custom_components.nightscout_extended.const import DOMAIN, SERVICE_GET_GLUCOSE_HISTORY

from signal_site import CALENDAR, READING, TOKEN, URL, _mock_site

GLUCOSE = "sensor.parity_site_glucose"
START = READING
END = "2026-01-08T12:10:00+00:00"
TREATMENTS = (
    {"_id": "ends-at-start", "created_at": "2026-01-08T12:50:00Z", "duration": 10},
    {"_id": "overlaps-start", "created_at": "2026-01-08T12:55:00Z", "duration": 8},
    {"_id": "point-inside", "created_at": "2026-01-08T13:15:00Z"},
    {"_id": "starts-at-end", "created_at": "2026-01-08T13:30:00Z"},
)


@pytest.fixture
async def loaded_entry(hass, aioclient_mock, freezer):
    freezer.move_to(END)
    _mock_site(aioclient_mock, v3=True, treatments=TREATMENTS)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=URL, title="Parity Site",
        data={CONF_URL: URL, CONF_API_KEY: TOKEN},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _history(hass: HomeAssistant, data: dict, *, user_id: str | None = None):
    return await hass.services.async_call(
        DOMAIN, SERVICE_GET_GLUCOSE_HISTORY, data, blocking=True,
        return_response=True, context=Context(user_id=user_id),
    )


def _history_data(**overrides):
    return {"entity_id": GLUCOSE, "start": START, "end": END} | overrides


async def test_rejected_site_requests_reauthentication_without_loading_entities(hass, aioclient_mock):
    url = "https://rejected.example.invalid"
    aioclient_mock.get(f"{url}/api/v1/status.json", status=401)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=url, title="Rejected", data={CONF_URL: url})
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    assert hass.states.get("sensor.rejected_glucose") is None
    assert hass.states.get("calendar.rejected_treatments") is None
    assert any(
        flow["context"].get("source") == config_entries.SOURCE_REAUTH
        and flow["context"].get("entry_id") == entry.entry_id
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    )


async def test_failed_platform_unload_keeps_the_coordinator_running(hass, loaded_entry, monkeypatch):
    coordinator = loaded_entry.runtime_data
    shutdown = AsyncMock(wraps=coordinator.async_shutdown)
    monkeypatch.setattr(coordinator, "async_shutdown", shutdown)
    before = await _history(hass, _history_data())
    assert before["readings"]
    entity_ids = (GLUCOSE, CALENDAR)
    states = {entity_id: hass.states.get(entity_id).state for entity_id in entity_ids}

    with monkeypatch.context() as platform_failure:
        platform_failure.setattr(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=False))
        assert not await async_unload_entry(hass, loaded_entry)

    shutdown.assert_not_awaited()
    assert loaded_entry.state is config_entries.ConfigEntryState.LOADED
    assert {platform.domain for platform in ep.async_get_platforms(hass, DOMAIN)} == {"sensor", "calendar"}
    assert {entity_id: hass.states.get(entity_id).state for entity_id in entity_ids} == states
    assert await _history(hass, _history_data()) == before

    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    shutdown.assert_awaited_once()
    assert loaded_entry.state is config_entries.ConfigEntryState.NOT_LOADED
    assert not ep.async_get_platforms(hass, DOMAIN)
    registry = er.async_get(hass)
    for entity_id in entity_ids:
        assert registry.async_get(entity_id).config_entry_id == loaded_entry.entry_id
        state = hass.states.get(entity_id)
        assert state.state == STATE_UNAVAILABLE
        assert state.attributes[EntityStateAttribute.RESTORED] is True


@pytest.mark.parametrize(
    ("overrides", "key"),
    [
        pytest.param({"extra": True}, "glucose_history_invalid_fields", id="extra-key"),
        pytest.param({"entity_id": [GLUCOSE]}, "glucose_history_invalid_entity", id="multiple-target-form"),
        pytest.param({"entity_id": "not_an_entity_id"}, "glucose_history_invalid_entity", id="invalid-entity-id"),
        pytest.param({"entity_id": "sensor.unregistered"}, "glucose_history_invalid_entity", id="missing-registry"),
        pytest.param({"start": "invalid"}, "glucose_history_invalid_time", id="invalid-iso-time"),
        pytest.param({"start": "0001-01-01T00:00:00+01:00"}, "glucose_history_invalid_time", id="utc-overflow"),
        pytest.param({"end": START}, "glucose_history_end_before_start", id="non-increasing-range"),
    ],
)
async def test_history_rejects_invalid_inputs(hass, loaded_entry, overrides, key):
    with pytest.raises(ServiceValidationError) as caught:
        await _history(hass, _history_data(**overrides))
    assert caught.value.translation_domain == DOMAIN
    assert caught.value.translation_key == key


@pytest.mark.parametrize("active", [None, False], ids=["missing-user", "inactive-user"])
async def test_history_rejects_missing_or_inactive_auth_user(hass, loaded_entry, hass_admin_user, monkeypatch, active):
    user_id = "fixture-missing-user"
    if active is False:
        monkeypatch.setattr(hass_admin_user, "is_active", False)
        user_id = hass_admin_user.id

    with pytest.raises(Unauthorized):
        await _history(hass, _history_data(), user_id=user_id)


async def test_history_accepts_aware_datetime(hass, loaded_entry):
    baseline = await _history(hass, _history_data())
    assert [reading["sgv"] for reading in baseline["readings"]] == [153]
    start = datetime.fromisoformat("2026-01-08T07:00:00-05:00")
    assert await _history(hass, _history_data(start=start)) == baseline


@pytest.mark.parametrize(
    ("failure_type", "expected_type", "key", "message"),
    [
        pytest.param(
            OSError, HomeAssistantError, "glucose_history_read_failed",
            "Could not read glucose history", id="storage-read",
        ),
        pytest.param(
            ValueError, ServiceValidationError, "glucose_history_invalid_range",
            "The glucose history range is invalid", id="invalid-range",
        ),
        pytest.param(
            OverflowError, ServiceValidationError, "glucose_history_invalid_range",
            "The glucose history range is invalid", id="range-overflow",
        ),
    ],
)
async def test_history_classifies_and_translates_range_failures(
    hass, loaded_entry, monkeypatch, failure_type, expected_type, key, message,
):
    failure = failure_type("synthetic private range diagnostic")
    monkeypatch.setattr(loaded_entry.runtime_data.history, "async_range", AsyncMock(side_effect=failure))
    with pytest.raises(expected_type) as caught:
        await _history(hass, _history_data())
    assert type(caught.value) is expected_type
    assert caught.value.translation_domain == DOMAIN
    assert caught.value.translation_key == key
    assert str(caught.value) == message
    assert caught.value.__cause__ is failure


async def test_calendar_returns_only_treatments_overlapping_the_requested_window(hass, loaded_entry):
    calendar = NightscoutTreatmentsCalendar(loaded_entry.runtime_data)
    start = datetime.fromisoformat("2026-01-08T13:00:00Z")
    end = datetime.fromisoformat("2026-01-08T13:30:00Z")
    events = await calendar.async_get_events(hass, start, end)

    assert [(event.uid, event.start.isoformat(), event.end.isoformat()) for event in events] == [
        ("overlaps-start", "2026-01-08T12:55:00+00:00", "2026-01-08T13:03:00+00:00"),
        ("point-inside", "2026-01-08T13:15:00+00:00", "2026-01-08T13:20:00+00:00"),
    ]


async def test_calendar_distinguishes_an_empty_range_from_a_failed_read(hass, loaded_entry, monkeypatch, caplog):
    coordinator = loaded_entry.runtime_data
    calendar = NightscoutTreatmentsCalendar(coordinator)
    start, end = datetime.fromisoformat(START), datetime.fromisoformat(END)
    assert await calendar.async_get_events(hass, start, end) == []

    monkeypatch.setattr(
        coordinator.client, "_protected_v3",
        AsyncMock(side_effect=NightscoutConnectionError("synthetic calendar transport failure")),
    )
    with pytest.raises(HomeAssistantError) as caught:
        await calendar.async_get_events(hass, start, end)

    assert caught.value.translation_domain == DOMAIN
    assert caught.value.translation_key == "calendar_read_failed"
    assert caught.value.generate_message
    assert "Nightscout calendar read failed (calendar_read_failed)" in caplog.text
    assert "synthetic calendar transport failure" not in caplog.text
    assert hass.states.get(CALENDAR).state == "off"
