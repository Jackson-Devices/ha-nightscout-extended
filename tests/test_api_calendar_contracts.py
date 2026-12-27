"""Exercise treatment paging, stock age markers and the combined client read."""

import asyncio
import inspect
import logging
from datetime import datetime, timedelta, timezone
import textwrap
from unittest.mock import AsyncMock

import pytest

from .standalone_nightscout import api


START = datetime(2026, 1, 12, 13, 0, 0, 125000, tzinfo=timezone.utc)
END = START + timedelta(hours=1)
PAGE_SIZE = 1000


@pytest.fixture
def client():
    return api.NightscoutClient(None, "https://nightscout.example.invalid", None)


def iso(when):
    return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def mills(when):
    return int(when.timestamp() * 1000)


def row(uid, when=START, **fields):
    return {"_id": uid, "created_at": iso(when), "eventType": "Note", **fields}


def legacy_calendar_transport(rows):
    """Return descending rows as selected by the legacy inclusive cursor."""
    ordered = sorted(rows, key=lambda item: item["created_at"], reverse=True)

    async def fetch(path, query):
        assert path == "/api/v1/treatments.json"
        expected_keys = {"count", "find[created_at][$gte]", "find[created_at][$lte]"}
        assert set(query) == expected_keys, "unexpected legacy query keys"
        lower = query["find[created_at][$gte]"]
        upper = query["find[created_at][$lte]"]
        return [item for item in ordered if lower <= item["created_at"] <= upper][:int(query["count"])]

    return fetch


def test_calendar_rereads_the_inclusive_cursor_and_keeps_all_equal_time_ids(client, monkeypatch):
    lower = START - timedelta(hours=12)
    newer = [row(f"newer-{index}", START + timedelta(seconds=index + 1)) for index in range(PAGE_SIZE - 1)]
    ties = [row("cursor-first"), row("cursor-second"), row("cursor-third")]
    stored = [row("too-old", lower - timedelta(milliseconds=1)), row("lower", lower), *ties, *newer]
    monkeypatch.setattr(client, "_get", legacy_calendar_transport(stored))

    offset = timezone(timedelta(hours=5, minutes=30))
    result = asyncio.run(client.async_get_calendar_treatments(START.astimezone(offset), END.astimezone(offset)))

    assert [(treatment.uid, treatment.time) for treatment in result[:4]] == [
        ("lower", lower), ("cursor-first", START), ("cursor-second", START), ("cursor-third", START),
    ], "calendar lower bound or equal-time cursor differs"
    assert [treatment.uid for treatment in result[4:]] == [item["_id"] for item in newer]
    assert all(treatment.time.tzinfo is timezone.utc for treatment in result)


@pytest.mark.parametrize(("shape", "reason"), [
    ("same-millisecond", "calendar_cursor_stalled"),
    ("more-than-ten-pages", "calendar_range_truncated"),
])
def test_saturated_legacy_calendar_rejects_incomplete_results(client, monkeypatch, shape, reason):
    if shape == "same-millisecond":
        stored = [row(f"tie-{index}") for index in range(PAGE_SIZE + 1)]
    else:
        stored = [row(f"dense-{index}", END - timedelta(seconds=index)) for index in range(10 * PAGE_SIZE + 1)]
    monkeypatch.setattr(client, "_get", legacy_calendar_transport(stored))

    with pytest.raises(api.CalendarReadError) as err:
        asyncio.run(client.async_get_calendar_treatments(START, END))
    assert err.value.reason == reason


@pytest.mark.parametrize("mutation", ["margin-13-hours", "sort-key", "eleventh-page"])
def test_calendar_transport_mutation_controls(client, monkeypatch, mutation):
    """Prove the named baseline tests fail for each forbidden legacy transport change."""
    if mutation == "eleventh-page":
        monkeypatch.setattr(api, "_CALENDAR_MAX_PAGES", 11)
        with pytest.raises(pytest.fail.Exception, match="DID NOT RAISE"):
            test_saturated_legacy_calendar_rejects_incomplete_results(
                client, monkeypatch, "more-than-ten-pages", "calendar_range_truncated",
            )
        return

    if mutation == "margin-13-hours":
        name = "async_get_calendar_treatments"
        old, new = "timedelta(hours=12)", "timedelta(hours=13)"
        reason = "calendar lower bound or equal-time cursor differs"
    else:
        name = "_async_get_treatment_rows"
        old, new = '"count": str(limit)', '"count": str(limit), "sort": "created_at"'
        reason = "unexpected legacy query keys"
    source = textwrap.dedent(inspect.getsource(getattr(api.NightscoutClient, name)))
    assert source.count(old) == 1, "Mutation anchor changed; review the control before accepting the candidate"
    namespace = {}
    # Only checked-in production source is modified, never external data. No file is changed.
    exec(compile(source.replace(old, new), "<calendar mutation>", "exec"), vars(api), namespace)
    monkeypatch.setattr(api.NightscoutClient, name, namespace[name])
    with pytest.raises(AssertionError, match=reason):
        test_calendar_rereads_the_inclusive_cursor_and_keeps_all_equal_time_ids(client, monkeypatch)


@pytest.mark.parametrize("failure", ["lost-cursor", "repeated-newer-id", "transport-failed"])
def test_legacy_calendar_never_returns_partial_results_after_a_valid_first_page(client, monkeypatch, failure):
    first = [row(f"newer-{index}", START + timedelta(seconds=index)) for index in reversed(range(PAGE_SIZE))]
    older = row("older", START - timedelta(seconds=1))
    if failure == "lost-cursor":
        second = [older]
        reason = "calendar_response_invalid"
    elif failure == "repeated-newer-id":
        second = [first[-1], row(first[0]["_id"], START - timedelta(seconds=1))]
        reason = "calendar_response_invalid"
    else:
        second = api.NightscoutConnectionError("server error")
        reason = "calendar_read_failed"
    monkeypatch.setattr(client, "_get", AsyncMock(side_effect=[first, second]))

    with pytest.raises(api.CalendarReadError) as err:
        asyncio.run(client.async_get_calendar_treatments(START, END))
    assert err.value.reason == reason


@pytest.mark.parametrize("page", [
    {"unexpected": []},
    [row(f"oversized-{index}") for index in range(PAGE_SIZE + 1)],
    ["not an object"],
    [row("", START)],
    [row("bad", created_at="not a timestamp")],
    [row("future", END + timedelta(milliseconds=1))],
    [row("past", START - timedelta(hours=12, milliseconds=1))],
    [row("old"), row("new", START + timedelta(seconds=1))],
    [row("duplicate"), row("duplicate")],
], ids=["not-list", "oversized", "not-object", "no-id", "bad-clock", "above", "below", "unsorted", "duplicate"])
def test_malformed_legacy_calendar_page_is_not_an_empty_calendar(client, monkeypatch, page):
    monkeypatch.setattr(client, "_get", AsyncMock(return_value=page))

    with pytest.raises(api.CalendarReadError) as err:
        asyncio.run(client.async_get_calendar_treatments(START, END))
    assert err.value.reason == "calendar_response_invalid"


@pytest.mark.parametrize("mode", ["legacy", "v3"])
@pytest.mark.parametrize(("error_type", "reason"), [
    (api.NightscoutResponseError, "calendar_response_invalid"),
    (api.NightscoutAuthError, "calendar_read_failed"),
])
def test_calendar_failure_reports_a_safe_reason(client, monkeypatch, mode, error_type, reason):
    client._use_v3 = mode == "v3"
    transport = "_protected_v3" if client.uses_v3 else "_get"
    monkeypatch.setattr(client, transport, AsyncMock(side_effect=error_type("synthetic response detail")))

    with pytest.raises(api.CalendarReadError) as err:
        asyncio.run(client.async_get_calendar_treatments(START, END))
    assert err.value.reason == reason
    assert "synthetic response detail" not in str(err.value)


def test_empty_calendar_ranges_and_empty_store_return_no_treatments(client, monkeypatch):
    # With no session, accidental transport calls on an empty interval fail.
    assert asyncio.run(client.async_get_calendar_treatments(START, START)) == []
    client._use_v3 = True
    assert asyncio.run(client.async_get_treatments(END, START)) == []

    monkeypatch.setattr(client, "_protected_v3", AsyncMock(return_value={"status": 200, "result": []}))
    assert asyncio.run(client.async_get_calendar_treatments(START, END)) == []
    assert asyncio.run(client.async_get_treatments(START, END)) == []

    client._use_v3 = False
    monkeypatch.setattr(client, "_get", legacy_calendar_transport([]))
    assert asyncio.run(client.async_get_calendar_treatments(START, END)) == []


@pytest.mark.parametrize(("pages", "message"), [
    ([[{"date": mills(START)}]], "Missing source identity"),
    ([[{"_id": "bad-time", "date": "not a timestamp"}]], "Unordered date page"),
    ([[{"_id": "same", "date": mills(START)}]] * 2, "Non-progressing collection page"),
    ([[{"_id": "older", "date": mills(START)}],
      [{"_id": "newer", "date": mills(START + timedelta(minutes=1))}]], "Unordered date page"),
], ids=["no-id", "bad-clock", "repeated-page", "newer-on-second-page"])
def test_v3_treatments_require_identity_order_and_page_progress(client, monkeypatch, pages, message):
    client._use_v3 = True
    payloads = [{"status": 200, "result": page} for page in pages]
    monkeypatch.setattr(client, "_protected_v3", AsyncMock(side_effect=payloads))

    with pytest.raises(api.NightscoutConnectionError, match=message):
        asyncio.run(client.async_get_treatments(START, END, limit=1))


@pytest.mark.parametrize("raw", ["", None, 12345, "not-a-timestamp", "2026-13-45T99:00:00Z"])
def test_parse_iso_rejects_empty_nonstring_and_invalid_values(raw):
    assert api._parse_iso(raw) is None


@pytest.mark.parametrize("payload", [None, [], {"status": 500, "result": []}, {"status": 200, "result": {}}])
def test_v3_result_rejects_unexpected_envelope(payload):
    with pytest.raises(api.NightscoutConnectionError, match="Unexpected v3 response from /api/v3/entries"):
        api._v3_result(payload, "/api/v3/entries", list)


def test_v3_calendar_rejects_unordered_created_at_page(client, monkeypatch):
    client._use_v3 = True
    unordered = {
        "status": 200,
        "result": [
            {"_id": "older", "created_at": iso(START)},
            {"_id": "newer", "created_at": iso(START + timedelta(minutes=1))},
        ],
    }
    monkeypatch.setattr(client, "_protected_v3", AsyncMock(return_value=unordered))

    with pytest.raises(api.CalendarReadError) as err:
        asyncio.run(client.async_get_calendar_treatments(START, END))
    assert err.value.reason == "calendar_read_failed"


def test_v3_treatments_reject_unordered_created_at_directly(client, monkeypatch):
    client._use_v3 = True
    pages = [
        {"status": 200, "result": [{"_id": "older", "created_at": iso(START)}]},
        {"status": 200, "result": [{"_id": "newer", "created_at": iso(START + timedelta(minutes=1))}]},
    ]
    monkeypatch.setattr(client, "_protected_v3", AsyncMock(side_effect=pages))

    with pytest.raises(api.NightscoutConnectionError, match="Unordered created_at page"):
        asyncio.run(client._v3_treatments(START, END, limit=1, calendar_range=True))


@pytest.mark.parametrize("mode", ["legacy", "v3"])
def test_calendar_rejects_invalid_occurrence_even_with_valid_storage_timestamp(client, monkeypatch, mode):
    client._use_v3 = mode == "v3"
    invalid = [row("valid"), row("bad-occurrence", mills="not a treatment clock")]
    if client.uses_v3:
        monkeypatch.setattr(client, "_protected_v3", AsyncMock(return_value={"status": 200, "result": invalid}))
    else:
        monkeypatch.setattr(client, "_get", legacy_calendar_transport(invalid))

    with pytest.raises(api.CalendarReadError) as err:
        asyncio.run(client.async_get_calendar_treatments(START, END))
    assert err.value.reason == "calendar_response_invalid"


def test_v3_calendar_includes_end_and_filters_subsecond_lower_bound(client, monkeypatch):
    lower = START - timedelta(hours=12)
    rows = [
        row("end", END, carbs="6.25", insulin="bad quantity"),
        row("lower", lower),
        row("before-lower", lower - timedelta(milliseconds=1)),
    ]
    client._use_v3 = True

    async def read(path, query):
        assert path == "/api/v3/treatments"
        assert query["sort$desc"] == "created_at"
        return {"status": 200, "result": [item for item in rows if item["created_at"] <= query["created_at$lte"]]}

    monkeypatch.setattr(client, "_protected_v3", read)
    treatments = asyncio.run(client.async_get_calendar_treatments(START, END))
    assert [(t.uid, t.time, t.carbs, t.insulin) for t in treatments] == [
        ("lower", lower, None, None), ("end", END, 6.25, None),
    ]


def test_legacy_treatment_poll_rejects_non_collection(client, monkeypatch):
    monkeypatch.setattr(client, "_get", AsyncMock(return_value={"entries": []}))
    with pytest.raises(api.NightscoutConnectionError, match="treatment_response_invalid"):
        asyncio.run(client.async_get_treatments(START, END))


def test_treatment_issue_counts_refresh_and_repeated_warnings_are_suppressed(client, monkeypatch, caplog):
    private_text = "synthetic private fixture"
    rows = [
        {"created_at": iso(START), "duration": private_text},
        {"created_at": iso(START), "duration": private_text},
        row("bad-time", mills=private_text),
    ]
    fetch = AsyncMock(return_value=rows)
    monkeypatch.setattr(client, "_get", fetch)

    def poll():
        issues = {}
        treatments = asyncio.run(client.async_get_treatments(START, END, issues=issues))
        return treatments, issues

    for _ in range(2):
        treatments, issues = poll()
        assert [(t.time, t.duration_min) for t in treatments] == [(START, None), (START, None)]
        assert issues == {"treatment_time_invalid": 1, "treatment_quantity_invalid": {"duration": 2}}
    warnings = [record.message for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 2
    assert any("treatment_quantity_invalid (duration," in message for message in warnings)
    assert any("treatment_time_invalid (time," in message for message in warnings)
    assert all(private_text not in message for message in warnings)

    fetch.return_value = []
    assert poll() == ([], {})
    fetch.return_value = rows
    caplog.clear()
    assert poll()[1] == {"treatment_time_invalid": 1, "treatment_quantity_invalid": {"duration": 2}}
    assert [record.message for record in caplog.records if record.levelno == logging.WARNING] == warnings


@pytest.mark.parametrize("marker", [
    {"found": True, "age": -1, "treatmentDate": mills(START)},
    {"found": True, "age": 0, "treatmentDate": 0},
], ids=["negative-age", "unknown-clock"])
def test_age_marker_rejects_invalid_numeric_values_when_offered(client, monkeypatch, marker):
    monkeypatch.setattr(client, "_get", AsyncMock(return_value={"cage": marker}))
    with pytest.raises(api.NightscoutConnectionError, match="Invalid Nightscout age property"):
        asyncio.run(client.async_get_age_markers())


def test_pump_properties_reject_non_object_instead_of_returning_unknown(client, monkeypatch):
    monkeypatch.setattr(client, "_get", AsyncMock(return_value=[]))
    with pytest.raises(api.NightscoutConnectionError, match="Unexpected pump properties response"):
        asyncio.run(client.async_get_reservoir())


def test_combined_read_rejects_malformed_properties(client, monkeypatch):
    monkeypatch.setattr(client, "_get", AsyncMock(return_value=[]))
    with pytest.raises(api.NightscoutConnectionError, match="Unexpected properties response"):
        asyncio.run(client.async_get_data())


def test_calculated_read_remains_available_when_legacy_treatments_fail(client, monkeypatch):
    async def fetch(path, query=None):
        if path == "/api/v1/treatments.json":
            raise api.NightscoutAuthError("treatments denied")
        assert path == f"/api/v2/properties/{api.PROPERTIES}"
        return {"iob": {"iob": 1.125, "source": "calculated"}}

    monkeypatch.setattr(client, "_get", fetch)
    with pytest.raises(api.NightscoutAuthError, match="treatments denied"):
        asyncio.run(client.async_get_data())
    calculated = asyncio.run(client.async_get_data(calculated_only=True))
    assert (calculated.iob, calculated.iob_source, calculated.treatments) == (1.125, "calculated", [])


def test_combined_v3_read_preserves_calculated_values_and_reads_current_collections(client, monkeypatch):
    client._use_v3 = True
    now = datetime.now(timezone.utc).replace(microsecond=0)
    calculated_at = now - timedelta(minutes=10)
    sample_at = now - timedelta(minutes=2)
    treatment_at = now + timedelta(minutes=15)
    treatment = row("future-note", treatment_at, date=mills(treatment_at), insulin="0.375")

    async def properties(path):
        assert path == f"/api/v2/properties/{api.PROPERTIES}"
        return {
            "iob": {"iob": 1.125, "source": "calculated"},
            "bgnow": {"last": 150, "mills": mills(calculated_at)},
            "delta": {"mgdl": 5, "display": "+5"},
        }

    async def collection(path, query):
        field = query["sort$desc"]
        if path == "/api/v3/entries":
            result = [{"date": mills(sample_at), "sgv": 155.5, "direction": "Flat"}]
        else:
            assert path == "/api/v3/treatments"
            upper = query[f"{field}$lt"]
            result = [treatment] if iso(treatment_at) < upper else []
        return {"status": 200, "result": result}

    monkeypatch.setattr(client, "_get", properties)
    monkeypatch.setattr(client, "_protected_v3", collection)

    data = asyncio.run(client.async_get_data())
    assert (data.glucose, data.glucose_time, data.direction, data.delta) == (155.5, sample_at, "Flat", None)
    assert (data.iob, data.iob_source, data.forecast_source_time) == (1.125, "calculated", calculated_at)
    assert [(t.uid, t.time, t.insulin) for t in data.treatments] == [("future-note", treatment_at, 0.375)]
    assert data.treatment_issues == {}
