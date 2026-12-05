"""Verify user-facing errors at Home Assistant's action and setup boundaries."""

from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import ConfigEntryState, SOURCE_REAUTH
from homeassistant.const import CONF_URL
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.translation import async_get_translations
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nightscout_extended.api import NightscoutAuthError, NightscoutClient, NightscoutConnectionError
from custom_components.nightscout_extended.const import DOMAIN, SERVICE_GET_GLUCOSE_HISTORY
from custom_components.nightscout_extended.sgv_history import SGVHistory

from signal_site import READING, URL, _mock_site


def _add_entry(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=URL, title="Parity Site", data={CONF_URL: URL})
    entry.add_to_hass(hass)
    return entry


async def test_glucose_history_action_loads_its_exception_translation(hass):
    assert await async_setup_component(hass, DOMAIN, {})
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            DOMAIN, SERVICE_GET_GLUCOSE_HISTORY, {}, blocking=True, return_response=True,
        )

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "glucose_history_invalid_fields"
    assert raised.value.generate_message
    messages = await async_get_translations(hass, "en", "exceptions", {DOMAIN})
    assert messages[f"component.{DOMAIN}.exceptions.glucose_history_invalid_fields.message"] == (
        "Specify one glucose entity, a start time, and an end time."
    )


async def test_unloaded_entry_has_translatable_glucose_history_error(hass, aioclient_mock):
    _mock_site(aioclient_mock)
    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)

    data = {"entity_id": "sensor.parity_site_glucose", "start": READING, "end": "2026-01-08T12:10:00+00:00"}
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            DOMAIN, SERVICE_GET_GLUCOSE_HISTORY, data, blocking=True, return_response=True,
        )
    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "glucose_history_entry_unavailable"


@pytest.mark.parametrize("during_status", [True, False], ids=["status", "first-update"])
async def test_auth_error_retains_translation_and_reauth_context(hass, aioclient_mock, monkeypatch, during_status):
    _mock_site(aioclient_mock)
    method = "async_get_status" if during_status else "async_get_treatments"
    detail = "synthetic private authentication detail"
    monkeypatch.setattr(NightscoutClient, method, AsyncMock(side_effect=NightscoutAuthError(detail, status=401)))
    entry = _add_entry(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.error_reason_translation_domain == DOMAIN
    assert entry.error_reason_translation_key == "auth_failed"
    assert entry.reason == "Nightscout rejected the token or API secret"
    assert detail not in entry.reason
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert flow["context"]["entry_id"] == entry.entry_id
    hass.config_entries.flow.async_abort(flow["flow_id"])


@pytest.mark.parametrize("during_status", [True, False], ids=["status", "all-sources"])
async def test_connection_failure_retains_translation_and_retry(hass, aioclient_mock, monkeypatch, during_status):
    _mock_site(aioclient_mock)
    detail = "synthetic private transport detail"
    failure = AsyncMock(side_effect=NightscoutConnectionError(detail))
    if during_status:
        monkeypatch.setattr(NightscoutClient, "async_get_status", failure)
        key, message = "nightscout_unreachable", "Could not reach Nightscout"
    else:
        monkeypatch.setattr(NightscoutClient, "async_get_data", failure)
        monkeypatch.setattr(NightscoutClient, "async_get_treatments", failure)
        monkeypatch.setattr(NightscoutClient, "async_get_age_markers", failure)
        monkeypatch.setattr(SGVHistory, "async_refresh", failure)
        key, message = "nightscout_update_failed", "No Nightscout data source responded successfully"
    entry = _add_entry(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_domain == DOMAIN
    assert entry.error_reason_translation_key == key
    assert entry.reason == message
    assert detail not in entry.reason
