"""Measure runner capabilities and reproduce a qualification workload.

A missing tool stays missing. The report never substitutes another interpreter,
Node major, or a successful native result.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import tempfile
from pathlib import Path
import shutil
import subprocess

if __package__:
    from .cache import GROUPS, group_key
else:  # Direct execution used by the legacy shell entry points.
    from cache import GROUPS, group_key

ROOT = Path(__file__).resolve().parents[2]
ACTIONLINT_SHA256 = "8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8"
PINS = {
    "actionlint": ACTIONLINT_SHA256,
    "nightscout_image": "sha256:868f024f0aaf746aa9c6f639b4add7a78b07bcf4382f9955c5af61d413cad989",
    "mongo_image": "sha256:5e3e87afd24d75e722884d777c5713d254f7e88ba65381b5d6484f75a21b73e3",
    "homeassistant": "2026.10.4",
    "pytest_homeassistant_custom_component": "0.13.375",
}


def _run(command: list[str], cwd: Path | None = None, *, env: dict[str, str] | None = None) -> tuple[int, str]:
    try:
        done = subprocess.run(command, cwd=cwd, env=env, text=True, capture_output=True, check=False, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, type(exc).__name__
    text = (done.stdout or "") + (done.stderr or "")
    return done.returncode, text.strip()


def _version(command: list[str]) -> tuple[bool, str]:
    code, text = _run(command)
    first = text.splitlines()[0] if text else ""
    return code == 0 and bool(first), first


def capability(name: str, present: bool, detail: str) -> dict[str, str]:
    return {"name": name, "status": "present" if present else "missing", "detail": detail}


def probe_python(major_minor: str) -> dict[str, str]:
    override = os.environ.get(f"QUAL_PYTHON_{major_minor.replace('.', '')}")
    if override is not None and not Path(override).is_absolute():
        return capability(f"python{major_minor}", False, "explicit interpreter must be an absolute path")
    binary = override if override is not None else shutil.which(f"python{major_minor}")
    if binary is None:
        return capability(f"python{major_minor}", False, f"python{major_minor} is not on PATH")
    ok, detail = _version([binary, "-c", "import sys; print(sys.version.split()[0])"])
    if not ok or not re.fullmatch(re.escape(major_minor) + r"\.[0-9]+", detail):
        return capability(f"python{major_minor}", False, detail or f"{binary} is not {major_minor}")
    return capability(f"python{major_minor}", True, detail)


def probe_node() -> dict[str, str]:
    binary = shutil.which("node")
    if binary is None:
        return capability("node24", False, "node is not on PATH")
    ok, detail = _version([binary, "--version"])
    if not ok or not re.fullmatch(r"v24\.[0-9]+\.[0-9]+", detail):
        return capability("node24", False, f"reported {detail or 'no version'}")
    return capability("node24", True, detail)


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


def probe_bash() -> dict[str, str]:
    """Require an executing shell, not a WSL launcher or an inaccessible executable."""
    binary = shutil.which("bash")
    if binary is None:
        return capability("bash", False, "bash is not on PATH")
    marker = "qualification-bash-ok"
    code, output = _run([binary, "--noprofile", "--norc", "-c", f"printf %s {marker}"])
    if code or output != marker:
        return capability("bash", False, f"shell execution failed or returned unexpected output (exit {code})")
    return capability("bash", True, "shell execution succeeded")


def venv_python(path: Path, *, system: str | None = None) -> Path:
    """Virtual-environment executable layout is a host property, not a provider property."""
    return path / ("Scripts/python.exe" if (system or platform.system()) == "Windows" else "bin/python")


def private_uv_environment(cache: Path) -> dict[str, str]:
    """Keep uv package and interpreter state in the same task-owned cache."""
    return dict(os.environ, UV_CACHE_DIR=str(cache / "uv-cache"), UV_PYTHON_INSTALL_DIR=str(cache / "uv-python"))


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
    ids = [line.strip() for line in text.splitlines() if "::" in line and line.startswith("test")]
    if not ids or len(ids) != len(set(ids)):
        raise RuntimeError("empty or duplicate pytest collection")
    return sorted(ids), text.splitlines()[-1] if text else ""


def _node_tests(root: Path) -> list[str]:
    files = sorted(str(path.relative_to(root)) for path in (root / "tests_js").glob("*.test.mjs"))
    if not files:
        raise RuntimeError("no card test files")
    return files


def collect_card(node: str, root: Path) -> list[str]:
    code, text = _run([node, "--test", "--test-reporter=tap", *_node_tests(root)], cwd=root)
    if code != 0:
        raise RuntimeError(text.splitlines()[-1] if text else "card tests failed")
    ids = [line.split(" - ", 1)[1] for line in text.splitlines() if line.startswith("ok ") and " - " in line]
    if not ids or len(ids) != len(set(ids)):
        raise RuntimeError("empty or duplicate card collection")
    return sorted(ids)


def representative(root: Path, api_python: str, ha_python: str, node: str) -> dict[str, object]:
    """Run the three representative checks from the runbook. Native is not one of them."""
    api_code, api_text = _run([api_python, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"], cwd=root)
    card_code, card_text = _run([node, "--test", "--test-reporter=tap", *_node_tests(root)], cwd=root)
    ha_command = [
        ha_python, "-m", "pytest", "-c", "tests_ha/pytest.ini",
        "tests_ha/test_glucose_alarm.py", "-q", "-p", "no:cacheprovider",
    ]
    ha_code, ha_text = _run(ha_command, cwd=root)
    def pytest_result(code: int, output: str) -> dict:
        tail = output.splitlines()[-1] if output else ""
        count = re.search(r"\b(\d+) passed\b", tail)
        return {"exit": code, "passed": int(count[1]) if count else 0, "tail": tail}

    count = re.search(r"^# pass (\d+)$", card_text, flags=re.MULTILINE)
    return {
        "api": pytest_result(api_code, api_text),
        "card": {"exit": card_code, "passed": int(count[1]) if count else 0},
        "ha": pytest_result(ha_code, ha_text),
    }


def _installed(python: Path, name: str, version: str) -> str:
    """Measure the actual interpreter and package set, including transitive versions."""
    script = (
        "import importlib.metadata as m,json,platform;"
        "print(json.dumps([platform.python_version(),"
        "sorted((d.name.lower().replace('_', '-'), d.version) for d in m.distributions())]))"
    )
    code, output = _run([str(python), "-c", script])
    if code:
        raise RuntimeError(f"{name}: cannot inspect interpreter")
    actual, packages = json.loads(output)
    if actual != version:
        raise RuntimeError(f"{name}: wrong Python version")
    if name == "ha":
        for package in ("homeassistant", "pytest_homeassistant_custom_component"):
            if dict(packages).get(package.replace("_", "-")) != PINS[package]:
                raise RuntimeError(f"{name}: incorrect installed {package} version")
    return hashlib.sha256(json.dumps(packages).encode()).hexdigest()


def provision(root: Path, cache: Path, versions: dict[str, str]) -> tuple[dict, dict]:
    """Reuse only complete, verified installations. Publish a pointer after success."""
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("uv is not on PATH")
    pythons, groups = {}, {}
    env = private_uv_environment(cache)
    for name in ("api", "ha"):
        spec = GROUPS[name]
        version = versions[spec["python"]]
        key = group_key(root, name, python=version, system=platform.system(), machine=platform.machine())
        parent = cache / name / key
        parent.mkdir(parents=True, exist_ok=True)
        manifest = parent / "ready.json"
        hit = manifest.is_file()
        if hit:
            saved = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(saved, dict) or not re.fullmatch(r"env-[a-z0-9_]+", str(saved.get("env", ""))):
                raise RuntimeError(f"{name}: invalid cache manifest")
            path = parent / saved["env"]
            if path.is_symlink() or not path.is_dir():
                raise RuntimeError(f"{name}: incomplete cached environment")
        else:
            path = Path(tempfile.mkdtemp(prefix="env-", dir=parent))
            args = [arg for rel in spec["requirements"] for arg in ("-r", str(root / rel))]
            interpreter = os.environ.get(f"QUAL_PYTHON_{spec['python'].replace('.', '')}", version)
            for command in (
                [uv, "venv", "--python", interpreter, str(path)],
                [uv, "pip", "install", "--python", str(venv_python(path)), *args],
            ):
                if _run(command, env=env)[0]:
                    raise RuntimeError(f"{name}: provisioning failed at uv {command[1]}")
        binary = venv_python(path)
        digest = _installed(binary, name, version)
        if hit:
            if saved.get("packages") != digest:
                raise RuntimeError(f"{name}: installed packages changed, use a fresh cache")
        else:
            temp = parent / (path.name + ".json")
            temp.write_text(json.dumps({"env": path.name, "packages": digest}), encoding="utf-8")
            temp.replace(manifest)
        pythons[name] = str(binary)
        groups[name] = {"key": key, "packages": digest, "reused": hit}
    return pythons, groups


def build_report(root: Path, provider: str, cache: Path, *, collect: bool) -> dict:
    capabilities = [
        probe_python("3.13"), probe_python("3.14"), probe_node(), probe_bash(),
        probe_command("uv", ["uv", "--version"]),
        probe_command("shellcheck", ["shellcheck", "--version"]),
        probe_command("git", ["git", "--version"]), probe_docker(),
        probe_command("browser", ["google-chrome", "--version"]),
    ]
    by_name = {item["name"]: item for item in capabilities}
    test_ids, pythons, groups = {}, {}, {}
    if collect:
        missing = [key for key in REQUIRED if by_name[key]["status"] != "present"]
        if missing:
            test_ids = {"status": "missing", "detail": missing}
        else:
            versions = {v: by_name["python" + v]["detail"] for v in ("3.13", "3.14")}
            pythons, groups = provision(root, cache, versions)
            node = shutil.which("node")
            assert node
            test_ids["api"], _ = collect_pytest(pythons["api"], ["tests"], root)
            test_ids["ha"], _ = collect_pytest(
                pythons["ha"], ["-c", "tests_ha/pytest.ini", "tests_ha/test_glucose_alarm.py"], root
            )
            test_ids["card"] = collect_card(node, root)
    hits = sum(group["reused"] for group in groups.values())
    git_code, head = _run(["git", "rev-parse", "HEAD"], cwd=root)
    status_code, status = _run(["git", "status", "--porcelain"], cwd=root)
    missing_native = [name for name in ("docker", "bash") if by_name[name]["status"] != "present"]
    return {
        "format": "qualification-runner/2",
        "provider": provider,
        "checkout": {"commit": head if not git_code else None, "clean": status_code == 0 and not status},
        "cache": ("cached" if hits == 2 else "mixed" if hits else "cold") if groups else "unused",
        "groups": groups,
        "capabilities": capabilities,
        "pins": {"requirements": requirement_pins(root), **PINS},
        "test_ids": test_ids,
        "native": {"status": "missing" if missing_native else "unverified", "missing": missing_native},
        "pythons": pythons,
    }


REQUIRED = ("python3.13", "python3.14", "node24", "uv")
SUITES = ("api", "ha", "card")


def check_fixture(path: Path) -> int:
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        return 1
    if data.get("kind") != "qualification-fixture" or not isinstance(data.get("value"), str) or not data["value"]:
        return 1
    return 0


def comparable(report: dict) -> dict:
    """The workload fingerprint excludes runner labels, paths, timings and optional tools."""
    return {
        "format": report["format"],
        "checkout": report["checkout"],
        "pins": report["pins"],
        "runtime": {item["name"]: item["detail"] for item in report["capabilities"]
                    if item["name"] in REQUIRED},
        "groups": {name: {k: v for k, v in group.items() if k != "reused"}
                   for name, group in report["groups"].items()},
        "test_ids": report["test_ids"],
        "representative": {
            name: {key: check[key] for key in ("exit", "passed")}
            for name, check in report.get("representative", {}).items()
            if name in SUITES
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Qualification bootstrap")
    parser.add_argument("--provider", default="unspecified", help="Optional provenance label only")
    parser.add_argument("--require", action="append", default=[], metavar="CAPABILITY",
                        help="Require a named tool probe. Repeat to request several.")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--collect", action="store_true")
    parser.add_argument("--representative", action="store_true")
    parser.add_argument("--check-fixture", type=Path)
    args = parser.parse_args(argv)
    if args.check_fixture:
        return check_fixture(args.check_fixture)
    collect = args.collect or args.representative or os.environ.get("QUAL_PROVISION") == "1"
    try:
        root, cache = args.root.resolve(), args.cache.resolve()
        if cache.is_relative_to(root):
            raise ValueError("qualification cache must be outside the product checkout")
        report = build_report(root, args.provider, cache, collect=collect)
        pythons = report.pop("pythons")
        if args.representative and pythons and node_is_24():
            report["representative"] = representative(args.root, pythons["api"], pythons["ha"], "node")
    except (OSError, RuntimeError, ValueError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}))
        return 1
    present = {item["name"] for item in report["capabilities"] if item["status"] == "present"}
    report["missing_required"] = sorted(set(args.require).difference(present))
    failed = bool(report["missing_required"] or (collect and not pythons))
    if args.representative:
        failed |= bool(representative_status(report))
    report["scope"] = "representative" if args.representative else "collection" if collect else "inventory"
    report["status"] = "failed" if failed else "ok"
    report["agreement"] = None
    if args.representative and not failed:
        report["agreement"] = hashlib.sha256(json.dumps(comparable(report), sort_keys=True).encode()).hexdigest()
    print(json.dumps(report, indent=2))
    return int(failed)


def representative_status(report: dict) -> int:
    """A missing required tool or a failed representative check is not a successful run."""
    checks = report.get("representative")
    if not isinstance(checks, dict) or checks.get("status") == "missing":
        return 1
    for name in SUITES:
        check = checks.get(name, {})
        ids = report.get("test_ids", {}).get(name)
        if check.get("exit") != 0 or not ids or check.get("passed") != len(ids):
            return 1
    return 0


def node_is_24() -> bool:
    return probe_node()["status"] == "present"


if __name__ == "__main__":
    raise SystemExit(main())
