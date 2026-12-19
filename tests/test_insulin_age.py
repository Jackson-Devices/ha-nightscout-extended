"""Expose Nightscout's computed whole-hour ages without reconstructing treatment history."""

import asyncio
from datetime import datetime, timezone

import pytest

from .standalone_nightscout import api


@pytest.mark.parametrize("v3", [False, True], ids=["legacy", "v3"])
def test_direct_stock_ages_keep_native_hours_dates_and_available_zero(monkeypatch, v3):
    client = api.NightscoutClient(None, "https://ns.example.invalid", None)
    client._use_v3 = v3
    instant = datetime(2026, 1, 8, 12, 10, 0, 123000, tzinfo=timezone.utc)
    stamp = int(instant.timestamp() * 1000)

    async def properties(path):
        assert path == "/api/v2/properties/iage,cage,sage,bage"
        return {
            "iage": {"found": True, "age": 0, "treatmentDate": stamp, "notes": "synthetic note"},
            "cage": {"found": True, "age": 7, "treatmentDate": stamp - 4107},
            "sage": {
                "min": "Sensor Change",
                "Sensor Start": {"found": False, "age": 0, "treatmentDate": stamp},
                "Sensor Change": {"found": True, "age": 0, "treatmentDate": stamp},
            },
            "bage": {"found": True, "age": 77, "treatmentDate": stamp - 700},
        }

    monkeypatch.setattr(client, "_get", properties)
    states = asyncio.run(client.async_get_age_markers())
    assert {plugin: marker.hours for plugin, marker in states.items()} == {
        "iage": 0, "cage": 7, "sage": 0, "bage": 77,
    }
    assert states["iage"].time == instant
    assert states["cage"].time.timestamp() * 1000 == pytest.approx(stamp - 4107, abs=0.001)
    assert states["bage"].time.timestamp() * 1000 == pytest.approx(stamp - 700, abs=0.001)
    assert states["sage"].event_type == "Sensor Change"
    assert all(states[name].event_type is None for name in ("iage", "cage", "bage"))


def test_disabled_or_unfound_plugins_do_not_report_zero(monkeypatch):
    client = api.NightscoutClient(None, "https://ns.example.invalid", None)

    async def properties(_path):
        return {
            "iage": {"found": False, "age": 0, "treatmentDate": None},
            "sage": {"min": "Sensor Start", "Sensor Start": {"found": False}, "Sensor Change": {"found": False}},
        }

    monkeypatch.setattr(client, "_get", properties)
    assert asyncio.run(client.async_get_age_markers()) == {}


@pytest.mark.parametrize("properties", [
    None,
    {"cage": {"found": True, "age": True, "treatmentDate": 1800000000000}},
    {"bage": {"found": True, "age": 1.5, "treatmentDate": 1800000000000}},
    {"iage": {"found": True, "age": 0, "treatmentDate": None}},
    {"iage": {"found": "false", "age": 0, "treatmentDate": 1800000000000}},
    {"sage": {"min": "Sensor Stop", "Sensor Stop": {"found": True, "age": 0, "treatmentDate": 1800000000000}}},
    {"sage": {"min": "Sensor Start"}},
])
def test_malformed_offered_property_is_a_typed_failure(monkeypatch, properties):
    client = api.NightscoutClient(None, "https://ns.example.invalid", None)

    async def request(_path):
        return properties

    monkeypatch.setattr(client, "_get", request)
    with pytest.raises(api.NightscoutConnectionError, match="Invalid Nightscout"):
        asyncio.run(client.async_get_age_markers())


@pytest.mark.parametrize("v3", [False, True], ids=["legacy", "v3"])
@pytest.mark.parametrize("plugin", ["iage", "cage", "sage", "bage"])
@pytest.mark.parametrize("outcome", ["value", "zero", "missing", "not-found", "malformed", "http-503", "recovered"])
def test_grouped_age_marker_matrix(monkeypatch, v3, plugin, outcome):
    """All four native markers retain their identity through omission, failure and recovery."""
    client = api.NightscoutClient(None, "https://ns.example.invalid", None)
    client._use_v3 = v3
    clock = 1767873600123
    plugins = ["iage", "cage", "sage", "bage"]
    values = {name: (index + 1, clock - 1234 * index) for index, name in enumerate(plugins)}

    def payload(name, hours, stamp, found=True):
        row = {"found": found, "age": hours, "treatmentDate": stamp}
        if name == "sage":
            return {"min": "Sensor Change", "Sensor Change": row}
        return row

    properties = {name: payload(name, *values[name]) for name in plugins}
    requests = []
    failed = False

    async def read(path):
        requests.append(path)
        if failed:
            raise api.NightscoutConnectionError("synthetic failure", status=503)
        return properties

    monkeypatch.setattr(client, "_get", read)

    def verify(expected):
        markers = asyncio.run(client.async_get_age_markers())
        assert set(markers) == set(expected)
        for name, (hours, stamp) in expected.items():
            marker = markers[name]
            assert marker.hours == hours
            assert marker.time == datetime.fromtimestamp(stamp / 1000, timezone.utc)
            assert marker.event_type == ("Sensor Change" if name == "sage" else None)

    verify(values)
    expected = dict(values)
    if outcome == "value":
        expected[plugin] = (99, clock + 5678)
        properties[plugin] = payload(plugin, *expected[plugin])
    elif outcome == "zero":
        expected[plugin] = (0, clock)
        properties[plugin] = payload(plugin, *expected[plugin])
    elif outcome == "missing":
        del properties[plugin]
        del expected[plugin]
    elif outcome == "not-found":
        properties[plugin] = payload(plugin, 0, None, found=False)
        del expected[plugin]
    elif outcome == "malformed":
        properties[plugin] = payload(plugin, True, clock)
    elif outcome in ("http-503", "recovered"):
        failed = True

    if outcome in ("malformed", "http-503", "recovered"):
        with pytest.raises(api.NightscoutConnectionError):
            asyncio.run(client.async_get_age_markers())
        if outcome == "recovered":
            failed = False
            expected[plugin] = (0, clock + 9999)
            properties[plugin] = payload(plugin, *expected[plugin])
            verify(expected)
    else:
        verify(expected)
    assert requests == ["/api/v2/properties/iage,cage,sage,bage"] * (3 if outcome == "recovered" else 2)
