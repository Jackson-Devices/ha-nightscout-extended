"""Build the Nightscout compatibility table from parity-suite reports, one per release and site profile.

    python3 tests_parity/compatibility.py markers --out DIR/markers.json   # needs docker and the pinned images
    python3 tests_parity/compatibility.py table --reports DIR --out docs/parity/compatibility.md

Each report is the JSON the suite writes when PARITY_REPORT is set (tests_parity/conftest.py), for one release
(tests_parity/versions.py) and one profile (tests_parity/stock.sh). The suite holds every release to what 15.0.9,
the gate, serves; a failure on another release is a behaviour difference from 15.0.9.

A failure counts as explained only when both hold:
  1. the test is mapped below to a documented difference (docs/parity/nightscout-versions.md, D-n), and
  2. that release's own code lacks the 15.0.9 change behind D-n (MARKERS, read from the pinned image).
Every other failure is reported as UNEXPLAINED. 15.0.9 must have every marker, or the table is refused.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from versions import GATE, RELEASES  # noqa: E402

APP = "/opt/app"  # every official image from 14.1.0 to 15.0.9 (checked when the digests were pinned)


@dataclass(frozen=True)
class Marker:
    """A file in the image and, optionally, a pattern it must contain, present exactly when 15.0.9's change is."""

    path: str
    pattern: str | None
    change: str
    # For a change that depends on more than one file: given a reader (path -> bytes or None), True when the
    # release behaves as 15.0.9. Overrides path and pattern.
    check: Callable[[Callable[[str], bytes | None]], bool] | None = None


def _v1_id_queries_work(read: Callable[[str], bytes | None]) -> bool:
    """D-26: lib/server/query.js updateIdQuery calls ObjectID(...) without `new`; from MongoDB driver 4 ObjectId is a
    class, so that call throws and every v1 query naming an _id answers HTTP 500."""
    query = read("lib/server/query.js")
    package = read("node_modules/mongodb/package.json")
    if query is None or package is None:
        return False
    major = int(json.loads(package)["version"].split(".")[0])
    calls_without_new = re.search(r"(?<!new )\bObjectI[Dd]\(query\._id\)", query.decode()) is not None
    return not (calls_without_new and major >= 4)


# docs/parity/nightscout-versions.md; each pattern is quoted from 15.0.9 at the cited lines.
MARKERS = {
    "D-1": Marker("lib/constants.json", r"18\.01559", "mg/dL per mmol/L is 18.01559 (constants.json:10)"),
    "D-3": Marker("lib/sandbox.js", r"Math\.floor\(insulin \* 100 \+ 1e-9\)",
                  "insulin display floors with a 1e-9 allowance (sandbox.js roundInsulinForDisplayFormat)"),
    "D-4": Marker("lib/direction-normalizer.js", None, "trend direction text is normalised (direction-normalizer.js)"),
    "D-12": Marker("lib/api3/swagger.json", r'"spaceDelimited"',
                   "v3 filter_parameters is a spaceDelimited array (api3/swagger.json)"),
    "D-14": Marker("lib/server/soft-deleted.js", None, "deleted records are left out of v1 reads and the loader"),
    "D-17": Marker("lib/api3/generic/search/input.js", r"sort\._id = sortDirection",
                   "v3 search sorts by _id last (search/input.js:191)"),
    "D-18": Marker("lib/client-core/devicestatus/cob.js", None,
                   "device COB is dated by its record and served without a profile (devicestatus/cob.js)"),
    "D-19": Marker("lib/plugins/iob.js", r"\(a\.mills \|\| 0\) - \(b\.mills \|\| 0\)",
                   "device IOB sorts a NaN time as 0 (iob.js lastIOBDeviceStatus)"),
    "D-20": Marker("lib/server/cache.js", r"object\.mills \|\| object\.date",
                   "the cache dates entries by mills or else date (cache.js:47)"),
    "D-21": Marker("lib/api3/generic/update/validate.js", r"isSameAsStored",
                   "v3 accepts a first app/device and the created_at date on v1 records (update/validate.js)"),
    "D-22": Marker("lib/api3/generic/collection.js", r"Number\.isSafeInteger\(requested\)",
                   "v3 limit takes plain digits only (collection.js:85-90)"),
    "D-23": Marker("lib/api3/shared/writePurifier.js", None, "v3 writes are sanitized (writePurifier.js)"),
    "D-26": Marker("lib/server/query.js", None, "v1 queries by _id work (no ObjectID() call without new on driver 4+)",
                   check=_v1_id_queries_work),
    "D-27": Marker("lib/api3/shared/operationTools.js", r"function sendJSON \(\{ res, result, status, fields \}\)",
                   "API v3 answers in a {status, result} envelope, over plain HTTP, without a Date header "
                   "(api3/shared/operationTools.js sendJSON; 14.1.0's 3.0.0-alpha has none of these)"),
    "D-24": Marker("lib/server/food.js", r"docs\.map", "v1 food sets created_at on every document (food.js:49-51)"),
}

# Which documented difference can explain a failing test (pytest node id relative to tests_parity, regex).
EXPLAINS = [
    # First, so a 14.1.0 failure names its cause rather than a later v3 change it also lacks.
    # D-27: 14.1.0's API v3 is 3.0.0-alpha (no envelope, TLS and Date header required); every v3 exchange fails,
    # including the independent v3 reads that test_version_parity.py's stock_wire fixture compares against.
    (r"test_v3_api\.py::", "D-27"),
    (r"test_version_devices\.py::test_sgv_uploaded_through_v3_is_the_current_reading$", "D-27"),
    (r"test_version_parity\.py::test_(stock_original_time_distinguishes_stale_from_missing|"
     r"same_seed_and_read_scope_agree_on_stock_measurements|implemented_legacy_integration_matches_independent_"
     r"stock_reads|candidate_legacy_and_v3_match_same_stock_seed|basal_under_missing_seeded_profile_follows_stock)",
     "D-27"),
    (r"test_stock_parity\.py::test_card_change_text_grid_matches_nightscout$", "D-1"),
    (r"test_stock_parity\.py::test_card_shows_what_nightscout_shows$", "D-1"),
    # Up to 14.2.4 the factor is 18 (constants.json MMOL_TO_MGDL): on a mmol site 40.5 mg/dL shows 2.3, not 2.2,
    # and simplealarms compares 181 -> 10.1 with a 180 target top -> 10.0, so stock alarms high where 15.0.9 does not.
    (r"test_stock_parity\.py::test_card_display_limits_match_nightscout$", "D-1"),
    (r"test_simple_alarm\.py::test_strict_boundaries_units_eligibility_and_expiry$", "D-1"),
    # The card follows 15.0.9's IOB pill; before D-3, e.g. 0.29 U shows as 0.28U on the page.
    (r"test_stock_parity\.py::test_card_iob_and_cob_text_match_nightscout_pills$", "D-3"),
    (r"test_version_parity\.py::test_stock_get_responses_match_published_schema", "D-12"),
    (r"test_version_trace\.py::test_deleted_treatments_", "D-14"),
    (r"test_version_trace\.py::test_sgv_without_sys_time$", "D-20"),
    (r"test_version_trace\.py::test_integration_shows_what_the_connected_server_served$", "D-14"),
    (r"test_version_devices\.py::test_device_cob_selection\[(aaps_stale|loop_no_profile)\]$", "D-18"),
    (r"test_version_devices\.py::test_device_iob_with_unparseable_timestamp$", "D-19"),
    (r"test_v3_api\.py::test_search_paging_is_a_total_order_with_ties$", "D-17"),
    (r"test_v3_api\.py::test_fallback_fields_deduplicate_against_a_v1_record$", "D-21"),
    (r"test_v3_api\.py::test_entries_deduplicate_against_a_v1_entry_on_date_and_type$", "D-21"),
    (r"test_v3_api\.py::test_devicestatus_deduplicates_on_created_at_and_device$", "D-21"),
    (r"test_v3_api\.py::test_patch_of_a_v1_record_validates_a_first_app$", "D-21"),
    (r"test_v3_api\.py::test_profile_matching_a_v1_profile_is_rejected_on_utc_offset$", "D-21"),
    (r"test_v3_api\.py::test_search_limit_bounds\[1\.5-False\]$", "D-22"),
    (r"test_v3_api\.py::test_limit_accepts_plain_digits_only\[", "D-22"),
    (r"test_v3_api\.py::test_writes_strip_script_markup_except_settings\[(treatments|entries|devicestatus)-True\]$",
     "D-23"),
    (r"test_v3_api\.py::test_purifier_scrubs_nested_strings$", "D-23"),
    (r"test_v3_api\.py::test_food_from_v1_never_matches_by_created_at$", "D-24"),
    # D-26: these tests delete their own rows by _id; on 15.0.0 the delete is HTTP 500 and the rows stay behind.
    (r"test_stock_parity\.py::test_cgm_error_codes_show_what_nightscout_shows$", "D-26"),
    (r"test_stock_parity\.py::test_latest_unusable_stock_row_suppresses_older_alarm$", "D-26"),
    # Knock-on of D-26: the undeletable 39 row of the test above stays newest, so this test's baseline never shows.
    (r"test_stock_parity\.py::test_newest_entry_labelled_mmol_is_not_a_reading$", "D-26"),
]

AREAS = [
    ("Glucose, trend and thresholds (v1, properties)", r"test_stock_parity\.py::test_stock_|"
                                                       r"test_stock_parity\.py::test_units|"
                                                       r"test_stock_parity\.py::test_glucose|"
                                                       r"test_stock_parity\.py::test_trend"),
    ("Card text and colours", r"test_stock_parity\.py::test_card"),
    ("Alarms", r"test_simple_alarm\.py::"),
    ("Published API schemas", r"test_version_parity\.py::test_stock_get"),
    ("Read paths (legacy, current, v3)", r"test_version_parity\.py::|test_candidate_modes\.py::"),
    ("Deleted records and dateless SGVs", r"test_version_trace\.py::"),
    ("Device (loop/pump) IOB and COB", r"test_version_devices\.py::"),
    ("API v3", r"test_v3_api\.py::"),
    ("Other parity checks", r"test_stock_parity\.py::"),
]


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _read_from_container(container: str, path: str) -> bytes | None:
    copied = subprocess.run(["docker", "cp", f"{container}:{APP}/{path}", "-"], capture_output=True, check=False)
    if copied.returncode != 0:
        return None
    with tarfile.open(fileobj=io.BytesIO(copied.stdout)) as archive:
        member = archive.next()
        handle = archive.extractfile(member) if member is not None else None
        return handle.read() if handle is not None else None


def evaluate_markers(read: Callable[[str], bytes | None]) -> dict[str, bool]:
    """Which of 15.0.9's changes a release has, given a reader of its app files (path -> bytes or None)."""
    found: dict[str, bool] = {}
    for name, marker in MARKERS.items():
        if marker.check is not None:
            found[name] = marker.check(read)
            continue
        raw = read(marker.path)
        if marker.pattern is None:
            found[name] = raw is not None
        else:
            found[name] = raw is not None and re.search(marker.pattern, raw.decode()) is not None
    return found


def markers_in(app_root: Path) -> dict[str, bool]:
    """evaluate_markers over a copy of a release's app (lib/ and node_modules/, as conftest.copy_native makes)."""
    def read(path: str) -> bytes | None:
        file = app_root / path
        return file.read_bytes() if file.is_file() else None
    return evaluate_markers(read)


def collect_markers() -> dict[str, dict[str, bool]]:
    found: dict[str, dict[str, bool]] = {}
    for version, release in sorted(RELEASES.items(), key=lambda item: _version_key(item[0])):
        container = subprocess.run(["docker", "create", release.image], capture_output=True, text=True,
                                   check=True).stdout.strip()
        try:
            found[version] = evaluate_markers(lambda path: _read_from_container(container, path))
        finally:
            subprocess.run(["docker", "rm", container], capture_output=True, check=False)
    missing = [name for name, present in found.get(GATE, {}).items() if not present]
    if missing:
        raise SystemExit(f"the gate {GATE} lacks markers {missing}: the markers do not describe 15.0.9")
    return found


def _explanation(test: str, version: str, markers: dict[str, dict[str, bool]]) -> str | None:
    for pattern, difference in EXPLAINS:
        if re.search(pattern, test) and markers.get(version, {}).get(difference) is False:
            return difference
    return None


def _area(test: str) -> str:
    for label, pattern in AREAS:
        if re.search(pattern, test):
            return label
    return "Other parity checks"


def build_table(reports: list[dict], markers: dict[str, dict[str, bool]]) -> str:
    if any(not present for present in markers.get(GATE, {}).values()) or GATE not in markers:
        raise SystemExit(f"markers for the gate {GATE} are missing or incomplete")
    # outcome per version and test, over every profile run: a failure anywhere is a failure.
    runs: dict[str, list[str]] = defaultdict(list)
    outcome: dict[str, dict[str, str]] = defaultdict(dict)
    messages: dict[tuple[str, str], str] = {}
    for report in reports:
        version = report["nightscout"]
        runs[version].append(report["profile"])
        for test, result in report["tests"].items():
            # failed in any profile > passed in any profile > skipped everywhere
            observed = "failed" if result["outcome"] in ("failed", "error") else result["outcome"]
            previous = outcome[version].get(test, "skipped")
            outcome[version][test] = min(previous, observed, key=("failed", "passed", "skipped").index)
            if observed in ("failed", "skipped"):
                messages.setdefault((version, test), (result.get("message") or "").splitlines()[0][:200]
                                    if result.get("message") else "")
    versions = sorted(RELEASES, key=_version_key, reverse=True)
    areas = [label for label, _ in AREAS]
    lines = [
        "# Nightscout compatibility",
        "",
        "Generated by `tests_parity/compatibility.py` from parity-suite runs; do not edit by hand.",
        "",
        f"Every release is held to what {GATE} (the gate) serves. **same** means every test in the area passed;",
        "**differs: D-n** means every failure is a documented difference "
        "([nightscout-versions.md](nightscout-versions.md)) whose 15.0.9 change that release's own code lacks;",
        "**UNEXPLAINED** means a failure no documented difference accounts for. Official images start at 14.1.0;",
        "there are no 12.x or 13.x images on Docker Hub, so those releases are not covered.",
        "",
        "| Area | " + " | ".join(versions) + " |",
        "| --- |" + " --- |" * len(versions),
    ]
    unexplained_total = 0
    details: dict[str, list[str]] = defaultdict(list)
    for area in areas:
        cells = []
        for version in versions:
            if version not in runs:
                cells.append("not run")
                continue
            tests = {t: o for t, o in outcome[version].items() if _area(t) == area}
            if not tests:
                cells.append("—")
                continue
            failed = sorted(t for t, o in tests.items() if o == "failed")
            skipped = sorted(t for t, o in tests.items() if o == "skipped")
            explained = {t: _explanation(t, version, markers) for t in failed}
            unexplained = [t for t, why in explained.items() if why is None]
            unexplained_total += len(unexplained)
            for test in failed:
                why = explained[test]
                details[version].append(f"- `{test}`: " + (f"{why}" if why else "**UNEXPLAINED**")
                                        + (f" — {messages[(version, test)]}" if messages.get((version, test)) else ""))
            for test in skipped:
                details[version].append(f"- `{test}`: skipped — {messages.get((version, test), '')}")
            if unexplained:
                cell = f"**UNEXPLAINED ({len(unexplained)})**"
            elif failed:
                cell = "differs: " + ", ".join(sorted({w for w in explained.values() if w}, key=_d_key))
            else:
                cell = "same"
            if skipped:
                cell += f" ({len(skipped)} n/a)"
            cells.append(cell)
        lines.append(f"| {area} | " + " | ".join(cells) + " |")
    lines += ["", "## Runs", "", "| Release | Role | Image digest | Profiles run |", "| --- | --- | --- | --- |"]
    for version in versions:
        release = RELEASES[version]
        lines.append(f"| {version} | {release.role} | `{release.image.split('@')[1]}` | "
                     + (", ".join(sorted(runs[version])) if version in runs else "not run") + " |")
    lines += ["", "## Code markers", "",
              "Whether each release's own code has the 15.0.9 change behind a documented difference.", "",
              "| Difference | 15.0.9 change | " + " | ".join(versions) + " |",
              "| --- | --- |" + " --- |" * len(versions)]
    for name, marker in sorted(MARKERS.items(), key=lambda item: _d_key(item[0])):
        lines.append(f"| {name} | {marker.change} | "
                     + " | ".join("yes" if markers.get(v, {}).get(name) else "no" for v in versions) + " |")
    lines += ["", "## Failures and skips per release", ""]
    for version in versions:
        if details.get(version):
            lines += [f"### {version}", "", *details[version], ""]
    lines.append(f"Unexplained failures: {unexplained_total}.")
    return "\n".join(lines) + "\n"


def _d_key(name: str) -> int:
    return int(name.split("-")[1])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    mark = commands.add_parser("markers")
    mark.add_argument("--out", required=True, type=Path)
    table = commands.add_parser("table")
    table.add_argument("--reports", required=True, type=Path)
    table.add_argument("--markers", type=Path)
    table.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.command == "markers":
        args.out.write_text(json.dumps(collect_markers(), indent=2, sort_keys=True) + "\n")
        return 0
    markers = json.loads((args.markers or args.reports / "markers.json").read_text())
    reports = []
    for path in sorted(args.reports.glob("*.json")):
        data = json.loads(path.read_text())
        if isinstance(data, dict) and "tests" in data and data.get("subject") == "current":
            reports.append(data)
    text = build_table(reports, markers)
    args.out.write_text(text)
    return 1 if "**UNEXPLAINED" in text else 0


if __name__ == "__main__":
    raise SystemExit(main())
