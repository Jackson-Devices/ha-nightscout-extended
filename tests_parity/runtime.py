"""Run-specific parity resource names.

The shell harness and every Python Docker caller load the same identity file.
Names, the loopback port and the run label are a pure function of an 8-digit
hex run id, so two state directories cannot share a container, network or port.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

RUN_ID_RE = re.compile(r"^[0-9a-f]{8}$")
LABEL_DISPOSABLE = "org.nightscout.parity.disposable"
LABEL_RUN = "org.nightscout.parity.run"


def port_for(run_id: str) -> int:
    """Return the loopback port reserved for this run. Range 20000–39999."""
    if RUN_ID_RE.fullmatch(run_id) is None:
        raise ValueError(f"run id must be 8 hex characters, got {run_id!r}")
    return 20000 + (int(run_id, 16) % 20000)


def names_for(run_id: str) -> dict[str, object]:
    port = port_for(run_id)
    return {
        "run_id": run_id,
        "port": port,
        "base_url": f"http://127.0.0.1:{port}",
        "network": f"parity-net-{run_id}",
        "mongo": f"parity-mongo-{run_id}",
        "nightscout": f"parity-ns-{run_id}",
    }


def state_dir() -> Path:
    raw = os.environ.get("PARITY_STATE_DIR") or str(
        Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "ns-parity"
    )
    return Path(raw)


def load(directory: Path | None = None) -> dict[str, object]:
    directory = directory or state_dir()
    path = directory / "identity.json"
    if not path.is_file():
        raise FileNotFoundError(
            f"No parity identity in {directory}. "
            "Run tests_parity/stock.sh start <profile> for this state directory."
        )
    data = json.loads(path.read_text())
    expected = names_for(str(data["run_id"]))
    for key, value in expected.items():
        if data.get(key) != value:
            raise ValueError(f"identity {key} does not match run id {data.get('run_id')}")
    return data


def allocate(directory: Path, run_id: str | None = None) -> dict[str, object]:
    """Create or reuse the identity for this state directory. Never borrows another run."""
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    existing = directory / "identity.json"
    chosen = run_id or os.environ.get("PARITY_RUN_ID")
    if existing.is_file():
        current = load(directory)
        if chosen is None or chosen == current["run_id"]:
            return current
        raise ValueError(
            f"refusing to retarget {directory} from run {current['run_id']} to {chosen}"
        )
    if chosen is None:
        chosen = hashlib.sha256(os.urandom(16)).hexdigest()[:8]
    data = names_for(chosen)
    text = json.dumps(data, indent=2) + "\n"
    existing.write_text(text)
    os.chmod(existing, 0o600)
    _write_shell_env(directory / "env.sh", data)
    return data


def _write_shell_env(path: Path, data: dict[str, object]) -> None:
    lines = []
    for key, shell_name in (
        ("run_id", "RUN_ID"),
        ("port", "PORT"),
        ("base_url", "BASE_URL"),
        ("network", "NET"),
        ("mongo", "MONGO"),
        ("nightscout", "NS"),
    ):
        value = data[key]
        if shell_name == "PORT":
            if not isinstance(value, int):
                raise ValueError("port is not an integer")
            rendered = str(value)
        else:
            rendered = str(value)
            if not re.fullmatch(r"[A-Za-z0-9_.:/-]+", rendered):
                raise ValueError(f"unsafe identity value for {shell_name}")
        lines.append(f"{shell_name}={rendered}")
    path.write_text("\n".join(lines) + "\n")
    os.chmod(path, 0o600)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Allocate or load a parity run identity")
    parser.add_argument("action", choices=("allocate", "load", "port"))
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--run-id")
    args = parser.parse_args(argv)
    try:
        if args.action == "port":
            if args.run_id is None:
                raise ValueError("port requires --run-id")
            print(port_for(args.run_id))
            return 0
        directory = args.state_dir or state_dir()
        data = allocate(directory, args.run_id) if args.action == "allocate" else load(directory)
    except (OSError, ValueError, FileNotFoundError, json.JSONDecodeError) as exc:
        print(f"parity identity: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
