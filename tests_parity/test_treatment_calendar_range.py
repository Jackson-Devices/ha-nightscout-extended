"""Calendar range transport and projection checks, plus a stock differential."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import aiohttp
from homeassistant.exceptions import HomeAssistantError
import pytest

from .conftest import BASE_URL
from .main_calendar_probe import MAIN_SHA, events_payload
from .support import HERE, node, report
from .version_stock import _mongo, iso

from custom_components.nightscout_extended.api import (
    NightscoutAuthError,
    NightscoutClient,
    NightscoutConnectionError,
    Treatment,
)
from custom_components.nightscout_extended.calendar import NightscoutTreatmentsCalendar, to_event

START = datetime(2026, 1, 12, 13, tzinfo=timezone.utc)
END = START + timedelta(days=2)
MARKER = "parity-calendar-range"


def row(when, uid, **values):
    return {"created_at": iso(when), "_id": str(uid), "eventType": "Note", **values}


def mock_v1_client(rows):
    """Stub the client transport to exercise query bounds, paging and failure paths."""
    client = NightscoutClient(None, "https://stock.invalid", None)
    # The old checkout may lack this feature. Preserve a test result instead of a collection error.
    if not callable(getattr(client, "async_get_calendar_treatments", None)):
        pytest.fail("installed product has no bounded calendar reader")
    rows = sorted(rows, key=lambda item: item["created_at"], reverse=True)

    async def fetch(path, query):
        assert path == "/api/v1/treatments.json"
        assert set(query) == {"count", "find[created_at][$gte]", "find[created_at][$lte]"}
        assert query["find[created_at][$gte]"] == iso(START - timedelta(hours=12))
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
        if mode == "non_json":
            from custom_components.nightscout_extended.api import NightscoutResponseError

            client._get = AsyncMock(side_effect=NightscoutResponseError(fake_private_message))
        else:
            client._get = {
                "auth": AsyncMock(side_effect=NightscoutAuthError(fake_private_message)),
                "connection": AsyncMock(side_effect=NightscoutConnectionError(fake_private_message)),
                "bad_list": AsyncMock(return_value={"unexpected": fake_private_message}),
                "bad_row": AsyncMock(return_value=[{"_id": "malformed"}]),
            }[mode]

    # An actual overlapping cached treatment makes a silent fallback look plausible.
    cached = Treatment("cached-poll", START, "Note")
    entity = SimpleNamespace(coordinator=SimpleNamespace(client=client, data=SimpleNamespace(treatments=[cached])))
    with pytest.raises(HomeAssistantError) as err:
        await NightscoutTreatmentsCalendar.async_get_events(entity, None, START, END)
    assert err.value.translation_key == code
    assert "synthetic-private-fixture" not in str(err.value)
    lines = [entry.message for entry in caplog.records if entry.levelname == "WARNING"]
    assert lines == [f"Nightscout calendar read failed ({code})"]


async def test_calendar_cached_poll_fallback_mutation_is_rejected(monkeypatch, caplog):
    """A successful-looking fallback to stale poll data must fail the red-path test."""
    original = NightscoutTreatmentsCalendar.async_get_events

    async def bad_fallback(self, hass, start_date, end_date):
        try:
            return await original(self, hass, start_date, end_date)
        except HomeAssistantError:
            return [to_event(t) for t in self.coordinator.data.treatments]

    monkeypatch.setattr(NightscoutTreatmentsCalendar, "async_get_events", bad_fallback)
    with pytest.raises(pytest.fail.Exception, match="DID NOT RAISE"):
        await test_calendar_read_failure_is_red("connection", "calendar_read_failed", caplog)


async def test_calendar_bounds_match_native_iso():
    instants = [
        START,
        START.replace(microsecond=999000),
        START.replace(microsecond=999999),
        START.replace(microsecond=876543).astimezone(timezone(timedelta(hours=5, minutes=30))),
        datetime(1969, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc),
    ]
    bounds = [(end - timedelta(milliseconds=1), end) for end in instants]
    expected = node(
        HERE / "test_treatment_calendar_loader.mjs",
        {"instants": [instant.isoformat() for pair in bounds for instant in pair]},
    )
    client = NightscoutClient(None, "https://stock.invalid", None)
    client._get = AsyncMock(return_value=[])
    for start, end in bounds:
        # Both installed versions expose this public v1 read. The candidate calendar uses the same transport.
        await client.async_get_treatments(start, end)
    assert all(call.args[0] == "/api/v1/treatments.json" for call in client._get.await_args_list)
    actual = [
        call.args[1][key]
        for call in client._get.await_args_list
        for key in ("find[created_at][$gte]", "find[created_at][$lte]")
    ]
    assert actual == expected


async def test_calendar_stock_window(native_lib, stock):
    # Use a two-day view so the real loader's framed query applies directly.
    bounds = node(
        HERE / "test_treatment_calendar_loader.mjs",
        {"lib": str(native_lib), "end": END.isoformat()},
    )
    assert bounds == {"$gte": iso(START - timedelta(hours=12)), "$lte": iso(END)}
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
        {"created_at": iso(instant), "eventType": "Temp Basal", "enteredBy": MARKER,
         **({"duration": minutes} if minutes is not None else {})}
        for instant in starts
        for minutes in (None, 0, 4, 5, 6, 60, 720, 721, 525600)
    ]
    seed.extend([
        {"created_at": iso(START - timedelta(minutes=20)), "eventType": "Temp Basal",
         "enteredBy": MARKER, "duration": "30"},
        {"created_at": iso(START - timedelta(minutes=20)), "eventType": "Note",
         "enteredBy": MARKER, "durationInMilliseconds": "1800000"},
        {"created_at": iso(START), "eventType": "Note", "enteredBy": MARKER,
         "mills": int((END + timedelta(hours=4)).timestamp() * 1000)},
    ])
    selector = json.dumps({"enteredBy": MARKER})
    clear = f"assert(db.treatments.deleteMany({selector}).acknowledged);"
    _mongo(stock, clear)
    try:
        # The pinned mongo shell reads redirected stdin in 4095-byte lines.
        rows = json.dumps(seed, allow_nan=False, indent=2)
        _mongo(stock, f"assert(db.treatments.insertMany({rows}).acknowledged);\n"
               f"assert.eq(db.treatments.countDocuments({selector}), {len(seed)});")
        # Exercise the v1 writer as well as the direct Mongo path.
        stock.post("/api/v1/treatments.json", [{
            "created_at": iso(START + timedelta(minutes=30)),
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
        ms_event = projected.pop(ms_only, None)
        actual = set(projected)
        mismatches = [{"what": "missing", "uid": uid} for uid in sorted(expected - actual)]
        mismatches += [{"what": "unexpected", "uid": uid} for uid in sorted(actual - expected)]
        expected_ms_end = START + timedelta(minutes=10)
        actual_ms_end = None if ms_event is None else ms_event.end
        if actual_ms_end != expected_ms_end:
            mismatches.append({
                "what": "millisecond projection end", "uid": ms_only,
                "actual": actual_ms_end, "expected": expected_ms_end,
            })
        assert not mismatches, report(mismatches)
    finally:
        _mongo(stock, clear)


async def test_calendar_no_overlap_matches_pinned_main(stock):
    """Original AC-5.9: the same stock seed with no prior overlapping treatment returns identical events."""
    root = Path(os.environ.get("PARITY_MAIN_ROOT", str(HERE.parent / ".parity-main")))
    assert root.is_dir(), "Prepare the exact reviewed main checkout (PARITY_MAIN_ROOT)"
    start = datetime(2020, 1, 12, 13, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    marker = "parity-main-no-overlap"
    selector = json.dumps({"enteredBy": marker})
    cleanup = f"assert(db.treatments.deleteMany({selector}).acknowledged);"
    query = urlencode({
        "find[created_at][$gte]": iso(start - timedelta(hours=12)),
        "find[created_at][$lte]": iso(end), "count": 1000,
    })
    _mongo(stock, cleanup)
    try:
        assert not stock.get("/api/v1/treatments.json?" + query), "comparison range is not isolated"
        seed = [
            {"created_at": iso(start), "eventType": "Note", "notes": "start", "enteredBy": marker},
            {"created_at": iso(start + timedelta(minutes=15)), "eventType": "Temp Basal", "duration": 30,
             "enteredBy": marker},
            {"created_at": iso(end - timedelta(seconds=1)), "eventType": "Carb Correction", "carbs": 12,
             "enteredBy": marker},
            {"created_at": iso(end), "eventType": "Note", "notes": "excluded endpoint", "enteredBy": marker},
        ]
        _mongo(stock, f"assert(db.treatments.insertMany({json.dumps(seed, indent=2)}).acknowledged);")
        before = stock.get("/api/v1/treatments.json?" + query)
        assert len(before) == 4 and all(item["enteredBy"] == marker for item in before)
        expected_ids = {item["_id"] for item in before if item["created_at"] != iso(end)}
        assert len(expected_ids) == 3, "nonempty independent half-open boundary witness"
        baseline = subprocess.run(
            [sys.executable, "-I", "-B", str(HERE / "main_calendar_probe.py"), str(root.resolve()),
             start.isoformat(), end.isoformat()], capture_output=True, text=True, check=False, timeout=60,
        )
        assert baseline.returncode == 0, f"main calendar probe failed: {baseline.stderr[-1000:]}"
        historical = json.loads(baseline.stdout)
        assert historical["sha"] == MAIN_SHA
        async with aiohttp.ClientSession() as session:
            client = NightscoutClient(session, BASE_URL, None)
            entity = SimpleNamespace(coordinator=SimpleNamespace(client=client))
            current = events_payload(await NightscoutTreatmentsCalendar.async_get_events(entity, None, start, end))
        assert {event["uid"] for event in historical["events"]} == expected_ids
        assert {event["uid"] for event in current} == expected_ids
        assert current == historical["events"], report([
            {"what": "main calendar no-overlap", "main": historical["events"], "candidate": current},
        ])
        assert stock.get("/api/v1/treatments.json?" + query) == before, "stock seed changed during comparison"
    finally:
        _mongo(stock, cleanup)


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
