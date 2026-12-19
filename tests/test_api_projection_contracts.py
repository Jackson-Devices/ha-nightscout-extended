"""Stock reading and treatment semantics at the API projection boundary."""

from datetime import datetime, timedelta, timezone

import pytest

from .standalone_nightscout.api import (
    _merge_v3_treatments,
    js_number,
    parse_properties,
    parse_treatments,
    raw_sgv_value,
)

START = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
START_MS = int(START.timestamp() * 1000)


@pytest.mark.parametrize(
    ("raw_value", "raw_direction", "display_value", "error_code", "display_direction"),
    [
        (39, "Flat", 39, None, "Flat"),
        (12, "SingleDown", None, 12, "SingleDown"),
        (12.5, 7, None, None, None),
    ],
    ids=["display-threshold", "integer-code", "fractional-raw-value"],
)
def test_properties_separates_newest_raw_cgm_from_delta_and_ar2(
    raw_value, raw_direction, display_value, error_code, display_direction,
):
    data = parse_properties(
        {
            "bgnow": {
                "last": 146.125,
                "mills": START_MS,
                "mean": 146.125,
                "sgvs": [
                    {"mills": START_MS + 60_000, "mgdl": raw_value, "direction": raw_direction},
                    {"mills": START_MS + 120_000, "mgdl": 165},
                    {"mills": START_MS - 60_000, "mgdl": 10},
                ],
            },
            "delta": {"mgdl": -2.375, "display": "-2", "mean5MinsAgo": 148.5},
            "direction": {"value": "FortyFiveUp"},
        },
        now=START + timedelta(minutes=1),
    )

    current = START + timedelta(minutes=1)
    assert (data.glucose, data.glucose_time, data.cgm_error_code) == (display_value, current, error_code)
    assert (data.alarm_glucose, data.alarm_glucose_time) == (raw_value, current)
    assert data.direction == display_direction
    assert (data.delta, data.delta_display, data.delta_recent_mean, data.delta_previous_mean) == (None,) * 4
    assert data.forecast_source_time == START


@pytest.mark.parametrize(
    "bad_row",
    ["malformed", {"mills": True}, {"mills": 1e100}],
    ids=["non-object", "boolean-timestamp", "outside-datetime-range"],
)
def test_properties_retains_filtered_measurement_if_raw_bucket_is_invalid(bad_row):
    data = parse_properties(
        {
            "bgnow": {
                "last": 146.125,
                "mills": START_MS,
                "mean": 146.125,
                "sgvs": [{"mills": START_MS + 60_000, "mgdl": 12}, bad_row],
            },
            "delta": {"mgdl": -2.375, "display": "-2", "mean5MinsAgo": 148.5},
            "direction": {"value": "FortyFiveDown"},
        },
        now=START + timedelta(minutes=2),
    )

    assert (data.glucose, data.glucose_time, data.direction) == (146.125, START, "FortyFiveDown")
    assert (data.alarm_glucose, data.alarm_glucose_time, data.cgm_error_code) == (None, None, None)
    assert (data.delta, data.delta_display, data.delta_recent_mean, data.delta_previous_mean) == (
        -2.375, "-2", 146.125, 148.5,
    )


def test_ar2_uses_first_valid_forecast_point_when_bgnow_has_no_clock():
    data = parse_properties(
        {"ar2": {"forecast": {"predicted": [
            {"mills": START_MS + 602_000, "mgdl": 151.875},
            "malformed",
            {"mills": START_MS, "mgdl": "Infinity"},
            {"mills": START_MS + 302_000, "mgdl": "150.125"},
        ]}}},
        now=START,
    )

    assert data.glucose_time is None
    assert data.forecast_source_time == START
    assert [(point.time, point.mgdl) for point in data.forecast] == [
        (START + timedelta(minutes=5, seconds=2), 150.125),
        (START + timedelta(minutes=10, seconds=2), 151.875),
    ]
    assert data.forecast_at(10) == data.forecast[1]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("\ufeff -.375e+1 ", -3.75),
        ([["+1.25e-1"]], 0.125),
        ([None], 0.0),
        ([True], None),
        ([{"sgv": 146}], None),
        ("0B102", None),
        ("0x", None),
        ("-0x10", None),
        ("1e309", None),
    ],
)
def test_finite_javascript_number_conversion(value, expected):
    assert js_number(value) == expected


# ECMAScript WhiteSpace and LineTerminator (not Python str.isspace()).
_JS_TRIM_CODEPOINTS = (
    0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x20, 0xA0, 0x1680,
    *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000, 0xFEFF,
)
_NON_JS_TRIM_CODEPOINTS = (0x1C, 0x1D, 0x1E, 0x1F, 0x85, 0x180E, 0x200B)
_NUMBER_TRIM_CASES = [
    pytest.param(value, expected, id=f"U+{codepoint:04X}-{shape}")
    for codepoint in (*_JS_TRIM_CODEPOINTS, *_NON_JS_TRIM_CODEPOINTS)
    for shape, value, number in (
        ("surround", chr(codepoint) + "42" + chr(codepoint), 42.0),
        ("empty", chr(codepoint), 0.0),
        ("array", [chr(codepoint) + "42" + chr(codepoint)], 42.0),
    )
    for expected in [number if codepoint in _JS_TRIM_CODEPOINTS else None]
] + [
    pytest.param("\ufeff \ufeff42\ufeff \ufeff", 42.0, id="mixed-bom"),
    pytest.param(["\ufeff \ufeff42"], 42.0, id="mixed-bom-array"),
    pytest.param("\ufeff \ufeff ", 0.0, id="mixed-bom-empty"),
]


@pytest.mark.parametrize(("value", "expected"), _NUMBER_TRIM_CASES)
def test_js_number_ecmascript_whitespace(value, expected):
    # Expected values independently checked against Node Number(JSON.parse(...)).
    assert js_number(value) == expected
    assert raw_sgv_value({"sgv": value}) == expected
    issues = []
    events = _merge_v3_treatments(
        [{"_id": "dose", "date": START_MS, "carbs": value, "insulin": 0.125}],
        START,
        START + timedelta(minutes=1),
        on_issue=lambda *issue: issues.append(issue),
    )
    assert len(events) == 1
    assert events[0].uid == "dose"
    assert (events[0].carbs, events[0].insulin, events[0].time) == (expected, 0.125, START)
    assert issues == ([("treatment_quantity_invalid", "carbs", "dose")] if expected is None else [])


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ({"mbg": 0, "sgv": "146.125"}, 146.125),
        ({"mbg": "0", "sgv": "146.125"}, None),
        ({"mbg": float("nan"), "sgv": "146.125"}, 146.125),
    ],
    ids=["numeric-zero-mbg", "truthy-string-mbg", "nonfinite-mbg"],
)
def test_mbg_precedence_uses_stock_truthiness(row, expected):
    assert raw_sgv_value(row) == expected


def test_v1_treatments_keep_native_amounts_and_report_malformed_rows_and_fields():
    issues = []
    treatments = parse_treatments(
        [
            {"_id": "bad-time", "mills": True, "created_at": START.isoformat()},
            {
                "_id": "dose",
                "mills": START_MS,
                "eventType": "Meal Bolus",
                "enteredBy": "synthetic-uploader",
                "notes": "  dose note  ",
                "carbs": -0.375,
                "insulin": 0.125,
                "duration": 1.25,
                "endmills": START_MS + 90_500,
            },
            "bad-row",
            {"_id": "bad-amounts", "mills": START_MS + 60_000, "carbs": "6.5", "insulin": 1 << 1024},
            {"_id": "zero", "mills": START_MS - 60_000, "carbs": 0, "insulin": -0.0},
        ],
        on_issue=lambda *issue: issues.append(issue),
    )

    assert [event.uid for event in treatments] == ["zero", "dose", "bad-amounts"]
    zero, dose, bad_amounts = treatments
    assert (zero.carbs, zero.insulin) == (None, None)
    assert (dose.carbs, dose.insulin, dose.duration_min) == (-0.375, 0.125, 1.25)
    assert (dose.time, dose.end_time) == (START, START + timedelta(seconds=90, milliseconds=500))
    assert dose.time.tzinfo is timezone.utc
    assert (dose.entered_by, dose.notes) == ("synthetic-uploader", "  dose note  ")
    assert (bad_amounts.carbs, bad_amounts.insulin) == (None, None)
    assert set(issues) == {
        ("treatment_time_invalid", "row", "2"),
        ("treatment_time_invalid", "time", "bad-time"),
        ("treatment_quantity_invalid", "carbs", "bad-amounts"),
        ("treatment_quantity_invalid", "insulin", "bad-amounts"),
    }


def test_v1_treatments_rejects_an_object_in_place_of_the_collection():
    assert parse_treatments({"_id": "event", "mills": START_MS}) == []


def test_v3_treatment_merge_keeps_stored_identity_intervals_and_half_open_order():
    end = START + timedelta(minutes=5)
    rows = [
        {"_id": "at-end", "date": START_MS + 300_000},
        {"identifier": "dose-alias", "date": START_MS, "srvModified": 2,
         "carbs": "-.375", "insulin": "+1.25e-1", "durationInMilliseconds": "90030",
         "enteredBy": "synthetic-uploader"},
        {"_id": "removed", "date": START_MS + 120_000, "srvModified": 2, "isValid": False},
        {"_id": "at-start", "date": START_MS, "srvModified": 1},
        {"_id": "dose", "identifier": "dose-alias", "date": START_MS + 180_000, "srvModified": 1},
        {"_id": "removed", "date": START_MS + 120_000, "srvModified": 2, "carbs": 15},
        {"_id": "before-start", "date": START_MS - 1},
        {"_id": "first", "date": START_MS + 60_000, "created_at": end.isoformat()},
    ]

    events = _merge_v3_treatments(rows, START, end)

    assert [(event.uid, event.time) for event in events] == [
        ("dose", START), ("at-start", START), ("first", START + timedelta(minutes=1)),
    ]
    dose = events[0]
    assert (dose.carbs, dose.insulin, dose.duration_min) == (-0.375, 0.125, 1.5005)
    assert dose.end_time == START + timedelta(seconds=90, milliseconds=30)
    assert dose.entered_by == "synthetic-uploader"


def test_v3_treatment_merge_preserves_distinct_rows_when_an_alias_conflicts():
    rows = [
        {"_id": "storage-a", "identifier": "shared", "date": START_MS, "carbs": "1.125"},
        {"_id": "storage-b", "identifier": "shared", "date": START_MS, "carbs": "2.25"},
        {"identifier": "shared", "date": START_MS, "carbs": "3.375", "srvModified": 10},
    ]

    events = _merge_v3_treatments(rows, START, START + timedelta(minutes=1))

    assert [(event.uid, event.carbs) for event in events] == [
        ("storage-a", 1.125), ("storage-b", 2.25), ("shared", 3.375),
    ]
