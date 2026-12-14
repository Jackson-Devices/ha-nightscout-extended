"""Validate qualification receipts and resume an interrupted queue without a second dispatch."""

from __future__ import annotations

import json
from pathlib import Path
import re

STATUSES = {"PASS", "FAIL", "GAP", "BLOCKED"}
CONTROL_PROOF = ("change", "baseline", "failure", "restored")
PROVEN = {"PASS", "FAIL", "GAP"}
_GITHUB = re.compile(r"^https://github\.com/Jackson-Devices/ha-nightscout-extended/\S+$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_SECRET = ("api-secret", "api_secret", "token=", "/home/", "/tmp/", "bearer ")


def _evidence_problem(evidence: str) -> str:
    lowered = evidence.lower()
    if any(token in lowered for token in _SECRET):
        return "evidence contains a local path or secret"
    if evidence and not (_GITHUB.match(evidence) or _DIGEST.match(evidence)):
        return "evidence must be a repository permalink or a sha256 digest"
    return ""


def load_json(path: Path) -> dict:
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    return data


def product_tree(receipt: dict) -> str:
    explicit = receipt.get("product_tree")
    if isinstance(explicit, str) and explicit:
        return explicit
    versions = receipt.get("environment", {}).get("versions", [])
    for item in versions:
        if isinstance(item, str) and item.startswith("product_tree "):
            return item.split(" ", 1)[1]
    return ""


def validate_receipt(
    plan: dict,
    receipt: dict,
    *,
    expected_tree: str,
    dependency_digests: dict[str, str],
) -> list[str]:
    """Return every acceptance failure. An empty list is a usable receipt, not a product pass."""
    errors: list[str] = []
    jobs = {job["id"]: job for job in plan["jobs"]}
    task = receipt.get("task")
    if task not in jobs:
        return [f"unknown task {task!r}"]
    job = jobs[task]
    if receipt.get("candidate") != plan["candidate"]:
        errors.append("candidate SHA does not match the plan")
    if product_tree(receipt) != expected_tree:
        errors.append("product tree does not match the pinned tree")
    seen: list[str] = []
    for result in receipt.get("results", []):
        case = result.get("case")
        if not isinstance(case, str):
            errors.append("result is missing a case id")
            continue
        if case in seen:
            errors.append(f"duplicate case {case}")
        seen.append(case)
        status = result.get("status")
        if status not in STATUSES:
            errors.append(f"{case} has invalid status {status!r}")
            continue
        command = str(result.get("command", "")).strip()
        evidence = str(result.get("evidence", "")).strip()
        observed = str(result.get("observed", "")).strip()
        gap = str(result.get("gap", "")).strip()
        if status in PROVEN and not (command and evidence and observed):
            errors.append(f"{case} claims {status} without command, evidence, and observation")
        if status == "PASS" and gap:
            errors.append(f"{case} claims PASS while recording a gap")
        if status == "BLOCKED" and not (observed or gap):
            errors.append(f"{case} is BLOCKED without a named blocker")
        if status in PROVEN:
            problem = _evidence_problem(evidence)
            if problem:
                errors.append(f"{case} {problem}")
        if status == "PASS" and any(case in str(item) for item in receipt.get("unexecuted", [])):
            errors.append(f"{case} claims PASS while listed as unexecuted")
    expected_cases = list(job["cases"])
    if seen != expected_cases and sorted(seen) != sorted(expected_cases):
        missing = [case for case in expected_cases if case not in seen]
        extra = [case for case in seen if case not in expected_cases]
        if missing:
            errors.append("missing cases: " + ", ".join(missing))
        if extra:
            errors.append("unknown cases: " + ", ".join(extra))
    elif seen != expected_cases:
        errors.append("cases are not in plan order")
    declared = receipt.get("dependencies", [])
    for prerequisite in job["after"]:
        current = dependency_digests.get(prerequisite)
        if not current or current not in declared:
            errors.append(f"stale dependency receipt for {prerequisite}")
    control = receipt.get("control")
    if not isinstance(control, dict):
        errors.append("control is missing")
    else:
        status = control.get("status")
        if status not in STATUSES:
            errors.append(f"invalid control status {status!r}")
        elif status in {"PASS", "FAIL"}:
            blank = [field for field in CONTROL_PROOF if not str(control.get(field, "")).strip()]
            if blank:
                errors.append("control is missing " + ", ".join(blank))
    return errors


def dispatch(ledger: dict, task: str) -> dict:
    """Resume an assigned attempt. Do not create a second attempt while one is assigned."""
    attempts = [item for item in ledger.get("attempts", []) if item.get("task") == task]
    assigned = [item for item in attempts if item.get("state") == "assigned"]
    if len(assigned) > 1:
        raise ValueError(f"duplicate active attempts for {task}")
    if assigned:
        return {"action": "resume", "task": task, "attempt": assigned[0]["attempt"]}
    nxt = 1 + max((int(item.get("attempt", 0)) for item in attempts), default=0)
    assigned_row = {
        "task": task,
        "attempt": nxt,
        "state": "assigned",
        "supersedes": None,
    }
    ledger.setdefault("attempts", []).append(assigned_row)
    return {"action": "assign", "task": task, "attempt": nxt}


def save_ledger(path: Path, ledger: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger, indent=2) + "\n")


def load_ledger(path: Path) -> dict:
    if not path.exists():
        return {"attempts": []}
    return load_json(path)
