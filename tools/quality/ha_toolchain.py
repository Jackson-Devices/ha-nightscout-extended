"""Measure Home Assistant integration coverage and run strict mypy."""

from __future__ import annotations

import argparse
import json
import os
from importlib import metadata, util
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


TOOL_DIR = Path(__file__).resolve().parent
ROOT = TOOL_DIR.parents[1]
INTEGRATION = Path("custom_components/nightscout_extended")
CONFIG_FLOW = (INTEGRATION / "config_flow.py").as_posix()
COVERAGE_CONFIG = TOOL_DIR / "coverage.ini"


def source_files() -> list[str]:
    """List all Python files shipped in the integration, even if unimported."""
    sources = sorted(path.as_posix() for path in INTEGRATION.rglob("*.py"))
    if CONFIG_FLOW not in sources or (INTEGRATION / "__init__.py").as_posix() not in sources:
        raise SystemExit(f"Incomplete integration source at {INTEGRATION}.")
    return sources


def run_module(module: str, *arguments: str) -> int:
    """Run a tool using the Python environment that installed Home Assistant."""
    return subprocess.run([sys.executable, "-m", module, *arguments], check=False).returncode


def print_environment(*packages: str) -> None:
    """Identify the installed toolchain without importing integration code."""
    versions = []
    for package in packages:
        try:
            versions.append(f"{package}=={metadata.version(package)}")
        except metadata.PackageNotFoundError:
            raise SystemExit(f"Required package is missing: {package}. Install the HA toolchain.") from None
    print(f"Python {sys.version.split()[0]} | {' | '.join(versions)}", flush=True)


def above_95(covered: int, total: int) -> bool:
    """Compare raw counts to a strict threshold without rounding."""
    return total > 0 and covered * 100 > total * 95


def print_coverage_results(report: dict, sources: list[str]) -> bool:
    """Report unmet criteria and indicate whether all targets were met."""
    files = {Path(name).resolve().relative_to(ROOT).as_posix(): info for name, info in report["files"].items()}
    if set(files) != set(sources) or not report["meta"]["branch_coverage"]:
        missing = sorted(set(sources) - files.keys())
        extras = sorted(files.keys() - set(sources))
        raise SystemExit(f"Coverage scope or branch data mismatch. Missing files: {missing}; extra files: {extras}.")

    totals = report["totals"]
    opportunities = totals["num_statements"] + totals["num_branches"]
    covered = totals["covered_lines"] + totals["covered_branches"]
    total_met = above_95(covered, opportunities)
    print(f"Integration statement and branch coverage: {covered}/{opportunities} (required: >95%).")

    module_failures = []
    for name, entry in sorted(files.items()):
        summary = entry["summary"]
        statements = summary["num_statements"]
        covered_statements = summary["covered_lines"]
        branches = summary["num_branches"]
        covered_branches = summary["covered_branches"]
        mod_opportunities = statements + branches
        mod_covered = covered_statements + covered_branches
        # Modules with no executable statements cannot have missing statements.
        stmt_ok = not statements or above_95(covered_statements, statements)
        combined_ok = not mod_opportunities or above_95(mod_covered, mod_opportunities)
        if not stmt_ok:
            module_failures.append(name)
            print(f"{name}: {covered_statements}/{statements} statements (required per module: >95%).")
        if not combined_ok:
            if name not in module_failures:
                module_failures.append(name)
            print(
                f"{name}: {mod_covered}/{mod_opportunities} statements+branches "
                "(required per module: >95%)."
            )

    flow = files[CONFIG_FLOW]
    missing_branches = ", ".join(f"{start} -> {end}" for start, end in flow["missing_branches"])
    print(f"Config flow missing statement lines: {flow['missing_lines'] or 'none'}.")
    print(f"Config flow missing branches: {missing_branches or 'none'} (negative destination denotes an exit).")
    flow_met = bool(flow["summary"]["num_statements"]) and not (flow["missing_lines"] or flow["missing_branches"])
    return total_met and not module_failures and flow_met


def check_coverage(sources: list[str], enforce: bool) -> int:
    """Combine two fresh branch-coverage runs from the same package checkout."""
    print_environment("homeassistant", "pytest", "coverage")
    from coverage import Coverage, CoverageData
    from required_cases import verify as verify_required_cases

    suites = {
        # The standalone package aliases these same production files by path.
        # Disable HA's installed pytest plugins when running standalone tests.
        "tests": ("--disable-plugin-autoload",),
        "tests_ha": ("-c", "tests_ha/pytest.ini"),
    }
    with TemporaryDirectory(prefix="nightscout-coverage-") as scratch:
        data_files = []
        for suite, flags in suites.items():
            print(f"Collecting branch coverage from {suite}.", flush=True)
            data_file = str(Path(scratch) / f".coverage.{suite}")
            junit = Path(scratch) / f"{suite}.xml"
            status = run_module(
                "coverage", "run", f"--rcfile={COVERAGE_CONFIG}", f"--data-file={data_file}",
                "-m", "pytest", suite, "-q", "-p", "no:cacheprovider", *flags, f"--junitxml={junit}",
            )
            if status:
                return status
            verify_required_cases("ha" if suite == "tests_ha" else "api", junit)
            data = CoverageData(basename=data_file)
            data.read()
            if not data.has_arcs() or not any(data.arcs(path) for path in data.measured_files()):
                raise SystemExit(f"{suite} produced no executed integration branch data.")
            data_files.append(data_file)

        combined = Coverage(data_file=str(Path(scratch) / ".coverage"), config_file=str(COVERAGE_CONFIG))
        combined.combine(data_paths=data_files, strict=True)
        combined.report(morfs=sources, show_missing=True)
        report_file = Path(scratch) / "coverage.json"
        combined.json_report(morfs=sources, outfile=str(report_file))
        met = print_coverage_results(json.loads(report_file.read_text(encoding="utf-8")), sources)

    print(f"Coverage targets: {'met' if met else 'unmet'}.")
    return int(enforce and not met)


def check_typing(sources: list[str], enforce: bool) -> int:
    """Check the entire integration with mypy and the installed HA types."""
    print_environment("homeassistant", "mypy")
    ha_distribution = metadata.distribution("homeassistant")
    marker = Path(ha_distribution.locate_file("homeassistant/py.typed")).resolve()
    spec = util.find_spec("homeassistant")
    if (
        not marker.is_file()
        or spec is None
        or spec.origin is None
        or Path(spec.origin).resolve().parent != marker.parent
    ):
        raise SystemExit("Cannot resolve the installed Home Assistant package and its py.typed marker.")
    if util.find_spec("mypy") is None:
        raise SystemExit("Cannot resolve mypy in the Home Assistant environment.")
    # A source directory or local stub on MYPYPATH could shadow the installed API.
    os.environ.pop("MYPYPATH", None)
    status = run_module(
        "mypy", "--config-file", str(TOOL_DIR / "mypy.ini"), "--strict",
        "--no-incremental", "--cache-dir", os.devnull, *sources,
    )
    if status == 1 and not enforce:
        print("Strict typing target: unmet (diagnostic mode).")
        return 0
    return status


def main() -> int:
    """Run one measurement. Reject unmet targets in enforcement mode."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("check", choices=("coverage", "typing"))
    parser.add_argument("--enforce", action="store_true", help="fail if the selected target is unmet")
    arguments = parser.parse_args()
    os.chdir(ROOT)
    sources = source_files()
    if arguments.check == "typing":
        return check_typing(sources, arguments.enforce)
    # Ensure the two suite invocations use the flags above and their own pytest configs.
    for option in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD"):
        os.environ.pop(option, None)
    return check_coverage(sources, arguments.enforce)


if __name__ == "__main__":
    raise SystemExit(main())
