"""A second stock Nightscout server for one test, and the browser driver for its rendered page.

The suite's own server runs at PARITY_SLOT; tests that need other site settings start another server of the same
release with tests_parity/stock.sh at a slot of their own, write to it through its API, and read what it serves and
what its own page shows (tests_parity/js/stock_page.mjs).
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import urlencode
import urllib.request

from .conftest import HERE

STOCK = HERE / "stock.sh"


class SecondSite:
    """A test's own stock server, beside the suite's (stock.sh at another slot): URL, secret, writes and reads."""

    def __init__(self, configured: str, state_dir: Path, slot: int, device: str) -> None:
        self.configured = configured
        self.slot = slot
        self.url = f"http://127.0.0.1:{1337 + slot}"
        self.device = device
        self.secret = (state_dir / "secret").read_text()
        container = f"parity-ns-{slot}"
        enclave = subprocess.run(["docker", "exec", container, "test", "-f", "/opt/app/lib/server/enclave.js"],
                                 capture_output=True, timeout=60, check=False).returncode == 0
        # As Stock.setup_headers: SHA-512 where lib/server/enclave.js accepts it, SHA-1 before (14.1.0).
        digest = hashlib.sha512 if enclave else hashlib.sha1
        self.headers = {"api-secret": digest(self.secret.encode()).hexdigest()}

    def request(self, method: str, path: str, body=None):
        data = None if body is None else json.dumps(body).encode()
        headers = {"Accept": "application/json", **({"Content-Type": "application/json"} if data else {}),
                   **(self.headers if method != "GET" else {})}
        request = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read()
        return json.loads(raw) if raw and method == "GET" else None

    def write_reading(self, mgdl: float, now: datetime) -> None:
        """The reading at `now` with the same value 5 and 10 minutes before it (flat AR2, one 5-minute value)."""
        rows = []
        for minutes in (10, 5, 0):
            at = now - timedelta(minutes=minutes)
            rows.append({"type": "sgv", "sgv": mgdl, "date": int(at.timestamp() * 1000),
                         "dateString": at.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                         "direction": "Flat", "device": self.device})
        self.request("POST", "/api/v1/entries", rows)

    def write_profile(self) -> None:
        """The page opens only on a site with a profile active over its whole chart (lib/client/renderer.js sends it
        to /profile otherwise)."""
        at = datetime.now(timezone.utc) - timedelta(days=7)
        stamp = at.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        units = "mmol" if self.configured.startswith("site:mmol") else "mg/dl"
        self.request("POST", "/api/v1/profile", {
            "defaultProfile": "Sweep", "startDate": stamp, "created_at": stamp, "units": units,
            "store": {"Sweep": {"dia": 3, "carbs_hr": 20, "units": units, "timezone": "Etc/UTC", **{
                key: [{"time": "00:00", "value": value, "timeAsSeconds": 0}]
                for key, value in {"basal": 0.85, "sens": 48, "carbratio": 10,
                                   "target_low": 90, "target_high": 110}.items()}}},
        })

    def prepare(self) -> None:
        """A profile and a first reading (between the served targets), loaded into the server's own data.

        The page opens only on a site whose profile covers its chart, which it draws from data: until then it sends
        the browser to the profile editor (lib/client/renderer.js). The server loads writes into the data it sends
        pages a moment later (lib/server/bootevent.js data-received), so wait for both in that data."""
        self.write_profile()
        thresholds = self.request("GET", "/api/v1/status.json")["settings"]["thresholds"]
        first = round((thresholds["bgTargetBottom"] + thresholds["bgTargetTop"]) / 2)
        self.write_reading(first, datetime.now(timezone.utc))
        deadline = time.monotonic() + 60
        while True:
            data = self.request("GET", "/api/v2/ddata/at/")
            if data.get("profiles") and any(row.get("mgdl") == first for row in data.get("sgvs") or []):
                return
            if time.monotonic() > deadline:
                raise RuntimeError("the second server did not load its profile and first reading")
            time.sleep(0.5)

    async def delete_readings(self) -> None:
        """Delete the sweep's readings and wait until the server's own data no longer holds them."""
        self.request("DELETE", "/api/v1/entries/?" + urlencode({"find[device]": self.device}))
        deadline = time.monotonic() + 60
        while any(row.get("device") == self.device
                  for row in self.request("GET", "/api/v2/ddata/at/").get("sgvs") or []):
            if time.monotonic() > deadline:
                raise RuntimeError("the second server kept deleted readings in its data")
            await asyncio.sleep(0.2)



@contextmanager
def second_site(configured: str, version: str, state_dir: Path, slot: int, device: str):
    """Start stock.sh `configured` at `slot`, prepared with a profile and a first reading; stop it afterwards."""
    environment = {**os.environ, "PARITY_SLOT": str(slot), "PARITY_STATE_DIR": str(state_dir)}
    started = subprocess.run([str(STOCK), "start", configured, version], env=environment,
                             capture_output=True, text=True, timeout=300, check=False)
    try:
        if started.returncode != 0:
            raise RuntimeError(f"second server did not start: {started.stderr.strip()}")
        site = SecondSite(configured, state_dir, slot, device)
        site.prepare()
        yield site
    finally:
        subprocess.run([str(STOCK), "stop"], env=environment, capture_output=True, timeout=120, check=False)


class Browser:
    """tests_parity/js/stock_page.mjs: the stock page (alarms on, alarms off) and the card, in Chromium."""

    def __init__(self) -> None:
        self.process = subprocess.Popen(["node", str(HERE / "js" / "stock_page.mjs")], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, text=True)

    def __call__(self, op: str, **arguments):
        self.process.stdin.write(json.dumps({"op": op, **arguments}) + "\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError(f"stock_page.mjs exited during {op}")
        reply = json.loads(line)
        if "error" in reply:
            raise RuntimeError(f"stock_page.mjs {op}: {reply['error']}")
        return reply

    def close(self) -> None:
        try:
            if self.process.poll() is None:
                self("close")
        finally:
            self.process.stdin.close()
            self.process.wait(timeout=60)
            self.process.stdout.close()
