"""Offline differential for the later review-cited runtime at c6a0d8e."""

from datetime import datetime, timedelta, timezone

from .support import HERE, node, report

from custom_components.nightscout_extended.api import parse_treatments

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
START = "2026-01-12T13:00:00.000Z"
START_MILLS = 1768222800000


def test_general_treatment_end_matches_review_cited_nightscout():
    cases = {
        "no-duration": {},
        "numeric-string": {"duration": "30"},
        "hex-string": {"duration": "0x1e"},
        "array": {"duration": [30]},
        "malformed-minute": {"duration": "not-a-number"},
        "negative-minute": {"duration": -5},
        "zero-minute": {"duration": 0},
        "millisecond-precision": {"durationInMilliseconds": 1830001},
        "numeric-string-ms": {"durationInMilliseconds": "1830001"},
        "preferred-ms": {"duration": "45", "durationInMilliseconds": "1830001"},
        "malformed-preferred-ms": {"duration": 45, "durationInMilliseconds": "not-a-number"},
        "negative-preferred-ms": {"duration": 45, "durationInMilliseconds": -1000},
        "zero-preferred-ms": {"duration": 45, "durationInMilliseconds": 0},
        "explicit-original-mills": {"mills": START_MILLS - 60000, "duration": "30"},
        "zero-original-mills": {"mills": 0, "duration": 30},
        "explicit-end": {"endmills": START_MILLS + 1800001, "duration": 30},
        "null-end": {"endmills": None, "duration": 30},
    }
    payload = [
        {"_id": uid, "created_at": START, "eventType": "Note", **values}
        for uid, values in cases.items()
    ]
    expected = {item["uid"]: item for item in node(HERE / "test_treatment_calendar_later_runtime.mjs", payload)}
    actual = {item.uid: item for item in parse_treatments(payload)}
    assert set(actual) == set(expected) == set(cases)

    mismatches = []
    for uid, treatment in actual.items():
        fields = {
            "mills": (treatment.time - EPOCH) // timedelta(milliseconds=1),
            "endmills": (
                None if treatment.end_time is None
                else (treatment.end_time - EPOCH) // timedelta(milliseconds=1)
            ),
        }
        if "duration" not in cases[uid]:
            fields["synthesizedMinutes"] = treatment.duration_min
        mismatches.extend(
            {"what": field, "case": uid, "actual": value, "expected": expected[uid][field]}
            for field, value in fields.items()
            if value != expected[uid][field]
        )
    assert not mismatches, report(mismatches)
