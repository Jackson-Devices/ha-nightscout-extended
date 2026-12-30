"""One-command local preflight runner mirroring CI gates before pushing.

Usage:
    python3 tools/quality/preflight_local.py [--pr-body FILE] [--base origin/main] [--draft] [--ha-python PATH]
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
TAP_COUNTER_RE = re.compile(r"^# (fail|skipped|todo|cancelled) (\d+)\s*$", re.M)


def _run(label: str, cmd: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
    print(f"==> {label}", flush=True)
    result = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=capture, check=False)
    if result.returncode != 0:
        if capture:
            if result.stdout:
                print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, end="", file=sys.stderr)
        raise SystemExit(f"Local preflight failed at: {label} (exit {result.returncode})")
    return result


def _check_js_card_tests() -> None:
    card_js = "custom_components/nightscout_extended/www/nightscout-glucose-card.js"
    _run("node --check card JS", ["node", "--check", card_js])
    js_tests = sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "tests_js").rglob("*.mjs"))
    for script in js_tests:
        _run(f"node --check {script}", ["node", "--check", script])
    res = _run(
        "node --test --test-reporter=tap tests_js/*.test.mjs",
        ["node", "--test", "--test-reporter=tap", *js_tests],
        capture=True,
    )
    counts = {name: int(val) for name, val in TAP_COUNTER_RE.findall(res.stdout)}
    for key in ("fail", "skipped", "todo", "cancelled"):
        if counts.get(key, -1) != 0:
            print(res.stdout, end="")
            raise SystemExit(f"JS test suite reported {key}={counts.get(key)} (expected 0).")
    print("JS card tests: 0 failed, 0 skipped, 0 todo, 0 cancelled.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr-body", type=Path, help="markdown file containing the PR description")
    parser.add_argument("--base", default="origin/main", help="base ref for PR policy check (default: origin/main)")
    parser.add_argument("--draft", action="store_true", help="evaluate --pr-body as a Draft PR")
    parser.add_argument("--verify-ci", action="store_true", help="verify cited Actions runs via gh api")
    parser.add_argument("--ha-python", type=Path, help="Python executable in the HA 3.14 toolchain venv")
    args = parser.parse_args(argv)

    py = sys.executable
    _run("check_workflow_gates.py", [py, ".github/scripts/check_workflow_gates.py"])
    _run("test_workflow_gates.py", [py, ".github/scripts/test_workflow_gates.py"])
    _run("check_exception_register.py", [py, ".github/scripts/check_exception_register.py"])
    _run("test_policy_checks.py", [py, ".github/scripts/test_policy_checks.py"])
    _run("merge_policy.py rulesets", [py, ".github/scripts/merge_policy.py", "rulesets"])
    _run("test_merge_policy.py", [py, ".github/scripts/test_merge_policy.py"])
    _run("check_repo_invariants.py", [py, ".github/scripts/check_repo_invariants.py"])
    _run("test_repo_invariants.py", [py, ".github/scripts/test_repo_invariants.py"])
    _run("check_ha_rules.py --mode inventory", [py, "-B", "tools/quality/check_ha_rules.py", "--mode", "inventory"])
    _run("test_ha_rules.py", [py, "-B", "-m", "unittest", "discover", "-s", "tools/quality", "-p", "test_ha_rules.py"])
    _run(
        "compileall",
        [
            py, "-m", "compileall", "-q",
            "custom_components/nightscout_extended", "tests", "tests_ha", "tools/quality", ".github/scripts",
        ],
    )
    _run(
        "ruff check .",
        ["uv", "run", "--no-project", "--with-requirements", ".github/scripts/requirements-lint.txt",
         "ruff", "check", "."],
    )
    _check_js_card_tests()

    if args.pr_body is not None:
        cmd = [py, ".github/scripts/check_pr_policy.py", "--local", "--base", args.base,
               "--pr-body", str(args.pr_body)]
        if args.draft:
            cmd.append("--draft")
        if args.verify_ci:
            cmd.append("--verify-ci")
        _run("check_pr_policy.py --local", cmd)

    if args.ha_python is not None:
        ha_py = str(args.ha_python)
        _run("ha_toolchain.py typing --enforce", [ha_py, "tools/quality/ha_toolchain.py", "typing", "--enforce"])
        _run("ha_toolchain.py coverage --enforce", [ha_py, "tools/quality/ha_toolchain.py", "coverage", "--enforce"])

    print("All requested local preflight checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
