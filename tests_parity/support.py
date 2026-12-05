"""Parity oracle utilities usable with and without pytest's live fixtures."""

import json
from pathlib import Path
import subprocess


HERE = Path(__file__).resolve().parent
_RESULTS: dict[str, dict] = {}
_ACTIVE: dict[str, str | None] = {"nodeid": None}


def _entry(nodeid: str | None) -> dict:
    return _RESULTS.setdefault(nodeid or "<session>", {
        "outcome": "passed", "message": "", "mismatches": [], "exceptions": [],
    })


def node(script: Path, payload) -> object:
    """Run a Node script with a JSON payload on stdin and return its JSON output."""
    result = subprocess.run(
        ["node", str(script)], input=json.dumps(payload), capture_output=True, text=True, timeout=120, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"{script.name} failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def report(mismatches: list, limit: int = 8) -> str:
    """Summarise mismatches by kind, with up to `limit` examples of each kind, and record them for the report."""
    _entry(_ACTIVE["nodeid"])["mismatches"].extend(mismatches)
    groups: dict[str, list] = {}
    for item in mismatches:
        groups.setdefault(str(item.get("what", item.get("field", "mismatch"))), []).append(item)
    lines = [f"{len(mismatches)} mismatch(es) with stock Nightscout, in {len(groups)} kind(s):"]
    for kind, items in groups.items():
        lines.append(f"- {kind}: {len(items)}")
        lines += [f"    {json.dumps(item, default=str, ensure_ascii=False)}" for item in items[:limit]]
    return "\n".join(lines)
