"""Proposed contract-bound extension to the mandatory JUnit case gate.

This is an additional inventory, never a replacement for static required cases.
Call from the same trusted job that runs pytest, on its newly created report.
The independent review must freeze the contract before implementation.
"""
from collections import Counter
import json
import os
from pathlib import Path
import sys
import re
import xml.etree.ElementTree as ET

PROFILES = ("api", "ha", "mgdl-default", "mgdl-custom", "mmol-custom")


def inventory(register: dict) -> dict[str, frozenset[tuple[str, str]]]:
    """Read exact per-profile class/name identities, rejecting malformed entries."""
    if type(register) is not dict or set(register) != set(PROFILES):
        raise ValueError("Incomplete or unexpected JUnit profiles")
    result = {}
    for profile, rows in register.items():
        if type(rows) is not list:
            raise ValueError("Expected a list of JUnit identities")
        keys = set()
        for row in rows:
            if type(row) is not dict or set(row) != {"classname", "name"}:
                raise ValueError("Invalid JUnit identity fields")
            cls, name = row["classname"], row["name"]
            if (type(cls) is not str or not re.fullmatch(r"(?:[A-Za-z_][A-Za-z_0-9]*\.)*test_[A-Za-z_0-9]+", cls)
                    or type(name) is not str or not re.fullmatch(r"test_[A-Za-z_0-9]+(?:\[[^\r\n\x00]+\])?", name)):
                raise ValueError("Invalid exact JUnit identity")
            key = (cls, name)
            if key in keys:
                raise ValueError("Duplicate required JUnit identity")
            keys.add(key)
        result[profile] = frozenset(keys)
    if not any(result.values()):
        raise ValueError("Empty additional JUnit inventory")
    return result


def verify_report(data: bytes, required: frozenset[tuple[str, str]]) -> None:
    """Require each frozen identity exactly once and successfully executed."""
    if len(data) > 32_000_000 or b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("Unsafe JUnit XML")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError("Invalid JUnit XML") from exc
    if root.tag not in {"testsuite", "testsuites"}:
        raise ValueError("Expected JUnit suite")
    counts = Counter()
    failed = set()
    for case in root.iter("testcase"):
        key = (case.get("classname"), case.get("name"))
        if key in required:
            counts[key] += 1
            if any(child.tag in {"failure", "error", "skipped"} for child in case):
                failed.add(key)
    missing = {key for key in required if counts[key] != 1}
    if missing or failed:
        raise ValueError(f"Missing/non-unique: {sorted(missing)}; unsuccessful: {sorted(failed)}")


def check_current_report(profile: str, report: Path, root: Path) -> None:
    """Check the PR contract of the event whose fresh report is being checked."""
    if profile not in PROFILES:
        raise ValueError("Unknown JUnit profile")
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        return
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    pr = event["pull_request"]
    number = pr["number"]
    if type(number) is not int or number < 1:
        raise ValueError("Invalid event PR identity")
    path = root / f"acceptance/pr-{number}/contract.json"
    if not path.exists():
        # The independent pinned acceptance verifier rejects missing contracts
        # on covered PRs. Unprotected diagnostic PRs need not declare one.
        return
    if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Invalid contract file")
    doc = json.loads(path.read_bytes())
    if doc["pr"] != number or doc["base"] != pr["base"]["sha"]:
        raise ValueError("Stale or foreign JUnit contract")
    if "required_junit" not in doc:
        return
    required = inventory(doc["required_junit"])[profile]
    if not report.is_file() or report.is_symlink():
        raise ValueError("Missing fresh JUnit report")
    verify_report(report.read_bytes(), required)
    print(f"{profile}: {len(required)} frozen additional JUnit cases passed")


if __name__ == "__main__":
    try:
        check_current_report(sys.argv[1], Path(sys.argv[2]), Path.cwd())
    except (ValueError, OSError, KeyError, IndexError) as exc:
        sys.exit(f"Contract JUnit gate failed: {exc}")
