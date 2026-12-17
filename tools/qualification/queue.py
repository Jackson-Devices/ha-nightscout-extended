"""Validate qualification receipts and resume an interrupted queue without a second dispatch."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
import re

STATUSES = {"PASS", "FAIL", "GAP", "BLOCKED"}
CONTROL_PROOF = ("change", "baseline", "failure", "restored")
PROVEN = {"PASS", "FAIL", "GAP"}
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_GITHUB = re.compile(
    r"https://github\.com/Jackson-Devices/ha-nightscout-extended/"
    r"(?:commit/[0-9a-f]{40}|blob/[0-9a-f]{40}/[A-Za-z0-9_./-]+(?:#L\d+(?:-L?\d+)?)?"
    r"|actions/runs/[1-9]\d*/(?:attempts|job)/[1-9]\d*)"
)
_SECRET = ("api-secret", "api_secret", "token=", "/home/", "/tmp/", "bearer ")


def _text(obj: dict, key: str) -> str:
    value = obj.get(key)
    return value.strip() if isinstance(value, str) else ""


def _evidence_problem(evidence: str) -> str:
    if any(token in evidence.lower() for token in _SECRET):
        return "evidence contains a local path or secret"
    if _DIGEST.fullmatch(evidence):
        return ""
    if not _GITHUB.fullmatch(evidence) or re.search(r"/\.{1,2}(?:/|$)", evidence):
        return "evidence must be a repository permalink or a sha256 digest"
    return ""


def strict_json(raw: bytes) -> dict:
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate JSON key")
            obj[key] = value
        return obj

    def invalid(_):
        raise ValueError("non-finite JSON value")

    data = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


def load_json(path: Path) -> dict:
    return strict_json(path.read_bytes())


def validate_receipt(
    plan: dict,
    receipt: dict,
    *,
    expected_packet: str,
    expected_tree: str,
    dependency_digests: dict[str, str],
) -> list[str]:
    """Check a handback against independent inputs. Review and product verdicts are separate."""
    errors: list[str] = []
    jobs = {job["id"]: job for job in plan["jobs"]}
    task = _text(receipt, "task")
    if task not in jobs or task != receipt.get("task"):
        return ["unknown task"]
    job = jobs[task]
    if receipt.get("candidate") != plan["candidate"]:
        errors.append("candidate SHA does not match the plan")
    if not _SHA.fullmatch(expected_packet) or receipt.get("packet_commit") != expected_packet:
        errors.append("packet commit does not match the checked-out brief")
    if not _SHA.fullmatch(expected_tree) or receipt.get("product_tree") != expected_tree:
        errors.append("product tree does not match the pinned tree")
    if not _text(receipt, "worker"):
        errors.append("worker identity is missing")
    environment = receipt.get("environment")
    if not isinstance(environment, dict):
        errors.append("missing environment")
    else:
        versions = environment.get("versions")
        if not isinstance(versions, list) or not versions or not all(
            isinstance(v, str) and v.strip() for v in versions
        ) or not all(_text(environment, key) for key in ("profile", "clock", "seed")):
            errors.append("incomplete environment")
    if receipt.get("independent_review") != "pending":
        errors.append("author cannot grant review")
    results = receipt.get("results")
    skipped = receipt.get("unexecuted")
    if not isinstance(results, list) or not isinstance(skipped, list):
        return errors + ["results and unexecuted must be arrays"]
    cases = job["cases"]
    if not all(isinstance(c, str) and c in cases for c in skipped) or len(set(skipped)) != len(skipped):
        return errors + ["unexecuted must contain unique planned case IDs"]
    seen: list[str] = []
    for result in results:
        if not isinstance(result, dict):
            errors.append("result must be an object")
            continue
        case = result.get("case")
        if not isinstance(case, str) or case not in cases:
            errors.append("unknown case")
            continue
        if case in seen:
            errors.append(f"duplicate case {case}")
        seen.append(case)
        status = result.get("status")
        if not isinstance(status, str) or status not in STATUSES:
            errors.append(f"{case} has invalid status")
            continue
        if not all(isinstance(result.get(k), str) for k in (
            "command", "expected", "authority", "observed", "evidence", "gap"
        )):
            errors.append(f"{case} needs string fields")
        if status in PROVEN:
            if not all(_text(result, k) for k in ("command", "evidence", "observed")):
                errors.append(f"{case} claims {status} without command, evidence, and observation")
            if not _text(result, "expected") or not _text(result, "authority"):
                errors.append(f"{case} missing expectation or authority")
        evidence = _text(result, "evidence")
        if evidence:
            problem = _evidence_problem(evidence)
            if problem:
                errors.append(f"{case} {problem}")
        if status == "PASS" and _text(result, "gap"):
            errors.append(f"{case} claims PASS while recording a gap")
        if status in {"BLOCKED", "GAP"} and not _text(result, "gap"):
            errors.append(f"{case} missing blocker or gap")
        if (case in skipped) != (status == "BLOCKED"):
            errors.append(f"{case} status conflicts with unexecuted")
    missing = [case for case in cases if case not in seen]
    if missing:
        errors.append("missing cases: " + ", ".join(missing))
    elif seen != cases:
        errors.append("cases are not in plan order")
    required = [dependency_digests.get(key) for key in job["after"]]
    if receipt.get("dependencies") != required or not all(
        isinstance(d, str) and re.fullmatch(r"[0-9a-f]{64}", d) for d in required
    ):
        errors.append("stale dependency receipt or unexpected dependency")
    control = receipt.get("control")
    if not isinstance(control, dict):
        errors.append("control is missing")
    else:
        status = control.get("status")
        if not isinstance(status, str) or status not in STATUSES:
            errors.append("invalid control status")
        elif status in {"PASS", "FAIL"}:
            if status == "PASS" and control.get("gap", "") != "":
                errors.append("control PASS cannot have a gap")
            blank = [field for field in CONTROL_PROOF if not _text(control, field)]
            if blank:
                errors.append("control is missing " + ", ".join(blank))
        elif not _text(control, "gap"):
            errors.append("unexecuted control needs a reason")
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
    # Single coordinator only. A partial write must not replace the last usable ledger.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        pending = Path(handle.name)
        try:
            handle.write((json.dumps(ledger, indent=2, allow_nan=False) + "\n").encode())
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            pending.unlink(missing_ok=True)
            raise
    try:
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def load_ledger(path: Path) -> dict:
    if not path.exists():
        return {"attempts": []}
    return load_json(path)
