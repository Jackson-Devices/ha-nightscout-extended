"""Calendar range transport and projection checks, plus a stock differential."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import aiohttp
from homeassistant.exceptions import HomeAssistantError
import pytest

from conftest import BASE_URL, HERE, node, report

from custom_components.nightscout_extended.api import (
    NightscoutAuthError,
    NightscoutClient,
    NightscoutConnectionError,
    NightscoutResponseError,
    _iso,
)
from custom_components.nightscout_extended.calendar import NightscoutTreatmentsCalendar

START = datetime(2026, 1, 12, 13, tzinfo=timezone.utc)
END = START + timedelta(days=2)
MARKER = "parity-calendar-range"


def row(when, uid, **values):
    return {"created_at": _iso(when), "_id": str(uid), "eventType": "Note", **values}


def mock_v1_client(rows):
    """Stub the client transport to exercise query bounds, paging and failure paths."""
    client = NightscoutClient(None, "https://stock.invalid", None)
    rows = sorted(rows, key=lambda item: item["created_at"], reverse=True)

    async def fetch(path, query):
        assert path == "/api/v1/treatments.json"
        assert set(query) == {"count", "find[created_at][$gte]", "find[created_at][$lte]"}
        assert query["find[created_at][$gte]"] == _iso(START - timedelta(hours=12))
        assert query["count"] == "1000"
        return [
            item for item in rows
            if query["find[created_at][$gte]"] <= item["created_at"] <= query["find[created_at][$lte]"]
        ][:1000]

    client._get = AsyncMock(side_effect=fetch)
    return client


@pytest.mark.parametrize(
    ("size", "requests", "red"),
    [
        (999, 1, False),
        (1000, 2, False),
        (1001, 2, False),
        (9990, 10, False),
        (9999, 10, True),
        (10000, 10, True),
        (10001, 10, True),
    ],
)
async def test_bounded_transport(size, requests, red):
    client = mock_v1_client([row(START + timedelta(seconds=i), i) for i in range(size)])
    if red:
        with pytest.raises(NightscoutConnectionError, match="calendar_range_truncated"):
            await client.async_get_calendar_treatments(START, END)
    else:
        assert len(await client.async_get_calendar_treatments(START, END)) == size
    assert client._get.await_count == requests


async def test_page_boundary_keeps_distinct_equal_time_rows():
    mixed = [row(START, f"equal-{i}") for i in range(10)]
    mixed.extend(row(START + timedelta(seconds=i + 1), i) for i in range(999))
    mixed.append(row(START - timedelta(seconds=1), "older"))
    client = mock_v1_client(mixed)
    result = await client.async_get_calendar_treatments(START, END)
    assert Counter(item.uid for item in result) == Counter(item["_id"] for item in mixed)
    assert client._get.await_count == 2


@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("auth", "calendar_read_failed"),
        ("connection", "calendar_read_failed"),
        ("non_json", "calendar_response_invalid"),
        ("bad_list", "calendar_response_invalid"),
        ("bad_row", "calendar_response_invalid"),
        ("stalled", "calendar_cursor_stalled"),
        ("truncated", "calendar_range_truncated"),
    ],
)
async def test_calendar_read_failure_is_red(mode, code, caplog):
    if mode == "stalled":
        client = mock_v1_client([row(START, i) for i in range(1001)])
    elif mode == "truncated":
        client = mock_v1_client([row(START + timedelta(seconds=i), i) for i in range(10001)])
    else:
        client = mock_v1_client([])
        fake_private_message = "synthetic-private-fixture"
        client._get = {
            "auth": AsyncMock(side_effect=NightscoutAuthError(fake_private_message)),
            "connection": AsyncMock(side_effect=NightscoutConnectionError(fake_private_message)),
            "non_json": AsyncMock(side_effect=NightscoutResponseError(fake_private_message)),
            "bad_list": AsyncMock(return_value={"unexpected": fake_private_message}),
            "bad_row": AsyncMock(return_value=[{"_id": "malformed"}]),
        }[mode]

    # Omit coordinator.data so accidental use of the cached poll fails.
    entity = SimpleNamespace(coordinator=SimpleNamespace(client=client))
    with pytest.raises(HomeAssistantError) as err:
        await NightscoutTreatmentsCalendar.async_get_events(entity, None, START, END)
    assert err.value.translation_key == code
    assert "synthetic-private-fixture" not in str(err.value)
    lines = [entry.message for entry in caplog.records if entry.levelname == "WARNING"]
    assert lines == [f"Nightscout calendar read failed ({code})"]


def test_calendar_bounds_match_native_iso():
    instants = [
        START,
        START.replace(microsecond=999000),
        START.replace(microsecond=999999),
        START.replace(microsecond=876543).astimezone(timezone(timedelta(hours=5, minutes=30))),
        datetime(1969, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc),
    ]
    expected = node(
        HERE / "test_treatment_calendar_loader.mjs",
        {"instants": [item.isoformat() for item in instants]},
    )
    assert [_iso(item) for item in instants] == expected


async def test_calendar_stock_window(native_lib, stock):
    # Use a two-day view so the real loader's framed query applies directly.
    bounds = node(
        HERE / "test_treatment_calendar_loader.mjs",
        {"lib": str(native_lib), "end": END.isoformat()},
    )
    assert bounds == {"$gte": _iso(START - timedelta(hours=12)), "$lte": _iso(END)}
    starts = [
        START - timedelta(days=730),
        START - timedelta(hours=13),
        START - timedelta(hours=12),
        START - timedelta(hours=12) + timedelta(milliseconds=1),
        START - timedelta(minutes=5),
        START,
        END - timedelta(milliseconds=1),
        END,
    ]
    seed = [
        {"created_at": _iso(instant), "eventType": "Temp Basal", "enteredBy": MARKER,
         **({"duration": minutes} if minutes is not None else {})}
        for instant in starts
        for minutes in (None, 0, 4, 5, 6, 60, 720, 721, 525600)
    ]
    seed.extend([
        {"created_at": _iso(START - timedelta(minutes=20)), "eventType": "Temp Basal",
         "enteredBy": MARKER, "duration": "30"},
        {"created_at": _iso(START - timedelta(minutes=20)), "eventType": "Note",
         "enteredBy": MARKER, "durationInMilliseconds": "1800000"},
        {"created_at": _iso(START), "eventType": "Note", "enteredBy": MARKER,
         "mills": int((END + timedelta(hours=4)).timestamp() * 1000)},
    ])
    selector = json.dumps({"enteredBy": MARKER})
    stock.mongo(f"db.treatments.deleteMany({selector}); db.treatments.insertMany({json.dumps(seed)});")
    try:
        # Exercise the v1 writer as well as the direct Mongo path.
        stock.post("/api/v1/treatments.json", [{
            "created_at": _iso(START + timedelta(minutes=30)),
            "eventType": "Note",
            "enteredBy": MARKER,
            "notes": "posted",
        }])
        query = urlencode({
            "find[created_at][$gte]": bounds["$gte"],
            "find[created_at][$lte]": bounds["$lte"],
            "count": 1000,
        })
        wire = stock.get("/api/v1/treatments.json?" + query)
        assert len(wire) < 1000 and any(item.get("notes") == "posted" for item in wire)
        runtime = node(
            HERE / "test_treatment_calendar_native.mjs",
            {"lib": str(native_lib), "rows": wire},
        )
        first = START.timestamp() * 1000
        last = END.timestamp() * 1000
        native_end = {item["uid"]: item["temp_basal_end"] for item in runtime}
        expected = set()
        for item in runtime:
            uid = item["uid"]
            mills = item["mills"]
            end_mills = native_end[uid]
            # HA uses a five-minute display width for instants. The millisecond
            # field is an HA projection without a stock 15.0.6 general end.
            if end_mills is None or end_mills <= mills:
                end_mills = mills + 300000
            if mills < last and end_mills > first:
                expected.add(uid)
        ms_only = next(item["_id"] for item in wire if item.get("durationInMilliseconds") == "1800000")
        # The projected millisecond-field case is asserted by the HA contract
        # separately from the shared stock-derived result.
        expected.discard(ms_only)
        async with aiohttp.ClientSession() as session:
            client = NightscoutClient(session, BASE_URL, None)
            entity = SimpleNamespace(coordinator=SimpleNamespace(client=client))
            events = await NightscoutTreatmentsCalendar.async_get_events(entity, None, START, END)
        projected = {event.uid: event for event in events}
        assert projected.pop(ms_only).end == START + timedelta(minutes=10)
        actual = set(projected)
        mismatches = [{"what": "missing", "uid": uid} for uid in sorted(expected - actual)]
        mismatches += [{"what": "unexpected", "uid": uid} for uid in sorted(actual - expected)]
        assert not mismatches, report(mismatches)
    finally:
        stock.mongo(f"db.treatments.deleteMany({selector});")


async def test_calendar_stock_busy_history_is_bounded(stock):
    marker = "parity-calendar-busy-history"
    selector = json.dumps({"enteredBy": marker})
    first = START.isoformat()
    # 100 temp basal records per day for a year, ending a day before the
    # requested range. The very old long treatment must not extend the query.
    stock.mongo(f"""
        db.treatments.deleteMany({selector});
        const start = new Date({json.dumps(first)});
        const rows = [];
        for (let index = 0; index < 36500; index++) {{
            const created = new Date(start.getTime() - (index + 100) * 864000);
            rows.push({{
                created_at: created.toISOString(), eventType: "Temp Basal",
                enteredBy: {json.dumps(marker)}, duration: 30
            }});
        }}
        rows.push({{
            created_at: new Date(start.getTime() - 730 * 86400000).toISOString(),
            eventType: "Temporary Target", enteredBy: {json.dumps(marker)}, duration: 1051201
        }});
        for (let index = 0; index < 3; index++) {{
            rows.push({{
                created_at: new Date(start.getTime() + index * 864000).toISOString(),
                eventType: "Note", enteredBy: {json.dumps(marker)}, notes: "inside-" + index
            }});
        }}
        db.treatments.insertMany(rows);
        print("calendar seed saved");
    """)
    try:
        async with aiohttp.ClientSession() as session:
            client = NightscoutClient(session, BASE_URL, None)
            client._get = AsyncMock(wraps=client._get)
            entity = SimpleNamespace(coordinator=SimpleNamespace(client=client))
            events = await NightscoutTreatmentsCalendar.async_get_events(
                entity, None, START, START + timedelta(days=1),
            )
        assert {event.summary for event in events if event.summary.startswith("inside-")} == {
            "inside-0", "inside-1", "inside-2",
        }
        assert all("Temporary Target" not in event.summary for event in events)
        assert client._get.await_count <= 2
    finally:
        stock.mongo(f"db.treatments.deleteMany({selector});")
