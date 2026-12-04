"""Read the native Nightscout pump property without a local pump selector."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from custom_components.nightscout_extended.api import NightscoutClient, ReservoirReading


@pytest.mark.parametrize("v3", [False, True], ids=["legacy", "v3"])
def test_reservoir_uses_native_winner_and_clock_after_old_client_cutoff(v3, monkeypatch):
    client = NightscoutClient(None, "https://example.invalid", None)
    client._use_v3 = v3
    source = datetime(2026, 1, 8, 10, 35, tzinfo=timezone.utc)
    get = AsyncMock(return_value={"pump": {
        "device": "native-winning-device",
        "mills": int(datetime(2026, 1, 8, 11, tzinfo=timezone.utc).timestamp() * 1000),
        "clockMills": int(source.timestamp() * 1000),
        "pump": {"reservoir": 0, "clock": source.isoformat(), "status": {"timestamp": "2026-01-08T11:30:00Z"}},
        "data": {"clock": {"level": 2}, "reservoir": {"value": 0, "display": "0.00U"}},
    }})
    monkeypatch.setattr(client, "_get", get)
    assert asyncio.run(client.async_get_reservoir()) == ReservoirReading(0, source, "native-winning-device")
    get.assert_awaited_once_with("/api/v2/properties/pump")


@pytest.mark.parametrize("selected", [
    None,
    {"data": {"reservoir": {"display": "50+ U"}}},
    {"pump": {"reservoir": False}},
    {"pump": {"reservoir": "50+ U"}},
    {"pump": {"reservoir": float("inf")}},
])
def test_reservoir_requires_an_actual_numeric_amount(selected, monkeypatch):
    client = NightscoutClient(None, "https://example.invalid", None)
    monkeypatch.setattr(client, "_get", AsyncMock(return_value={"pump": selected}))
    assert asyncio.run(client.async_get_reservoir()) is None


def test_reservoir_preserves_native_mills_fallback_and_optional_device(monkeypatch):
    client = NightscoutClient(None, "https://example.invalid", None)
    source = datetime(2026, 1, 8, 11, 45, tzinfo=timezone.utc)
    mills = int(source.timestamp() * 1000)
    get = AsyncMock(return_value={"pump": {
        "mills": mills, "clockMills": mills, "pump": {"reservoir": 8.25},
    }})
    monkeypatch.setattr(client, "_get", get)
    assert asyncio.run(client.async_get_reservoir()) == ReservoirReading(8.25, source, None)
    get.return_value["pump"]["clockMills"] = None
    assert asyncio.run(client.async_get_reservoir()) == ReservoirReading(8.25, None, None)
