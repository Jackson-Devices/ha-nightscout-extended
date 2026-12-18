"""Fail closed when mandatory pytest cases did not actually finish successfully."""

from collections import Counter
from pathlib import Path
import sys
import xml.etree.ElementTree as ET


FLAGS = ("neither", "urgent-only", "warn-only", "both")
SUITES = {
    "ha": ("test_sgv_wiring", "test_timeago_all_flag_combinations_and_boundaries"),
    "parity": ("test_stock_parity", "test_card_timeago_all_flags_native_matrix"),
}


def verify(suite: str, path: Path) -> None:
    """Read the fresh, local JUnit report from the real pytest invocation."""
    module, test = SUITES[suite]
    required = {f"{test}[{flag}]" for flag in FLAGS}
    data = path.read_bytes()
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("Unexpected XML declaration in pytest report")
    root = ET.fromstring(data)
    if root.tag not in {"testsuite", "testsuites"}:
        raise ValueError("Expected a pytest JUnit report")
    counts: Counter[str] = Counter()
    invalid = []
    for case in root.iter("testcase"):
        name = case.get("name", "")
        if case.get("classname", "").split(".")[-1] != module or name not in required:
            continue
        counts[name] += 1
        if any(child.tag in {"skipped", "error", "failure"} for child in case):
            invalid.append(name)
    missing = sorted(name for name in required if counts[name] != 1)
    if missing or invalid:
        raise ValueError(f"{suite}: missing/non-unique cases: {missing}; unsuccessful cases: {invalid}")
    print(f"{suite}: all {len(required)} required Time Ago cases passed exactly once.")


if __name__ == "__main__":
    try:
        verify(sys.argv[1], Path(sys.argv[2]))
    except (IndexError, KeyError, OSError, ValueError, ET.ParseError) as exc:
        sys.exit(f"Required case gate failed: {exc}")
