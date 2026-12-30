"""Home Assistant registration and concurrency for the Nightscout platforms."""

import asyncio
from dataclasses import replace

from freezegun import freeze_time
import pytest
from homeassistant.components.calendar import CalendarEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_platform import async_get_platforms
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nightscout_extended.const import DOMAIN

from signal_site import CALENDAR, TOKEN, TREATMENTS_V3, URL, _mock_site

GLUCOSE = "sensor.parity_site_glucose"
NOW = "2026-01-08T12:10:00+00:00"


@pytest.fixture
async def load_entry(hass, aioclient_mock):
    async def load(unique_id=URL):
        entry = MockConfigEntry(
            domain=DOMAIN, unique_id=unique_id, title="Parity Site",
            data={CONF_URL: URL, CONF_API_KEY: TOKEN},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    with freeze_time(NOW, real_asyncio=True):
        _mock_site(aioclient_mock, v3=True)
        yield load


@pytest.mark.parametrize("unique_id", (URL, None), ids=("site-id", "entry-id-fallback"))
async def test_platforms_register_shared_device_and_keep_entity_identity(hass, load_entry, unique_id):
    entry = await load_entry(unique_id)
    platforms = {platform.domain: platform for platform in async_get_platforms(hass, DOMAIN)}
    assert set(platforms) == {"calendar", "sensor"}

    sensor = platforms["sensor"].entities[GLUCOSE]
    calendar = platforms["calendar"].entities[CALENDAR]
    assert isinstance(sensor, SensorEntity)
    assert isinstance(calendar, CalendarEntity)
    for platform, entity in ((platforms["sensor"], sensor), (platforms["calendar"], calendar)):
        assert platform.platform.PARALLEL_UPDATES == 0
        assert entity.parallel_updates is None
        assert entity.has_entity_name and not entity.should_poll

    registry = er.async_get(hass)
    glucose_record = registry.async_get(GLUCOSE)
    calendar_record = registry.async_get(CALENDAR)
    identity = unique_id or entry.entry_id
    assert glucose_record.unique_id == f"{identity}_glucose"
    assert calendar_record.unique_id == f"{identity}_treatments"
    assert glucose_record.device_id == calendar_record.device_id
    device = dr.async_get(hass).async_get(glucose_record.device_id)
    assert device.identifiers == {(DOMAIN, identity)}
    assert device.name == "Parity Site"
    assert device.manufacturer == "Nightscout"
    assert device.configuration_url == URL

    reading = hass.states.get(GLUCOSE)
    assert reading.name == "Parity Site Glucose"
    assert reading.state == "153"
    assert reading.attributes["native_mgdl"] == 153
    assert reading.attributes["source_time"] == "2026-01-08T12:00:00+00:00"
    assert hass.states.get(CALENDAR).name == "Parity Site Treatments"


async def test_registered_calendar_reads_overlap_without_mixing_windows(hass, load_entry, monkeypatch):
    entry = await load_entry()
    coordinator = entry.runtime_data
    client = coordinator.client
    request = client._protected_v3
    both_started = asyncio.Event()
    sensor_updated = asyncio.Event()
    pending_ends = set()

    async def overlapping_requests(path, query):
        if path == TREATMENTS_V3 and (end := query.get("created_at$lte")) is not None:
            pending_ends.add(end)
            if len(pending_ends) == 2:
                both_started.set()
            await sensor_updated.wait()
        return await request(path, query)

    async def publish_while_reads_are_pending():
        await both_started.wait()
        coordinator.async_set_updated_data(replace(coordinator.data, glucose=154))
        sensor_updated.set()

    async def read(start, end):
        response = await hass.services.async_call(
            "calendar", "get_events",
            {"entity_id": CALENDAR, "start_date_time": start, "end_date_time": end},
            blocking=True, return_response=True,
        )
        return [event["summary"] for event in response[CALENDAR]["events"]]

    monkeypatch.setattr(client, "_protected_v3", overlapping_requests)
    async with asyncio.timeout(5), asyncio.TaskGroup() as reads:
        first = reads.create_task(read("2026-01-08T12:15:00+00:00", "2026-01-08T12:25:00+00:00"))
        second = reads.create_task(read("2026-01-08T12:25:00+00:00", "2026-01-08T12:35:00+00:00"))
        reads.create_task(publish_while_reads_are_pending())

    assert hass.states.get(GLUCOSE).state == "154"
    assert first.result() == ["Carb Correction: 30 g carbs"]
    assert second.result() == ["Correction Bolus: 0.5 U insulin"]


@pytest.mark.parametrize(
    ("raw_version", "expected_version"),
    [
        pytest.param(" 15.0.9 ", "15.0.9", id="trimmed-string"),
        pytest.param("   ", None, id="blank-string"),
        pytest.param(1509, None, id="int"),
        pytest.param(["15.0.9"], None, id="list"),
        pytest.param(None, None, id="none"),
    ],
)
async def test_status_version_handles_valid_blank_and_nonstring_values(
    hass, aioclient_mock, raw_version, expected_version,
):
    from signal_site import PROPERTIES, READING, TREATMENTS_V1, VERSION, _mock_disabled_ages, _mock_v1_sgv, _ms

    with freeze_time(NOW, real_asyncio=True):
        aioclient_mock.get(
            f"{URL}/api/v1/status.json",
            json={"version": raw_version, "settings": {"customTitle": "Parity Site", "units": "mg/dl"}},
        )
        aioclient_mock.get(f"{URL}{VERSION}", status=404)
        props = {"bgnow": {"last": 153, "mills": _ms(READING)}}
        aioclient_mock.get(f"{URL}/api/v2/properties/bgnow", json=props)
        aioclient_mock.get(f"{URL}{PROPERTIES}", json=props)
        aioclient_mock.get(f"{URL}{TREATMENTS_V1}", json=[])
        _mock_disabled_ages(aioclient_mock)
        _mock_v1_sgv(aioclient_mock)

        entry = MockConfigEntry(
            domain=DOMAIN, unique_id=URL, title="Parity Site",
            data={CONF_URL: URL, CONF_API_KEY: TOKEN},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    record = er.async_get(hass).async_get(GLUCOSE)
    device = dr.async_get(hass).async_get(record.device_id)
    assert device.sw_version == expected_version

