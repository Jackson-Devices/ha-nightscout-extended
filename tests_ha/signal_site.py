"""Local mock Nightscout wire and HA entry helpers for signal tests."""

from datetime import datetime
import re
from time import time

from homeassistant import config_entries
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.nightscout_extended.const import CONF_USE_API_SECRET, DOMAIN

URL = "https://parity.example.invalid"
TOKEN = "fixture-subject"
BEARER = "fixture-bearer"
VERSION = "/api/v3/version"
EXCHANGE = f"/api/v2/authorization/request/{TOKEN}"
ENTRIES_V1 = "/api/v1/entries.json"
ENTRIES_V3 = "/api/v3/entries"
LAST_MODIFIED = "/api/v3/lastModified"
HISTORY_V3 = f"{ENTRIES_V3}/history/"
AGE_PROPERTIES = "/api/v2/properties/iage,cage,sage,bage"
TREATMENTS_V3 = "/api/v3/treatments"
TREATMENTS_V1 = "/api/v1/treatments.json"
PROPERTIES = "/api/v2/properties/bgnow,delta,direction,iob,cob,ar2,basal"


def _ms(value):
    return int(datetime.fromisoformat(value).timestamp() * 1000)


def _mock_v1_sgv(mocker, entries=(), *, status=200, site_url=URL):
    """Serve a legacy snapshot using the requested measurement-time bounds."""
    path = re.escape(site_url + ENTRIES_V1)

    async def entries_response(method, url, _data):
        query = url.query
        assert set(query) - {"token"} == {
            "find[date][$gte]", "find[date][$lt]", "count",
        }
        start, end = int(query["find[date][$gte]"]), int(query["find[date][$lt]"])
        assert start < end
        count = int(query["count"])
        assert count > 0
        rows = sorted(
            (row for row in entries if start <= row["date"] < end),
            key=lambda row: row["date"], reverse=True,
        )
        return AiohttpClientMockResponse(method, url, status=status, json=rows[:count])

    mocker.get(re.compile(rf"^{path}\?"), side_effect=entries_response)


def _mock_disabled_ages(mocker, *, site_url=URL, status=200):
    """Respond to the exact v2 native age request for a site without age data."""
    async def ages_response(method, url, _data):
        assert set(url.query) <= {"token"}
        return AiohttpClientMockResponse(method, url, status=status, json={})

    mocker.get(f"{site_url}{AGE_PROPERTIES}", side_effect=ages_response)


def _mock_v3_sgv(mocker, entries, *, deleted=()):
    """Serve separate measurement SEARCH and storage HISTORY over the same records."""

    def reply(method, url, result):
        return AiohttpClientMockResponse(method, url, status=200, json={"status": 200, "result": result})

    async def search_response(method, url, _data):
        query = url.query
        assert set(query) == {"date$gte", "date$lt", "sort", "limit", "skip"}
        assert query["sort"] == "date"
        start, end = int(query["date$gte"]), int(query["date$lt"])
        skip, limit = int(query["skip"]), int(query["limit"])
        assert start < end and skip >= 0 and limit > 0
        rows = sorted(
            (row for row in entries if start <= row["date"] < end),
            key=lambda row: (row["date"], row["identifier"]),
        )
        return reply(method, url, rows[skip:skip + limit])

    async def history_response(method, url, _data):
        assert set(url.query) == {"limit"}
        boundary = int(url.path.removeprefix(HISTORY_V3))
        limit = int(url.query["limit"])
        assert limit > 0
        rows = sorted(
            (row for row in (*entries, *deleted) if row["srvModified"] > boundary),
            key=lambda row: row["srvModified"],
        )
        return reply(method, url, rows[:limit])

    async def last_modified_response(method, url, _data):
        assert not url.query
        marker = max(
            (max(row.get("date", 0), row["srvModified"]) for row in (*entries, *deleted)),
            default=None,
        )
        return reply(method, url, {
            "srvDate": int(time() * 1000),
            "collections": {"entries": marker} if marker is not None else {},
        })

    mocker.get(re.compile(rf"^{re.escape(URL + ENTRIES_V3)}\?"), side_effect=search_response)
    mocker.get(re.compile(rf"^{re.escape(URL + HISTORY_V3)}\d+\?"), side_effect=history_response)
    mocker.get(f"{URL}{LAST_MODIFIED}", side_effect=last_modified_response)


async def _configure(hass):
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert flow["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_URL: "parity.example.invalid/", CONF_API_KEY: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert entry.title == "Parity Site"
    assert entry.unique_id == URL
    assert entry.data == {CONF_URL: URL, CONF_API_KEY: TOKEN, CONF_USE_API_SECRET: False}
    return entry


def _state(hass, name):
    state = hass.states.get(f"sensor.parity_site_{name}")
    assert state is not None
    return state


def _entity_ids(hass, entry):
    return {
        registered.unique_id: registered.entity_id
        for registered in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }


async def _refresh(hass, entry):
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert entry.runtime_data.last_update_success


