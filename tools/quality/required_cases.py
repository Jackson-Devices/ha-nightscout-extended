"""Fail closed when mandatory pytest cases did not actually finish successfully."""

from collections import Counter
from pathlib import Path
import sys
import xml.etree.ElementTree as ET


FLAGS = ("neither", "urgent-only", "warn-only", "both")
MUTANTS = ("margin-13-hours", "sort-key", "eleventh-page")
V3_RAW = ("normal", "mmol-labelled", "39", "38", "numeric-string", "numeric-zero",
          "direction-canonical", "direction-lower", "direction-upper")
DIRECTIONS = (
    "TripleUp", "tripleup", "TRIPLEUP",
    "DoubleUp", "doubleup", "DOUBLEUP",
    "SingleUp", "singleup", "SINGLEUP",
    "FortyFiveUp", "fortyfiveup", "FORTYFIVEUP",
    "Flat", "flat", "FLAT",
    "FortyFiveDown", "fortyfivedown", "FORTYFIVEDOWN",
    "SingleDown", "singledown", "SINGLEDOWN",
    "DoubleDown", "doubledown", "DOUBLEDOWN",
    "TripleDown", "tripledown", "TRIPLEDOWN",
    "NONE", "none", "NOT COMPUTABLE",
    "not computable", "RATE OUT OF RANGE", "rate out of range",
)
RED_PATHS = (
    "auth-calendar_read_failed", "connection-calendar_read_failed", "non_json-calendar_response_invalid",
    "bad_list-calendar_response_invalid", "bad_row-calendar_response_invalid", "stalled-calendar_cursor_stalled",
    "truncated-calendar_range_truncated",
)


def cases(module, test, ids):
    return {(module, f"{test}[{item}]") for item in ids}


SUITES = {
    "ha": cases("test_sgv_wiring", "test_timeago_all_flag_combinations_and_boundaries", FLAGS),
    "api": cases("test_api_calendar_contracts", "test_calendar_transport_mutation_controls", MUTANTS),
    "parity": (
        cases("test_stock_parity", "test_card_timeago_all_flags_native_matrix", FLAGS)
        | cases("test_stock_parity", "test_v3_raw_only_glucose_matches_stock_bgnow", V3_RAW)
        | cases("test_stock_parity", "test_v3_direction_matches_native_plugin", DIRECTIONS)
        | cases("test_stock_parity", "test_v3_direction_matches_stock_http", DIRECTIONS)
        | cases("test_treatment_calendar_range", "test_calendar_read_failure_is_red", RED_PATHS)
        | {
            ("test_treatment_calendar_range", "test_calendar_cached_poll_fallback_mutation_is_rejected"),
            ("test_treatment_calendar_range", "test_calendar_stock_window"),
            ("test_treatment_calendar_range", "test_calendar_stock_busy_history_is_bounded"),
            ("test_treatment_calendar_range", "test_calendar_no_overlap_matches_pinned_main"),
            ("test_treatment_calendar_native", "test_shared_inputs_match_native_stock"),
        }
    ),
}


def verify(suite: str, path: Path) -> None:
    """Read the fresh, local JUnit report from the real pytest invocation."""
    required = SUITES[suite]
    data = path.read_bytes()
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("Unexpected XML declaration in pytest report")
    root = ET.fromstring(data)
    if root.tag not in {"testsuite", "testsuites"}:
        raise ValueError("Expected a pytest JUnit report")
    counts: Counter[tuple[str, str]] = Counter()
    invalid = []
    for case in root.iter("testcase"):
        key = (case.get("classname", "").split(".")[-1], case.get("name", ""))
        if key not in required:
            continue
        counts[key] += 1
        if any(child.tag in {"skipped", "error", "failure"} for child in case):
            invalid.append(key)
    missing = sorted(name for name in required if counts[name] != 1)
    if missing or invalid:
        raise ValueError(f"{suite}: missing/non-unique cases: {missing}; unsuccessful cases: {invalid}")
    print(f"{suite}: all {len(required)} required cases passed exactly once.")


if __name__ == "__main__":
    try:
        verify(sys.argv[1], Path(sys.argv[2]))
    except (IndexError, KeyError, OSError, ValueError, ET.ParseError) as exc:
        sys.exit(f"Required case gate failed: {exc}")
