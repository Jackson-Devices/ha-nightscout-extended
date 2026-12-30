"""Fail closed when mandatory pytest cases did not actually finish successfully."""

from collections import Counter
from pathlib import Path
import sys
import xml.etree.ElementTree as ET


FLAGS = ("neither", "urgent-only", "warn-only", "both")
MUTANTS = ("margin-13-hours", "sort-key", "eleventh-page")
V3_RAW = (
    "normal", "mmol-labelled", "39", "38", "numeric-string", "numeric-zero",
    "direction-canonical", "direction-lower", "direction-upper",
)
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
NUMBER_CODEPOINTS = (
    *range(0x09, 0x0E), *range(0x1C, 0x21), 0x85, 0xA0, 0x1680, 0x180E,
    *range(0x2000, 0x200C), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000, 0xFEFF,
)
NUMBER_CASES = tuple(
    f"U+{cp:04X}-{shape}" for cp in NUMBER_CODEPOINTS for shape in ("surround", "empty", "array")
) + ("mixed-bom", "mixed-bom-array", "mixed-bom-empty")
RED_PATHS = (
    "auth-calendar_read_failed", "connection-calendar_read_failed", "non_json-calendar_response_invalid",
    "bad_list-calendar_response_invalid", "bad_row-calendar_response_invalid", "stalled-calendar_cursor_stalled",
    "truncated-calendar_range_truncated",
)
ALARM_COMBOS = tuple(
    f"{unit}-{bits:04b}" for unit in ("mgdl", "mmol") for bits in range(16)
)
ALARM_ELIGIBILITY = (
    "missing-settings", "none-mgdl", "nan-mgdl", "pos-inf-mgdl", "neg-inf-mgdl",
    "error-code-38", "error-code-39", "error-code-39-float", "missing-source-time",
    "future-by-1ms", "age-0ms-eligible", "age-599999ms-eligible", "age-600000ms-expired",
    "age-600001ms-expired",
)
ALARM_MUTANTS = (
    "mgdl-lt-39", "freshness-gt", "urgent-high-ge", "high-ge", "urgent-low-le",
    "low-le", "mmol-factor-180182",
)
SGV_MUTANTS = (
    "history-incomplete-header", "mbg-before-sgv", "v3-glucose-gt-39",
    "v3-glucose-ge-38", "direction-text-guard",
)
HISTORY_HEADER_CASES = (
    "header-true", "header-case-trimmed", "header-false", "header-absent", "headers-non-mapping",
)
METADATA_FUZZ_CASES = ("list", "dict", "int", "bool", "empty-str", "none")
THRESHOLD_ORDER_VIOLATIONS = (
    "equal-low", "equal-target", "equal-high",
    "inverted-low", "inverted-target", "inverted-high",
)


def cases(module, test, ids):
    return {(module, f"{test}[{item}]") for item in ids}


SUITES = {
    "ha": (
        cases("test_sgv_wiring", "test_timeago_all_flag_combinations_and_boundaries", FLAGS)
        | cases("test_coordinator_contracts", "test_forecast_expiry_timeago_all_4_flag_combinations", FLAGS)
        | cases(
            "test_threshold_settings",
            "test_misordered_site_thresholds_all_adjacent_violations",
            THRESHOLD_ORDER_VIOLATIONS,
        )
        | {
            ("test_sgv_wiring", "test_ac4_inclusive_timeago_mutation_is_rejected"),
            ("test_sgv_wiring", "test_ac4_coordinator_raw_over_legacy_mutation_is_rejected"),
            ("test_alarm_options", "test_alarm_threshold_override_all_16_presence_combinations"),
            ("test_alarm_options", "test_timeago_edge_values_and_all_flag_combinations"),
        }
    ),
    "api": (
        cases("test_api_calendar_contracts", "test_calendar_transport_mutation_controls", MUTANTS)
        | cases("test_api_projection_contracts", "test_js_number_ecmascript_whitespace", NUMBER_CASES)
        | cases("test_alarm_truth_table", "test_simple_alarm_all_16_flag_combinations_both_units", ALARM_COMBOS)
        | cases("test_alarm_truth_table", "test_simple_alarm_eligibility_and_freshness_truth_table", ALARM_ELIGIBILITY)
        | cases("test_alarm_truth_table", "test_alarm_mutation_controls", ALARM_MUTANTS)
        | cases("test_sgv_mutations", "test_sgv_and_properties_mutation_controls", SGV_MUTANTS)
        | cases("test_sgv_mutations", "test_v3_history_incomplete_header_triggers_reconciliation", HISTORY_HEADER_CASES)
        | cases("test_sgv_mutations", "test_parse_properties_rejects_malformed_nonstring_metadata", METADATA_FUZZ_CASES)
        | {
            ("test_ac4_mutations", "test_ac4_units_conversion_mutation_is_rejected"),
            ("test_ac4_mutations", "test_ac4_raw_over_legacy_mutation_is_rejected"),
            ("test_ac4_mutations", "test_ac4_python_float_mutation_is_rejected"),
        }
    ),
    "parity": (
        cases("test_stock_parity", "test_card_timeago_all_flags_native_matrix", FLAGS)
        | cases("test_stock_parity", "test_v3_raw_only_glucose_matches_stock_bgnow", V3_RAW)
        | cases("test_stock_parity", "test_v3_direction_matches_native_plugin", DIRECTIONS)
        | cases("test_stock_parity", "test_v3_direction_matches_stock_http", DIRECTIONS)
        | cases("test_treatment_calendar_range", "test_calendar_read_failure_is_red", RED_PATHS)
        | {
            ("test_simple_alarm", "test_all_16_alarm_flag_combinations_match_stock_oracle"),
            ("test_stock_parity", "test_raw_number_whitespace_matches_javascript"),
            ("test_treatment_calendar_range", "test_calendar_cached_poll_fallback_mutation_is_rejected"),
            ("test_treatment_calendar_range", "test_calendar_stock_window"),
            ("test_treatment_calendar_range", "test_calendar_stock_busy_history_is_bounded"),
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
