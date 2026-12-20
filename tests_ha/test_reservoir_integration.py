"""Exercise the stock pump property through Home Assistant entry setup."""

from datetime import datetime
import json

import pytest
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from custom_components.nightscout_extended.diagnostics import async_get_config_entry_diagnostics
from signal_site import CALENDAR, URL, _configure, _mock_site, _refresh, _state

DEVICE_A = "openaps://Fixture A"
DEVICE_B = "openaps://Fixture B"


def _native_pump(device, units, *, upload, pump_clock=None):
    mills = int(datetime.fromisoformat(upload).timestamp() * 1000)
    when = datetime.fromisoformat(pump_clock or upload)
    pump = {"reservoir": units}
    if pump_clock is not None:
        pump["clock"] = pump_clock
    return {
        "device": device, "mills": mills, "clockMills": int(when.timestamp() * 1000),
        "pump": pump, "data": {"reservoir": {"value": units}},
    }


@pytest.mark.parametrize("v3", [False, True], ids=["legacy", "v3"])
async def test_reads_each_native_pump_winner_and_isolates_optional_failure(hass, aioclient_mock, freezer, v3):
    freezer.move_to("2026-01-08T12:01:00+00:00")
    # The stock plugin can retain a stale pump clock while the upload is in its
    # configured window. It has already ranked the winning row across uploaders.
    older = _native_pump(
        DEVICE_A, 0, upload="2026-01-08T10:25:00+00:00", pump_clock="2026-01-08T10:10:00+00:00",
    )
    _mock_site(aioclient_mock, v3=v3, pump_enabled=True, pump_property=older)
    entry = await _configure(hass)
    try:
        reading = _state(hass, "insulin_remaining")
        assert reading.state == "0"
        assert reading.attributes["unit_of_measurement"] == "U"
        assert reading.attributes["source_time"] == "2026-01-08T10:10:00+00:00"
        assert reading.attributes["uploader"] == DEVICE_A
        assert er.async_get(hass).async_get(reading.entity_id).unique_id == f"{URL}_insulin_remaining"

        # A different uploader can win the next stock poll. With no pump.clock,
        # the server's clockMills already records the upload-time fallback.
        newer = _native_pump(DEVICE_B, 8.25, upload="2026-01-08T12:00:59+00:00")
        _mock_site(aioclient_mock, v3=v3, pump_enabled=True, pump_property=newer)
        await _refresh(hass, entry)
        reading = _state(hass, "insulin_remaining")
        assert reading.state == "8.25"
        assert reading.attributes["source_time"] == "2026-01-08T12:00:59+00:00"
        assert reading.attributes["uploader"] == DEVICE_B
        diagnostics = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
        assert DEVICE_A not in diagnostics and DEVICE_B not in diagnostics

        flow = await hass.config_entries.options.async_init(entry.entry_id)
        assert flow["type"] is FlowResultType.FORM
        assert all(key.schema != "reservoir_uploader" for key in flow["data_schema"].schema)

        for pump, status in ((None, 200), ({"data": {"reservoir": {"display": "50+ U"}}}, 200), (None, 403)):
            _mock_site(aioclient_mock, v3=v3, pump_enabled=True, pump_property=pump, pump_status=status)
            await _refresh(hass, entry)
            reading = _state(hass, "insulin_remaining")
            assert reading.state == STATE_UNAVAILABLE
            assert "source_time" not in reading.attributes and "uploader" not in reading.attributes
            assert _state(hass, "glucose").state == "153"
            assert hass.states.get(CALENDAR).state != STATE_UNAVAILABLE

        response = await hass.services.async_call(
            "calendar", "get_events",
            {
                "entity_id": CALENDAR,
                "start_date_time": "2026-01-08T12:00:00+00:00",
                "end_date_time": "2026-01-08T12:30:00+00:00",
            },
            blocking=True, return_response=True,
        )
        assert len(response[CALENDAR]["events"]) == 2
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_disabled_pump_plugin_leaves_reservoir_unavailable(hass, aioclient_mock, freezer):
    freezer.move_to("2026-01-08T12:01:00+00:00")
    # No response is installed for the pump route when the plugin is disabled.
    _mock_site(aioclient_mock)
    entry = await _configure(hass)
    try:
        assert _state(hass, "insulin_remaining").state == STATE_UNAVAILABLE
        assert _state(hass, "glucose").state == "153"
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)
