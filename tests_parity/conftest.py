"""Shared fixtures for the parity tests.

These tests run the integration against a real, pinned stock Nightscout started by ``stock.sh``. Expected
values never come from this repository: they come from the stock server's own responses, from Nightscout's own
source files copied out of the running container, or from JavaScript itself (``Number()``, truthiness).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import urllib.parse
import urllib.request

import pytest
import pytest_socket

pytest_plugins = ["pytest_homeassistant_custom_component"]

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent
# PARITY_SLOT lets several stock servers run side by side (tests_parity/stock.sh): slot n serves on port 1337+n
# with its own containers and state directory. Slot 0 is the default and keeps the original names.
SLOT = int(os.environ.get("PARITY_SLOT") or 0)
if not 0 <= SLOT <= 9:
    raise RuntimeError(f"PARITY_SLOT must be 0-9, not {SLOT}")
_SUFFIX = f"-{SLOT}" if SLOT else ""
PORT = 1337 + SLOT
BASE_URL = f"http://127.0.0.1:{PORT}"
NS_CONTAINER = f"parity-ns{_SUFFIX}"
MONGO_CONTAINER = f"parity-mongo{_SUFFIX}"
STATE_DIR = Path(os.environ.get("PARITY_STATE_DIR")
                 or Path(os.environ.get("RUNNER_TEMP", "/tmp")) / f"ns-parity{_SUFFIX}")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def allow_local_stock_server(socket_enabled):
    """Home Assistant's test plugin blocks sockets. Allow them; connections stay limited to 127.0.0.1."""
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    yield


class Stock:
    """Access to the running stock server, its database and its source files."""

    def __init__(self) -> None:
        secret_file = STATE_DIR / "secret"
        if not secret_file.exists():
            raise RuntimeError(f"No stock server state in {STATE_DIR}; run tests_parity/stock.sh start <profile>")
        self.secret = secret_file.read_text()
        self.profile = (STATE_DIR / "profile").read_text()
        self.version = (STATE_DIR / "version").read_text().strip()
        self._has_enclave: bool | None = None
        self._v1_id_queries_work: bool | None = None
        # Session fixtures are created before the per-test socket fixture runs.
        pytest_socket.enable_socket()
        pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)

    @property
    def setup_headers(self) -> dict[str, str]:
        """The API_SECRET digest this release accepts for fixture setup.

        lib/server/enclave.js (14.2.0 onwards, isApiKey) accepts a SHA-1 or a SHA-512 hex digest; SHA-512 is
        sent there. Releases without it (14.1.0) compare the header with env.api_secret, a SHA-1 hex digest
        (env.js:86-88, lib/authorization/index.js:99), so they are sent SHA-1.
        """
        if self._has_enclave is None:
            probe = subprocess.run(
                ["docker", "exec", NS_CONTAINER, "test", "-f", "/opt/app/lib/server/enclave.js"],
                capture_output=True, timeout=60, check=False,
            )
            if probe.returncode not in (0, 1):
                raise RuntimeError(f"could not inspect {NS_CONTAINER}: {probe.stderr.decode().strip()}")
            self._has_enclave = probe.returncode == 0
        digest = hashlib.sha512 if self._has_enclave else hashlib.sha1
        return {"api-secret": digest(self.secret.encode()).hexdigest()}

    # ---- HTTP -------------------------------------------------------------

    def get_raw(self, path: str) -> bytes:
        request = urllib.request.Request(BASE_URL + path, headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read()

    def get(self, path: str):
        return json.loads(self.get_raw(path))

    def post(self, path: str, body) -> None:
        request = urllib.request.Request(
            BASE_URL + path,
            data=json.dumps(body).encode(),
            method="POST",
            headers={"Content-Type": "application/json", **self.setup_headers},
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            response.read()

    @staticmethod
    def read_app_file(path: str) -> bytes | None:
        """A file of the running stock app, relative to /opt/app, or None when the release has no such file."""
        result = subprocess.run(["docker", "exec", NS_CONTAINER, "cat", f"/opt/app/{path}"],
                                capture_output=True, timeout=60, check=False)
        return result.stdout if result.returncode == 0 else None

    def delete_entry(self, row: dict) -> None:
        """Delete one stored entry through stock's v1 HTTP storage path.

        By its _id (DELETE /api/v1/entries/<id>) wherever that works. 15.0.0 answers any v1 query naming an _id
        with HTTP 500 (D-26: ObjectID() called without `new` on MongoDB driver 5), so there the same row is
        deleted with the v1 query form, by its device and exact date (lib/server/query.js parses `date` as an
        integer for entries).
        """
        if self._v1_id_queries_work is None:
            from .compatibility import MARKERS

            self._v1_id_queries_work = MARKERS["D-26"].check(self.read_app_file)
        if self._v1_id_queries_work:
            self.delete(f"/api/v1/entries/{row['_id']}")
            return
        if not isinstance(row.get("device"), str) or not isinstance(row.get("date"), int):
            raise AssertionError(f"cannot address entry {row.get('_id')} without its _id: no device and date")
        query = urllib.parse.urlencode({"find[device]": row["device"], "find[date]": row["date"]})
        self.delete(f"/api/v1/entries/?{query}")

    def delete(self, path: str) -> None:
        request = urllib.request.Request(BASE_URL + path, headers=self.setup_headers, method="DELETE")
        with urllib.request.urlopen(request, timeout=20) as response:
            response.read()

    # ---- database ---------------------------------------------------------

    def mongo(self, script: str) -> str:
        """Run JavaScript in the stock MongoDB shell against the Nightscout database."""
        result = subprocess.run(
            ["docker", "exec", "-i", MONGO_CONTAINER, "mongo", "nightscout", "--quiet"],
            input=script, capture_output=True, text=True, timeout=60, check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(f"mongo shell failed: {result.stderr.strip()}")
        return result.stdout

    # ---- Nightscout's own source -------------------------------------------

    def copy_native(self, destination: Path) -> Path:
        """Copy the running server's lib/ directory out of the container, unchanged.

        The server's own node_modules is copied beside it, so modules such as lib/plugins/bgnow.js and
        lib/sandbox.js load with exactly the dependencies that version ships (15.0.9 needs more than lodash).
        """
        for app in ("/opt/app", "/app", "/usr/src/app"):
            probe = subprocess.run(
                ["docker", "exec", NS_CONTAINER, "test", "-f", f"{app}/lib/units.js"],
                capture_output=True, check=False,
            )
            if probe.returncode == 0:
                subprocess.run(["docker", "cp", f"{NS_CONTAINER}:{app}/lib", str(destination)], check=True)
                subprocess.run(["docker", "cp", f"{NS_CONTAINER}:{app}/node_modules", str(destination)], check=True)
                # 14.1.0 publishes its v1 schema at the app root, not in lib/server (versions.py).
                root_schema = subprocess.run(
                    ["docker", "exec", NS_CONTAINER, "test", "-f", f"{app}/swagger.json"],
                    capture_output=True, check=False,
                )
                if root_schema.returncode == 0:
                    subprocess.run(["docker", "cp", f"{NS_CONTAINER}:{app}/swagger.json", str(destination)], check=True)
                return destination / "lib"
        raise RuntimeError("Could not find Nightscout's lib/ directory in the stock container")


@pytest.fixture(scope="session")
def stock() -> Stock:
    return Stock()


@pytest.fixture(scope="session")
def native_lib(stock: Stock, tmp_path_factory) -> Path:
    return stock.copy_native(tmp_path_factory.mktemp("native"))


def node(script: Path, payload) -> object:
    """Run a Node script with a JSON payload on stdin and return its JSON output."""
    result = subprocess.run(
        ["node", str(script)], input=json.dumps(payload), capture_output=True, text=True, timeout=120, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"{script.name} failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def approved_exceptions() -> dict[str, dict]:
    """Owner-approved exceptions that relax a default-configuration comparison (CONTRIBUTING.md, U-8)."""
    return json.loads((HERE / "exceptions.json").read_text())["approved"]


# ---- three-way report -------------------------------------------------------
#
# With PARITY_REPORT set, every test's outcome, every mismatch it found and every owner-approved exception it
# relied on are written to that JSON file. tests_parity/three_way_report.py compares the current product's
# report with the legacy (upstream) product's report on the same stock site.

_RESULTS: dict[str, dict] = {}
_ACTIVE: dict[str, str | None] = {"nodeid": None}
_RANK = {"passed": 0, "skipped": 1, "failed": 2}


def _entry(nodeid: str | None) -> dict:
    return _RESULTS.setdefault(nodeid or "<session>", {
        "outcome": "passed", "message": "", "mismatches": [], "exceptions": [],
    })


def pytest_runtest_setup(item):
    _ACTIVE["nodeid"] = item.nodeid
    _entry(item.nodeid)


def pytest_collectreport(report):
    # A module that fails to import is a failed check, not an absent one.
    if report.failed:
        entry = _entry(f"{report.nodeid}::<collection>")
        entry["outcome"] = "failed"
        entry["message"] = (report.longreprtext or "collection error").strip().splitlines()[-1][:400]


def pytest_runtest_logreport(report):
    entry = _entry(report.nodeid)
    outcome = "failed" if report.failed else "skipped" if report.skipped else "passed"
    if _RANK[outcome] > _RANK[entry["outcome"]]:
        entry["outcome"] = outcome
        crash = getattr(getattr(report, "longrepr", None), "reprcrash", None)
        if crash is not None and getattr(crash, "message", ""):
            text = crash.message
        elif isinstance(report.longrepr, tuple):  # skip: (path, line, reason)
            text = str(report.longrepr[-1])
        else:
            text = report.longreprtext if hasattr(report, "longreprtext") else str(report.longrepr or "")
        first = next((line.strip() for line in text.splitlines() if line.strip()), "")
        entry["message"] = first[:400]


def pytest_sessionfinish(session, exitstatus):
    target = os.environ.get("PARITY_REPORT")
    if not target:
        return
    sha = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                         check=False).stdout.strip()
    profile = (STATE_DIR / "profile").read_text() if (STATE_DIR / "profile").exists() else ""
    version = (STATE_DIR / "version").read_text().strip() if (STATE_DIR / "version").exists() else ""
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    Path(target).write_text(json.dumps({
        "subject": os.environ.get("PARITY_SUBJECT", "current"), "product_sha": sha, "profile": profile,
        "nightscout": version,
        "exit_status": int(exitstatus), "tests": _RESULTS,
    }, default=str, ensure_ascii=False, indent=1))


def note_exception(exception_id: str, item: dict) -> None:
    """Record that the current test accepted a difference from Nightscout under an approved exception."""
    _entry(_ACTIVE["nodeid"])["exceptions"].append({"id": exception_id, **item})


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
