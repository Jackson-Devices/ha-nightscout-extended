"""Stock treatment occurrence clocks, durations, and normalized records."""

from datetime import datetime, timedelta, timezone

import pytest

from .standalone_nightscout.api import parse_treatments
from .standalone_nightscout.treatment_time import treatment_end, treatment_start

START = datetime(2026, 1, 8, 12, tzinfo=timezone.utc)
START_MS = 1_767_873_600_000


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        pytest.param(
            {"mills": "\u00a01767873600123\ufeff", "created_at": "2026-01-09T12:00:00Z"},
            START + timedelta(milliseconds=123), id="stored-mills-take-priority",
        ),
        pytest.param(
            {"created_at": "2026-01-08T07:00:00.123999-05:00", "sysTime": "2026-01-09T12:00:00Z"},
            START + timedelta(milliseconds=123), id="offset-and-stock-millisecond-precision",
        ),
        pytest.param({"sysTime": "2026-01-08T12:00:00"}, START, id="naive-systime-defaults-to-utc"),
        pytest.param({"date": START_MS}, START, id="legacy-date"),
        pytest.param({"mills": True, "date": START_MS}, None, id="boolean-mills-do-not-fall-back"),
        pytest.param({"mills": "\u00a0\ufeff"}, None, id="empty-mills-is-unknown"),
        pytest.param({"mills": "Infinity"}, None, id="invalid-mills"),
        pytest.param({"mills": 1e100}, None, id="timestamp-out-of-range"),
        pytest.param({"created_at": 42, "sysTime": "2026-01-08T12:00:00Z"}, None, id="invalid-created-at-type"),
        pytest.param({"created_at": "2026-02-30T12:00:00Z"}, None, id="invalid-created-at-date"),
        pytest.param({}, None, id="no-occurrence-time"),
    ],
)
def test_occurrence_clock_precedence_and_validation(item, expected):
    when = treatment_start(item)
    if expected is None:
        assert when is None
    else:
        assert when is not None and when.utcoffset() is not None
        assert when.astimezone(timezone.utc) == expected


@pytest.mark.parametrize(
    ("raw_duration", "minutes", "invalid"),
    [
        pytest.param(None, 0, [], id="null"),
        pytest.param([], 0, [], id="empty-array"),
        pytest.param([None], 0, [], id="array-of-null"),
        pytest.param([["\u00a0+1.25e1\ufeff"]], 12.5, [], id="nested-singleton-array"),
        pytest.param("\u00a0\ufeff", 0, [], id="js-whitespace"),
        pytest.param("0x10", 16, [], id="hexadecimal"),
        pytest.param("0o10", 8, [], id="octal"),
        pytest.param("0b10", 2, [], id="binary"),
        pytest.param([1, 2], None, ["duration"], id="non-numeric-array"),
        pytest.param([True], None, ["duration"], id="array-of-boolean"),
        pytest.param({}, None, ["duration"], id="object"),
        pytest.param("1_000", None, ["duration"], id="invalid-numeric-syntax"),
        pytest.param("1e999", None, ["duration"], id="nonfinite-decimal"),
        pytest.param(10**400, None, ["duration"], id="numeric-overflow"),
    ],
)
def test_v1_minutes_follow_stock_number_coercion(raw_duration, minutes, invalid):
    assert treatment_end({"duration": raw_duration}, START) == (
        minutes, START + timedelta(minutes=minutes or 0), invalid,
    )


@pytest.mark.parametrize(
    ("item", "minutes", "end_offset_ms", "invalid"),
    [
        pytest.param({"durationInMilliseconds": 90000}, 2, 90000, [], id="minutes-round-half-up"),
        pytest.param({"duration": 3, "durationInMilliseconds": 90500}, 3, 90500, [], id="exact-ms-end"),
        pytest.param({"durationInMilliseconds": 0}, None, None, [], id="zero-ms-is-a-point"),
        pytest.param({"duration": 3, "durationInMilliseconds": -1}, 3, None, [], id="negative-ms-is-a-point"),
        pytest.param(
            {"duration": 3, "durationInMilliseconds": "broken"},
            3, None, ["durationInMilliseconds"], id="invalid-ms-do-not-use-minute-fallback",
        ),
        pytest.param(
            {"duration": 3, "durationInMilliseconds": 1e100},
            3, None, ["durationInMilliseconds"], id="end-out-of-range",
        ),
        pytest.param(
            {"duration": 3, "durationInMilliseconds": 90500, "endmills": START_MS + 288123},
            3, 288123, [], id="stored-end-takes-priority",
        ),
        pytest.param(
            {"duration": 3, "endmills": "invalid"}, 3, None, ["endmills"], id="invalid-stored-end",
        ),
        pytest.param({"duration": 3, "endmills": None}, 3, 180000, [], id="null-end-uses-duration"),
    ],
)
def test_explicit_end_priority_and_millisecond_durations(item, minutes, end_offset_ms, invalid):
    end = None if end_offset_ms is None else START + timedelta(milliseconds=end_offset_ms)
    assert treatment_end(item, START) == (minutes, end, invalid)


def test_normalized_stock_records_keep_valid_quantities_and_report_bad_time_fields():
    records = [
        {"_id": "discarded", "mills": "invalid", "created_at": "2026-01-08T12:00:00Z"},
        {"_id": "point", "sysTime": "2026-01-08T12:00:00.123999", "durationInMilliseconds": "invalid"},
        {"_id": "stock", "date": START_MS, "duration": "0x10", "carbs": 12.75, "insulin": 0.0625},
    ]
    issues = []
    treatments = parse_treatments(records, on_issue=lambda *issue: issues.append(issue))

    assert [item.uid for item in treatments] == ["stock", "point"]
    stock, point = treatments
    assert (stock.time, stock.end_time, stock.duration_min) == (START, START + timedelta(minutes=16), 16)
    assert (stock.carbs, stock.insulin) == (12.75, 0.0625)
    assert point.time == START + timedelta(milliseconds=123)
    assert point.end_time is None
    assert issues == [
        ("treatment_time_invalid", "time", "discarded"),
        ("treatment_quantity_invalid", "durationInMilliseconds", "point"),
    ]
