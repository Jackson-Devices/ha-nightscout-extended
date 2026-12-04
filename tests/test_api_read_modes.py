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
