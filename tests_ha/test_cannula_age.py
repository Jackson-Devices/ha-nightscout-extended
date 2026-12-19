"""Exercise the stock cannula age entity in both collection modes."""

from time import time

import pytest
from homeassistant.const import STATE_UNKNOWN
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from signal_site import (
    BEARER,
    EXCHANGE,
    PROPERTIES,
    TREATMENTS_V1,
    TREATMENTS_V3,
    URL,
    VERSION,
    _configure,
    _entity_ids,
    _mock_v1_sgv,
    _mock_v3_sgv,
    _ms,
    _refresh,
    _state,
)

NOW = "2026-01-08T17:00:00+00:00"
CHANGE = "2026-01-06T07:00:00+02:00"
CHANGE_UTC = "2026-01-06T05:00:00+00:00"
NEW_INSULIN = "2026-01-08T15:00:00+00:00"


def _mock_site(mocker, reported, *, v3):
    mocker.get(f"{URL}/api/v1/status.json", json={"settings": {"customTitle": "Parity Site", "units": "mg/dl"}})
    properties = {"bgnow": {"last": 153, "mills": _ms(NOW)}}
    mocker.get(f"{URL}/api/v2/properties/bgnow", json=properties)
    mocker.get(f"{URL}{PROPERTIES}", json=properties)
    if v3:
        now = int(time())
        mocker.get(f"{URL}{VERSION}", json={"status": 200, "result": {"apiVersion": "3.0.5"}})
        mocker.get(f"{URL}{EXCHANGE}", json={"token": BEARER, "iat": now, "exp": now + 86400})
        _mock_v3_sgv(mocker, ({
            "identifier": "cannula-fixture-glucose", "type": "sgv",
            "sgv": 153, "date": _ms(NOW), "srvModified": _ms(NOW),
        },))
    else:
        mocker.get(f"{URL}{VERSION}", status=404)
        _mock_v1_sgv(mocker)

    async def ages(method, url, _data):
        return AiohttpClientMockResponse(method, url, status=200, json=reported)

    async def treatments(method, url, _data):
        assert not any("eventType" in key for key in url.query)
        return AiohttpClientMockResponse(method, url, status=200, json={"status": 200, "result": []} if v3 else [])

    mocker.get(f"{URL}/api/v2/properties/iage,cage,sage,bage", side_effect=ages)
    mocker.get(f"{URL}{TREATMENTS_V3 if v3 else TREATMENTS_V1}", side_effect=treatments)


@pytest.mark.parametrize("v3", [False, True], ids=["v1", "v3"])
async def test_cannula_age_uses_its_own_latest_site_change(hass, aioclient_mock, freezer, v3):
    freezer.move_to(NOW)
    reported = {
        "iage": {"found": True, "age": 60, "treatmentDate": _ms(CHANGE)},
        "cage": {"found": True, "age": 60, "treatmentDate": _ms(CHANGE)},
    }
    _mock_site(aioclient_mock, reported, v3=v3)
    entry = await _configure(hass)

    try:
        cannula = _state(hass, "cannula_age")
        insulin = _state(hass, "insulin_age")
        assert _entity_ids(hass, entry)[f"{URL}_cannula_age"] == cannula.entity_id
        assert float(cannula.state) == float(insulin.state) == 60
        assert cannula.attributes["unit_of_measurement"] == "h"
        assert cannula.attributes["source_time"] == insulin.attributes["source_time"] == CHANGE_UTC
        assert cannula.attributes["source_plugin"] == "cage"
        assert insulin.attributes["source_plugin"] == "iage"
        assert "event_type" not in cannula.attributes and "event_type" not in insulin.attributes

        reported["iage"] = {"found": True, "age": 2, "treatmentDate": _ms(NEW_INSULIN)}
        await _refresh(hass, entry)
        assert float(_state(hass, "insulin_age").state) == 2
        assert _state(hass, "insulin_age").attributes["source_time"] == NEW_INSULIN
        assert float(_state(hass, "cannula_age").state) == 60
        assert _state(hass, "cannula_age").attributes["source_time"] == CHANGE_UTC

        del reported["cage"]
        await _refresh(hass, entry)
        assert _state(hass, "cannula_age").state == STATE_UNKNOWN
        assert float(_state(hass, "insulin_age").state) == 2
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
