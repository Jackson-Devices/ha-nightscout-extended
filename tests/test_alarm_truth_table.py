"""Exhaustive boolean-combination truth table and mutation controls for Nightscout simple alarms.

Every combination of the four stock enable flags (2^4 = 16) is exercised across strict boundaries,
both display units (mg/dl and mmol with Nightscout's 18.01559 factor and JS Math.round ties to +inf),
overlapping threshold precedence, eligibility/freshness edges, and seven targeted mutation controls.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import inspect
from itertools import product
from math import floor, isfinite
import textwrap

import pytest

from .standalone_nightscout import alarm

NOW = datetime(2026, 1, 8, 12, 0, tzinfo=UTC)
THRESHOLDS = {"urgent_low": 52, "low": 72, "high": 180, "urgent_high": 250}
BOUNDARY_READINGS = (
    40, 51, 52, 53, 71, 72, 73, 120, 179, 180, 181, 182, 249, 250, 251, 252, 401,
)
FLAG_KEYS = ("urgent_low", "low", "high", "urgent_high")


def _flag_id(bits: tuple[bool, bool, bool, bool]) -> str:
    return "".join(str(int(b)) for b in bits)


ALL_16_FLAG_COMBOS = [
    pytest.param(
        dict(zip(FLAG_KEYS, bits, strict=True)),
        units,
        id=f"{units.replace('/', '')}-{_flag_id(bits)}",
    )
    for units in ("mg/dl", "mmol")
    for bits in product((False, True), repeat=4)
]


def _independent_stock_alarm(mgdl: float, thresholds: dict[str, float], enabled: dict[str, bool], units: str) -> str:
    """Independent specification of Nightscout 15.0.6 lib/plugins/simplealarms.js + lib/units.js."""

    def scale(val: float) -> float:
        if units == "mmol":
            tenth = val / 18.01559 * 10
            whole = floor(tenth)
            return (whole + (1 if tenth - whole >= 0.5 else 0)) / 10
        return val

    g = scale(mgdl)
    result = "none"
    if enabled["urgent_high"] and g > scale(thresholds["urgent_high"]):
        result = "urgent_high"
    elif enabled["high"] and g > scale(thresholds["high"]):
        result = "high"
    if enabled["urgent_low"] and g < scale(thresholds["urgent_low"]):
        result = "urgent_low"
    elif enabled["low"] and g < scale(thresholds["low"]):
        result = "low"
    return result


@pytest.mark.parametrize(("enabled", "units"), ALL_16_FLAG_COMBOS)
def test_simple_alarm_all_16_flag_combinations_both_units(enabled, units):
    """Exhaust all 16 flag combinations x 17 boundary readings x 2 units (544 cases) + overlap precedence."""
    source_time = NOW - timedelta(minutes=1)
    expected_deadline = source_time + timedelta(minutes=10)
    settings = {"units": units, "thresholds_mgdl": THRESHOLDS, "enabled": enabled}

    for mgdl in BOUNDARY_READINGS:
        got_alarm, got_until = alarm.evaluate_simple_alarm(mgdl, source_time, settings, NOW)
        expected = _independent_stock_alarm(mgdl, THRESHOLDS, enabled, units)
        assert got_alarm == expected, f"units={units} enabled={enabled} mgdl={mgdl}: got {got_alarm}, want {expected}"
        assert got_until == expected_deadline

    # Overlapping thresholds prove stock's independent low-side override:
    # mgdl=175 is simultaneously > high/urgent_high AND < low/urgent_low.
    overlap_thresholds = {"urgent_low": 200, "low": 220, "high": 100, "urgent_high": 150}
    overlap_settings = {"units": units, "thresholds_mgdl": overlap_thresholds, "enabled": enabled}
    got_overlap, got_until = alarm.evaluate_simple_alarm(175, source_time, overlap_settings, NOW)
    expected_overlap = _independent_stock_alarm(175, overlap_thresholds, enabled, units)
    assert got_overlap == expected_overlap
    assert got_until == expected_deadline


@pytest.mark.parametrize(
    ("mgdl", "age_ms", "has_settings", "expected"),
    [
        pytest.param(300, 60_000, False, None, id="missing-settings"),
        pytest.param(None, 60_000, True, None, id="none-mgdl"),
        pytest.param(float("nan"), 60_000, True, None, id="nan-mgdl"),
        pytest.param(float("inf"), 60_000, True, None, id="pos-inf-mgdl"),
        pytest.param(float("-inf"), 60_000, True, None, id="neg-inf-mgdl"),
        pytest.param(38, 60_000, True, None, id="error-code-38"),
        pytest.param(39, 60_000, True, None, id="error-code-39"),
        pytest.param(39.0, 60_000, True, None, id="error-code-39-float"),
        pytest.param(300, None, True, None, id="missing-source-time"),
        pytest.param(300, -1, True, None, id="future-by-1ms"),
        pytest.param(300, 0, True, "urgent_high", id="age-0ms-eligible"),
        pytest.param(300, 599_999, True, "urgent_high", id="age-599999ms-eligible"),
        pytest.param(300, 600_000, True, None, id="age-600000ms-expired"),
        pytest.param(300, 600_001, True, None, id="age-600001ms-expired"),
    ],
)
def test_simple_alarm_eligibility_and_freshness_truth_table(mgdl, age_ms, has_settings, expected):
    settings = (
        {"units": "mg/dl", "thresholds_mgdl": THRESHOLDS, "enabled": dict.fromkeys(FLAG_KEYS, True)}
        if has_settings
        else None
    )
    source_time = None if age_ms is None else NOW - timedelta(milliseconds=age_ms)
    got_alarm, got_until = alarm.evaluate_simple_alarm(mgdl, source_time, settings, NOW)
    assert got_alarm == expected
    if expected is None:
        assert got_until is None
    else:
        assert source_time is not None
        assert got_until == source_time + timedelta(minutes=10)


def _assert_alarm_invariants():
    all_on = dict.fromkeys(FLAG_KEYS, True)
    mgdl_settings = {"units": "mg/dl", "thresholds_mgdl": THRESHOLDS, "enabled": all_on}
    fresh = NOW - timedelta(minutes=1)

    # Strict mgdl <= 39 exclusion.
    assert alarm.evaluate_simple_alarm(39, fresh, mgdl_settings, NOW) == (None, None), "mgdl <= 39 exclusion"
    # Strict 10-minute freshness expiry.
    assert alarm.evaluate_simple_alarm(300, NOW - timedelta(minutes=10), mgdl_settings, NOW) == (
        None,
        None,
    ), "freshness >= 10m expiry"
    # Strict inequalities at every threshold.
    assert alarm.evaluate_simple_alarm(250, fresh, mgdl_settings, NOW)[0] == "high", "urgent_high strict >"
    assert alarm.evaluate_simple_alarm(180, fresh, mgdl_settings, NOW)[0] == "none", "high strict >"
    assert alarm.evaluate_simple_alarm(52, fresh, mgdl_settings, NOW)[0] == "low", "urgent_low strict <"
    assert alarm.evaluate_simple_alarm(72, fresh, mgdl_settings, NOW)[0] == "none", "low strict <"
    # Nightscout's 18.01559 mmol conversion factor (300 -> 16.7 vs 299 -> 16.6; wrong 18.0182 maps 300 -> 16.6).
    mmol_edge = {
        "units": "mmol",
        "thresholds_mgdl": {"urgent_low": 52, "low": 72, "high": 180, "urgent_high": 299},
        "enabled": all_on,
    }
    assert alarm.evaluate_simple_alarm(300, fresh, mmol_edge, NOW)[0] == "urgent_high", "mmol factor 18.01559"


def _mutate_alarm(monkeypatch, old: str, new: str):
    source = textwrap.dedent(inspect.getsource(alarm.evaluate_simple_alarm))
    assert source.count(old) == 1, f"Mutation anchor missing or ambiguous: {old!r}"
    namespace: dict[str, object] = {}
    exec(compile(source.replace(old, new), "<alarm mutation>", "exec"), vars(alarm), namespace)
    monkeypatch.setattr(alarm, "evaluate_simple_alarm", namespace["evaluate_simple_alarm"])


@pytest.mark.parametrize(
    ("kind", "old", "new", "reason"),
    [
        pytest.param("code", "mgdl <= 39", "mgdl < 39", "mgdl <= 39 exclusion", id="mgdl-lt-39"),
        pytest.param(
            "code", "now - source_time >= _FRESHNESS", "now - source_time > _FRESHNESS",
            "freshness >= 10m expiry", id="freshness-gt",
        ),
        pytest.param(
            "code",
            'glucose > _scale_mgdl(thresholds["urgent_high"], units)',
            'glucose >= _scale_mgdl(thresholds["urgent_high"], units)',
            "urgent_high strict >",
            id="urgent-high-ge",
        ),
        pytest.param(
            "code",
            'glucose > _scale_mgdl(thresholds["high"], units)',
            'glucose >= _scale_mgdl(thresholds["high"], units)',
            "high strict >",
            id="high-ge",
        ),
        pytest.param(
            "code",
            'glucose < _scale_mgdl(thresholds["urgent_low"], units)',
            'glucose <= _scale_mgdl(thresholds["urgent_low"], units)',
            "urgent_low strict <",
            id="urgent-low-le",
        ),
        pytest.param(
            "code",
            'glucose < _scale_mgdl(thresholds["low"], units)',
            'glucose <= _scale_mgdl(thresholds["low"], units)',
            "low strict <",
            id="low-le",
        ),
        pytest.param("const", "_MMOL_TO_MGDL", "18.0182", "mmol factor 18.01559", id="mmol-factor-180182"),
    ],
)
def test_alarm_mutation_controls(monkeypatch, kind, old, new, reason):
    """Prove seven safety-critical mutations in alarm.py are caught immediately."""
    assert isfinite(alarm._MMOL_TO_MGDL)
    _assert_alarm_invariants()
    if kind == "const":
        monkeypatch.setattr(alarm, old, float(new))
    else:
        _mutate_alarm(monkeypatch, old, new)
    with pytest.raises(AssertionError, match=reason):
        _assert_alarm_invariants()
