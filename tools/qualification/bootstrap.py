"""Shared qualification bootstrap for the Cursor and Codex adapters.

A missing tool stays missing. The report never substitutes another interpreter,
Node major, or a successful native result.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[2]
ACTIONLINT_SHA256 = "8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8"
PINS = {
    "actionlint": ACTIONLINT_SHA256,
    "nightscout_image": "sha256:868f024f0aaf746aa9c6f639b4add7a78b07bcf4382f9955c5af61d413cad989",
    "mongo_image": "sha256:5e3e87afd24d75e722884d777c5713d254f7e88ba65381b5d6484f75a21b73e3",
    "homeassistant": "2026.10.4",
    "pytest_homeassistant_custom_component": "0.13.375",
}


def _run(command: list[str], cwd: Path | None = None) -> tuple[int, str]:
    try:
        done = subprocess.run(command, cwd=cwd, text=True, capture_output=True, check=False)
    except OSError as exc:
        return 127, str(exc)
    text = (done.stdout or "") + (done.stderr or "")
    return done.returncode, text.strip()


def _version(command: list[str]) -> tuple[bool, str]:
    code, text = _run(command)
    first = text.splitlines()[0] if text else ""
    return code == 0 and bool(first), first


def capability(name: str, present: bool, detail: str) -> dict[str, str]:
    return {"name": name, "status": "present" if present else "missing", "detail": detail}


def probe_python(major_minor: str) -> dict[str, str]:
    binary = shutil.which(f"python{major_minor}")
    if binary is None:
        return capability(f"python{major_minor}", False, f"python{major_minor} is not on PATH")
    ok, detail = _version([binary, "-c", "import sys; print(sys.version.split()[0])"])
    if not ok or not detail.startswith(major_minor + "."):
        return capability(f"python{major_minor}", False, detail or f"{binary} is not {major_minor}")
    return capability(f"python{major_minor}", True, f"{binary} {detail}")


def probe_node() -> dict[str, str]:
    binary = shutil.which("node")
    if binary is None:
        return capability("node24", False, "node is not on PATH")
    ok, detail = _version([binary, "--version"])
    if not ok or not detail.startswith("v24."):
        return capability("node24", False, f"{binary} reported {detail or 'no version'}")
    return capability("node24", True, f"{binary} {detail}")


def probe_docker() -> dict[str, str]:
    binary = shutil.which("docker")
    if binary is None:
        return capability("docker", False, "docker: command not found")
    code, text = _run([binary, "info"])
    if code != 0:
        first = text.splitlines()[0] if text else f"docker info exited {code}"
        return capability("docker", False, first)
    return capability("docker", True, "docker info succeeded")


def probe_command(name: str, command: list[str]) -> dict[str, str]:
    binary = shutil.which(command[0])
    if binary is None:
        return capability(name, False, f"{command[0]}: command not found")
    ok, detail = _version(command)
    if not ok:
        return capability(name, False, detail or f"{command[0]} failed")
    return capability(name, True, detail)


def requirement_pins(root: Path) -> dict[str, str]:
    files = [
        "tests/requirements.txt",
        "tests_ha/requirements.txt",
        "tests_parity/requirements.txt",
        "tools/quality/requirements-ha-toolchain.txt",
        ".github/scripts/requirements-preflight.txt",
    ]
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in files}


def collect_pytest(python: str, args: list[str], root: Path) -> tuple[list[str], str]:
    code, text = _run([python, "-m", "pytest", *args, "--collect-only", "-q"], cwd=root)
    if code != 0:
        raise RuntimeError(text.splitlines()[-1] if text else f"pytest collect failed ({code})")
    ids = [line.strip() for line in text.splitlines() if "::" in line]
    return ids, text.splitlines()[-1] if text else ""


def _node_tests(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in (root / "tests_js").glob("*.test.mjs"))


def collect_card(node: str, root: Path) -> list[str]:
    code, text = _run([node, "--test", "--test-reporter=tap", *_node_tests(root)], cwd=root)
    if code != 0:
        raise RuntimeError(text.splitlines()[-1] if text else "card tests failed")
    return [line.split(" - ", 1)[1] for line in text.splitlines() if line.startswith("ok ") and " - " in line]


def representative(root: Path, api_python: str, ha_python: str, node: str) -> dict[str, object]:
    """Run the three representative checks from the runbook. Native is not one of them."""
    api_code, api_text = _run([api_python, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"], cwd=root)
    card_code, card_text = _run([node, "--test", *_node_tests(root)], cwd=root)
    ha_command = [
        ha_python, "-m", "pytest", "-c", "tests_ha/pytest.ini",
        "tests_ha/test_glucose_alarm.py", "-q", "-p", "no:cacheprovider",
    ]
    ha_code, ha_text = _run(ha_command, cwd=root)
    passed = 0
    for line in card_text.splitlines():
        if "pass " in line:
            number = line.rsplit(" ", 1)[-1]
            if number.isdigit():
                passed = int(number)
    return {
        "api": {"exit": api_code, "tail": api_text.splitlines()[-1] if api_text else ""},
        "card": {"exit": card_code, "passed": passed},
        "ha": {"exit": ha_code, "tail": ha_text.splitlines()[-1] if ha_text else ""},
    }


def provision(root: Path, cache: Path) -> dict[str, str]:
    """Create the api and HA virtualenvs once per cache. A later run reuses them."""
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("uv is not on PATH")
    locations = {"api": cache / "api", "ha": cache / "ha"}
    specs = {
        "api": (["--python", "3.13"], ["-r", str(root / "tests/requirements.txt")]),
        "ha": (
            ["--python", "3.14"],
            [
                "-r", str(root / "tests_ha/requirements.txt"),
                "-r", str(root / "tools/quality/requirements-ha-toolchain.txt"),
            ],
        ),
    }
    pythons: dict[str, str] = {}
    for name, (python_args, requirements) in specs.items():
        path = locations[name]
        binary = path / "bin" / "python"
        if not binary.exists():
            code, text = _run([uv, "venv", *python_args, str(path)])
            if code != 0:
                raise RuntimeError(text)
            code, text = _run([uv, "pip", "install", "--python", str(binary), *requirements])
            if code != 0:
                raise RuntimeError(text)
        pythons[name] = str(binary)
    return pythons


def build_report(root: Path, provider: str, cache: Path, *, collect: bool) -> dict:
    cache.mkdir(parents=True, exist_ok=True)
    marker = cache / "provisioned"
    cold = not marker.exists()
    capabilities = [
        probe_python("3.13"),
        probe_python("3.14"),
        probe_node(),
        probe_command("shellcheck", ["shellcheck", "--version"]),
        probe_command("git", ["git", "--version"]),
        probe_docker(),
        probe_command("browser", ["google-chrome", "--version"]),
    ]
    by_name = {item["name"]: item for item in capabilities}
    test_ids: dict[str, object] = {}
    pythons: dict[str, str] = {}
    if collect or os.environ.get("QUAL_PROVISION") == "1":
        python_ready = by_name["python3.13"]["status"] == "present" and by_name["python3.14"]["status"] == "present"
        if not python_ready or by_name["node24"]["status"] != "present":
            test_ids = {
                "status": "missing",
                "detail": "collected ids require Python 3.13, Python 3.14 and Node 24",
            }
        else:
            pythons = provision(root, cache)
            node = shutil.which("node")
            assert node
            api_ids, _summary = collect_pytest(pythons["api"], ["tests"], root)
            ha_ids, _ha_summary = collect_pytest(
                pythons["ha"], ["-c", "tests_ha/pytest.ini", "tests_ha/test_glucose_alarm.py"], root
            )
            test_ids = {"api": api_ids, "card": collect_card(node, root), "ha": ha_ids}
    report = {
        "provider": provider,
        "cache": "cold" if cold else "cached",
        "capabilities": capabilities,
        "pins": {"requirements": requirement_pins(root), **PINS},
        "test_ids": test_ids,
        "native": {"status": by_name["docker"]["status"], "detail": by_name["docker"]["detail"]},
        "pythons": pythons,
    }
    marker.write_text(provider + "\n")
    comparable_report = dict(report)
    comparable_report.pop("cache")
    comparable_report.pop("pythons")
    report["agreement"] = hashlib.sha256(json.dumps(comparable_report, sort_keys=True).encode()).hexdigest()
    return report


def check_fixture(path: Path) -> int:
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        return 1
    if data.get("kind") != "qualification-fixture" or not isinstance(data.get("value"), str) or not data["value"]:
        return 1
    return 0


def comparable(report: dict) -> dict:
    copy = json.loads(json.dumps(report))
    copy.pop("cache", None)
    copy.pop("agreement", None)
    copy.pop("pythons", None)
    return copy


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Qualification bootstrap")
    parser.add_argument("--provider", required=True, choices=("cursor", "codex"))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--collect", action="store_true")
    parser.add_argument("--representative", action="store_true")
    parser.add_argument("--check-fixture", type=Path)
    args = parser.parse_args(argv)
    if args.check_fixture:
        return check_fixture(args.check_fixture)
    report = build_report(args.root, args.provider, args.cache, collect=args.collect or args.representative)
    if args.representative:
        node = shutil.which("node")
        pythons = report.get("pythons") or {}
        if not pythons or not node or not node_is_24():
            report["representative"] = {
                "status": "missing",
                "detail": "representative checks require the provisioned Python 3.13 and 3.14 environments and Node 24",
            }
        else:
            report["representative"] = representative(args.root, pythons["api"], pythons["ha"], node)
    print(json.dumps(report, indent=2))
    if args.representative:
        return representative_status(report)
    return 0


def representative_status(report: dict) -> int:
    """A missing required tool or a failed representative check is not a successful run."""
    checks = report.get("representative")
    if not isinstance(checks, dict) or checks.get("status") == "missing":
        return 1
    for name in ("api", "card", "ha"):
        if checks.get(name, {}).get("exit") != 0:
            return 1
    return 0


def node_is_24() -> bool:
    return probe_node()["status"] == "present"


if __name__ == "__main__":
    raise SystemExit(main())
