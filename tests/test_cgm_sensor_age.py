"""SAGE selects the supplied stock record, including whole-hour and exact-clock ties."""

import asyncio
from datetime import datetime, timezone

import pytest

from .standalone_nightscout import api


@pytest.mark.parametrize(("selected", "start_is_found", "delta"), [
    ("Sensor Start", True, 600_000),
    ("Sensor Change", False, 0),
])
def test_sage_preserves_the_stock_selection_and_original_time(monkeypatch, selected, start_is_found, delta):
    client = api.NightscoutClient(None, "https://ns.example.invalid", None)
    changed = datetime(2026, 1, 8, 12, tzinfo=timezone.utc)
    clock = int(changed.timestamp() * 1000)

    async def properties(_path):
        return {
            "sage": {
                "min": selected,
                "Sensor Start": {"found": start_is_found, "age": 4, "treatmentDate": clock + delta},
                "Sensor Change": {"found": True, "age": 4, "treatmentDate": clock},
            },
        }

    monkeypatch.setattr(client, "_get", properties)
    marker = asyncio.run(client.async_get_age_markers())["sage"]
    assert marker.event_type == selected
    assert marker.hours == 4
    assert marker.time == datetime.fromtimestamp((clock + delta) / 1000, timezone.utc)
