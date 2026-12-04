"""API selection and the stock reading/display and treatment contracts."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock
import asyncio

import pytest

from custom_components.nightscout_extended.api import (
    NightscoutAuthError,
    NightscoutClient,
    NightscoutConnectionError,
    _V3_ENTRIES,
    _apply_v3_glucose,
    _merge_v3_treatments,
    js_number,
    parse_properties,
    raw_sgv_value,
)


@pytest.mark.parametrize("mode", ["auto", "v1", "v2", "v3"])
def test_api_selection_keeps_legacy_calculation_access(mode, monkeypatch):
    client = NightscoutClient(None, "https://nightscout.example", "sample-subject", api_version=mode)
    legacy = AsyncMock(return_value={"settings": {}})
    unavailable = AsyncMock(side_effect=NightscoutConnectionError("unsupported", status=404))
    monkeypatch.setattr(client, "_legacy_status", legacy)
    monkeypatch.setattr(client, "_request", unavailable)
    if mode == "v3":
        with pytest.raises(NightscoutConnectionError, match="unsupported"):
            asyncio.run(client.async_get_status())
    else:
        assert asyncio.run(client.async_get_status()) == {"settings": {}}
    legacy.assert_awaited_once_with(False)
    assert unavailable.await_count == (mode in ("auto", "v3"))
    assert not client.uses_v3


def test_explicit_v3_does_not_silently_fall_back_on_rejected_exchange(monkeypatch):
    client = NightscoutClient(None, "https://nightscout.example", "sample-subject", api_version="v3")
    monkeypatch.setattr(client, "_legacy_status", AsyncMock(return_value={"settings": {}}))
    monkeypatch.setattr(client, "_request", AsyncMock(return_value={"status": 200, "result": {"apiVersion": "3.0"}}))
    monkeypatch.setattr(client, "_exchange_bearer", AsyncMock(
        side_effect=NightscoutAuthError("rejected", status=401),
    ))
    with pytest.raises(NightscoutAuthError, match="rejected"):
        asyncio.run(client.async_get_status())
    assert not client.uses_v3


@pytest.mark.parametrize(("raw", "mgdl", "code"), [
    (10, None, 10), (38, None, 38), (39, 39, None),
    ("155", 155, None), (401, 401, None),
])
def test_v3_newest_entry_keeps_native_value_and_independent_ar2_clock(raw, mgdl, code):
    now = datetime.fromisoformat("2026-12-01T12:06:00+00:00")
    source = now - timedelta(minutes=6)
    ms = int(source.timestamp() * 1000)
    data = parse_properties({
        "bgnow": {"last": 153, "mills": ms, "mean": 153},
        "delta": {"mgdl": 2, "display": "+2"},
        "ar2": {"forecast": {"predicted": [{"mills": ms + 902_000, "mgdl": 147}]}},
    }, now=now)
    _apply_v3_glucose(data, (now, raw_sgv_value({"sgv": raw, "units": "mmol/L"}), "tripleup"))
    assert (data.glucose, data.cgm_error_code, data.glucose_time) == (mgdl, code, now)
    assert data.delta is None and data.delta_display is None
    assert data.direction == "TripleUp"
    assert data.forecast_source_time == source
    assert data.forecast_at(15).mgdl == 147
    assert data.forecast_at(30) is None


def test_raw_numeric_zero_is_filtered_as_in_stock_loader():
    assert raw_sgv_value({"sgv": 0}) is None
    assert raw_sgv_value({"sgv": "0"}) == 0


@pytest.mark.parametrize("overflow", [False, True])
def test_v3_collection_bound_detects_exact_and_overflow(monkeypatch, overflow):
    from custom_components.nightscout_extended import api

    monkeypatch.setattr(api, "_V3_MAX_PAGES", 2)
    client = NightscoutClient(None, "https://nightscout.example", "sample-subject")
    route = AsyncMock(side_effect=[
        {"status": 200, "result": [{"id": 0}, {"id": 1}]},
        {"status": 200, "result": [{"id": 2}, {"id": 3}]},
        {"status": 200, "result": [{"id": 4}] if overflow else []},
    ])
    monkeypatch.setattr(client, "_protected_v3", route)

    async def read():
        return [row["id"] async for page in client._v3_pages(_V3_ENTRIES, {}, 2) for row in page]

    if overflow:
        with pytest.raises(NightscoutConnectionError, match="paging bound"):
            asyncio.run(read())
    else:
        assert asyncio.run(read()) == [0, 1, 2, 3]
    assert route.await_args.args == (_V3_ENTRIES, {"skip": "4", "limit": "1"})


@pytest.mark.parametrize(("value", "expected"), [
    (None, 0), (False, 0), (True, 1), ("  ", 0),
    ("0x10", 16), ("0b11", 3), ("0o12", 10), ("6.5", 6.5),
    ([], 0), (["2"], 2), ([1, 2], None), ({}, None),
    ("1_000", None), ("Infinity", None),
])
def test_number_uses_javascript_json_coercion(value, expected):
    assert js_number(value) == expected


def test_v3_treatment_dose_and_duration_follow_numeric_coercion():
    when = datetime.fromisoformat("2026-12-01T12:00:00+00:00")
    treatments = _merge_v3_treatments([{
        "identifier": "example", "date": int(when.timestamp() * 1000),
        "carbs": "6.5", "insulin": True, "duration": "30",
        "durationInMilliseconds": "900000",
    }], when - timedelta(seconds=1), when + timedelta(seconds=1))
    assert len(treatments) == 1
    assert (treatments[0].carbs, treatments[0].insulin, treatments[0].duration_min) == (6.5, 1, 15)


def test_stock_treatment_search_stops_before_large_out_of_window_history(monkeypatch):
    from custom_components.nightscout_extended import api

    start = datetime.fromisoformat("2026-12-01T12:00:00+00:00")
    end = start + timedelta(hours=1)
    monkeypatch.setattr(api, "_V3_MAX_PAGES", 2)
    client = NightscoutClient(None, "https://nightscout.example", "sample-subject")
    by_date = [
        ("upper-excluded", end), ("newest", end - timedelta(seconds=1)),
        ("second", end - timedelta(minutes=1)), ("at-start", start),
        ("other-at-start", start), ("before-start", start - timedelta(milliseconds=1)),
    ]
    by_created_at = [("legacy-only", start + timedelta(minutes=1))]
    historical = [(f"archived-{i}", start - timedelta(days=i + 1)) for i in range(200)]

    def wire_value(when, field):
        if field == "date":
            return int(when.timestamp() * 1000)
        return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    requests = []

    async def stock(path, query):
        assert path == "/api/v3/treatments"
        field = query["sort$desc"]
        # 15.0.6 stores one predicate per field. Binding a second operator
        # overwrites the first before Mongo sees the query.
        filters = {}
        for param, value in query.items():
            if param.startswith(field + "$"):
                filters[field] = (param.split("$")[-1], wire_value(datetime.fromisoformat(value), field))
        requests.append((field, tuple(p for p in query if p.startswith(field + "$")), int(query["skip"])))
        fixtures = by_date if field == "date" else by_created_at
        op, bound = filters[field]
        matches = [
            {"identifier": name, field: wire_value(when, field)}
            for name, when in [*fixtures, *historical]
            if (wire_value(when, field) < bound if op == "lt" else wire_value(when, field) <= bound)
        ]
        matches.sort(key=lambda row: row[field], reverse=True)
        offset, limit = int(query["skip"]), int(query["limit"])
        return {"status": 200, "result": matches[offset:offset + limit]}

    monkeypatch.setattr(client, "_protected_v3", stock)
    result = asyncio.run(client._v3_treatments(start, end, 4))
    assert [item.uid for item in result] == ["at-start", "other-at-start", "legacy-only", "second", "newest"]
    assert requests == [
        ("date", ("date$lt",), 0), ("date", ("date$lt",), 4), ("created_at", ("created_at$lt",), 0),
    ]

def test_v3_calendar_membership_uses_stored_created_at(monkeypatch):
    start = datetime.fromisoformat("2026-12-01T12:00:00.125+00:00")
    end = start + timedelta(hours=1)
    lower = start - timedelta(hours=12)
    inside = start + timedelta(minutes=1)
    original_mills = start + timedelta(minutes=2)

    def encode_time(when, field):
        if field == "date":
            return int(when.timestamp() * 1000)
        return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    stored = [
        {"identifier": "outside", "created_at": encode_time(start - timedelta(hours=13), "created_at"),
         "date": encode_time(inside, "date")},
        {"identifier": "before-bound", "created_at": encode_time(lower - timedelta(milliseconds=1), "created_at"),
         "date": encode_time(inside, "date")},
        {"identifier": "at-lower", "created_at": encode_time(lower, "created_at"),
         "mills": encode_time(lower - timedelta(minutes=1), "date"), "duration": 780},
        {"identifier": "control", "created_at": encode_time(inside, "created_at"),
         "date": encode_time(inside, "date"), "mills": encode_time(original_mills, "date")},
        {"identifier": "date-only", "date": encode_time(inside, "date")},
    ]
    calls = []

    async def stock(path, query):
        assert path == "/api/v3/treatments"
        field = query["sort$desc"]
        predicate = "lte" if f"{field}$lte" in query else "lt"
        upper = encode_time(datetime.fromisoformat(query[f"{field}${predicate}"]), field)
        calls.append((field, predicate))
        rows = [row for row in stored if field in row and row[field] <= upper]
        if predicate == "lt":
            rows = [row for row in rows if row[field] < upper]
        rows.sort(key=lambda row: row[field], reverse=True)
        offset = int(query["skip"])
        return {"status": 200, "result": rows[offset:offset + int(query["limit"])]}

    client = NightscoutClient(None, "https://nightscout.example", None, api_version="v3")
    monkeypatch.setattr(client, "_use_v3", True)
    monkeypatch.setattr(client, "_protected_v3", stock)

    calendar = asyncio.run(client.async_get_calendar_treatments(start, end))
    assert [(treatment.uid, treatment.time) for treatment in calendar] == [
        ("at-lower", lower - timedelta(minutes=1)),
        ("control", original_mills),
    ]
    assert calls == [("created_at", "lte")]

    poll = asyncio.run(client.async_get_treatments(start, end))
    assert {treatment.uid for treatment in poll} == {"outside", "before-bound", "control", "date-only"}
    assert calls[1:] == [("date", "lt"), ("created_at", "lt")]
