"""Check the queue or a private receipt against the checked-out packet and product."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

from .queue import load_json, strict_json, validate_receipt

ROOT = Path(__file__).resolve().parents[2]
PACKET = ROOT / "docs/qualification"
CANDIDATE = "27e251a1761b8e919d0adababf63ab2307ef21c7"
# The original 49 cases and edges are a minimum contract for this packet revision.
SIZES = (3, 4, 4, 4, 3, 3, 4, 3, 3, 3, 3, 3, 3, 3, 3)
EDGES = ((), (), (), (), (1,), (1, 3), (3, 4), (3, 6), (1, 6), (1, 5),
         (1,), (2,), (3, 4), (6, 8, 10), (1, 2, 9, 11, 12))


def check_plan(plan: dict, folder: Path = PACKET) -> dict:
    """Fail on scope drift, orphaned tasks or a plan inconsistent with its written briefs."""
    if (plan.get("format") != "nightscout-qualification/1"
            or plan.get("repository") != "Jackson-Devices/ha-nightscout-extended"
            or plan.get("candidate") != CANDIDATE or plan.get("write_scope") != []):
        raise ValueError("wrong packet identity or write scope")
    if plan.get("initial_ready") != ["Q01", "Q02", "Q03", "Q04"]:
        raise ValueError("unexpected initial assignments")
    rows = plan.get("jobs")
    if not isinstance(rows, list) or len(rows) != len(SIZES):
        raise ValueError("incomplete assignment manifest")
    jobs = {}
    for i, row in enumerate(rows, start=1):
        task = f"Q{i:02d}"
        if not isinstance(row, dict) or row.get("id") != task or row.get("brief") != task + ".md":
            raise ValueError(f"invalid task or brief at {task}")
        after = [f"Q{n:02d}" for n in EDGES[i - 1]]
        if row.get("after") != after or not all(name in jobs for name in after):
            raise ValueError(f"{task}: missing, extra or cyclic prerequisites")
        cases = [f"{task}-{n}" for n in range(1, SIZES[i - 1] + 1)]
        brief = (folder / (task + ".md")).read_text(encoding="utf-8")
        headings = re.findall(r"^### (Q\d+-\d+)\s*$", brief, flags=re.MULTILINE)
        if row.get("cases") != cases or headings != cases or brief.count("## Negative control\n") != 1:
            raise ValueError(f"{task}: cases or control do not match")
        if CANDIDATE not in brief or not row.get("deliver") or row["deliver"] not in brief:
            raise ValueError(f"{task}: candidate or deliverable mismatch")
        jobs[task] = row
    return jobs


def checkout(path: Path) -> tuple[str, str]:
    def git(*args):
        done = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, timeout=15)
        if done.returncode:
            raise ValueError("cannot resolve checkout")
        return done.stdout.strip()

    if Path(git("rev-parse", "--show-toplevel")).resolve() != path.resolve() or git("status", "--porcelain"):
        raise ValueError("supply a clean checkout root")
    return git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")


def verify_chain(plan: dict, task: str, directory: Path, reviews: dict, packet: str, tree: str) -> dict:
    """Recompute every prerequisite digest from bytes, including transitive inputs.

    The coordinator supplies the trusted review index separately. An author cannot
    supply approval inside a handback. No command or link in a receipt is executed.
    """
    jobs = check_plan(plan)
    if task not in jobs:
        raise ValueError("unknown assignment")
    checked = {}

    def visit(key):
        if key in checked:
            return checked[key]
        digests = {name: visit(name) for name in jobs[key]["after"]}
        path = directory / (key + ".json")
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"{key}: receipt must be a regular file")
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        receipt = strict_json(data)
        if receipt.get("task") != key:
            raise ValueError(f"{key}: wrong receipt")
        errors = validate_receipt(plan, receipt, expected_tree=tree, expected_packet=packet,
                                  dependency_digests=digests)
        if errors:
            raise ValueError(f"{key}: " + ", ".join(errors))
        for row in receipt["results"]:
            proof = row["evidence"].strip()
            if proof.startswith("sha256:"):
                expected = proof.removeprefix("sha256:")
                blob = directory / "evidence" / expected
                if (blob.parent.is_symlink() or blob.is_symlink() or not blob.is_file()
                        or blob.stat().st_size == 0):
                    raise ValueError(f"{key}: missing evidence bytes")
                with blob.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                        raise ValueError(f"{key}: evidence digest mismatch")
        if key != task:
            review = reviews.get(key)
            if not isinstance(review, dict) or review.get("sha256") != digest:
                raise ValueError(f"{key}: prerequisite review missing or stale")
            reviewer = review.get("reviewer")
            if (not isinstance(reviewer, str) or not reviewer.strip()
                    or reviewer.strip().casefold() == receipt["worker"].strip().casefold()):
                raise ValueError(f"{key}: distinct reviewer required")
            if review.get("usable") is not True:
                raise ValueError(f"{key}: prerequisite inputs have not been accepted")
        else:
            summary["results"] = [r["status"] for r in receipt["results"]]
            summary["control"] = receipt["control"]["status"]
        checked[key] = digest
        return digest

    summary = {"task": task, "packet": packet, "product_tree": tree, "review": "pending"}
    summary["sha256"] = visit(task)
    summary["prerequisites"] = sorted(checked.keys() - {task})
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", help="Validate this receipt and all prerequisites")
    parser.add_argument("--product", type=Path, help="Clean checkout of the plan's candidate")
    parser.add_argument("--receipts", type=Path, help="Private directory with Qnn.json files")
    parser.add_argument("--reviews", type=Path, help="Separate coordinator-maintained review index")
    args = parser.parse_args(argv)
    try:
        plan = load_json(PACKET / "plan.json")
        if not args.task:
            if args.product or args.receipts or args.reviews:
                parser.error("--task is required when checking receipts")
            jobs = check_plan(plan)
            print(json.dumps({"tasks": len(jobs), "cases": sum(len(j["cases"]) for j in jobs.values())}))
            return 0
        if not args.product or not args.receipts:
            parser.error("--task requires --product and --receipts")
        packet, _ = checkout(ROOT)
        candidate, tree = checkout(args.product)
        if candidate != CANDIDATE:
            raise ValueError("wrong product checkout")
        reviews = load_json(args.reviews) if args.reviews else {}
        report = verify_chain(plan, args.task, args.receipts, reviews, packet, tree)
        print(json.dumps(report, sort_keys=True))
        return 0
    except (ValueError, OSError, subprocess.TimeoutExpired, RecursionError) as exc:
        # Do not write paths, input bytes or untrusted receipt fields to CI logs.
        message = str(exc) if type(exc) is ValueError else "invalid or unavailable input"
        print("Handback rejected: " + message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
