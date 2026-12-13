"""Dependency cache keys. A changed input rebuilds only the groups that include it."""

from __future__ import annotations

import hashlib
from pathlib import Path

GROUPS = {
    "api": {
        "python": "3.13",
        "requirements": ("tests/requirements.txt",),
        "fixtures": ("tests/fixtures",),
    },
    "ha": {
        "python": "3.14",
        "requirements": (
            "tests_ha/requirements.txt",
            "tools/quality/requirements-ha-toolchain.txt",
        ),
        "fixtures": (),
    },
    "parity": {
        "python": "3.14",
        "requirements": (
            "tests_ha/requirements.txt",
            "tests_parity/requirements.txt",
        ),
        "fixtures": ("tests_parity/fixtures",),
    },
    "preflight": {
        "python": "3.14",
        "requirements": (".github/scripts/requirements-preflight.txt",),
        "fixtures": (),
    },
}

BANNED_CACHE_BYTES = (b"API_SECRET=", b"BEGIN PRIVATE KEY", b"patient-data")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fixture_digest(root: Path, relative_dirs: tuple[str, ...]) -> str:
    digest = hashlib.sha256()
    for relative in relative_dirs:
        base = root / relative
        if not base.exists():
            digest.update(relative.encode())
            digest.update(b"missing")
            continue
        files = sorted(path for path in base.rglob("*") if path.is_file())
        for path in files:
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def group_key(root: Path, name: str, *, python: str, system: str, machine: str) -> str:
    spec = GROUPS[name]
    digest = hashlib.sha256()
    digest.update(python.encode())
    digest.update(b"\0")
    digest.update(system.encode())
    digest.update(b"\0")
    digest.update(machine.encode())
    digest.update(b"\0")
    for relative in spec["requirements"]:
        digest.update(relative.encode())
        digest.update(sha256_bytes((root / relative).read_bytes()).encode())
    digest.update(fixture_digest(root, spec["fixtures"]).encode())
    return digest.hexdigest()


def keys_for(root: Path, *, versions: dict[str, str], system: str, machine: str) -> dict[str, str]:
    return {
        name: group_key(root, name, python=versions[spec["python"]], system=system, machine=machine)
        for name, spec in GROUPS.items()
    }


def rebuilds(previous: dict[str, str], current: dict[str, str]) -> list[str]:
    """Groups whose key changed. Missing previous keys are rebuilds; unchanged keys are not."""
    return sorted(name for name, key in current.items() if previous.get(name) != key)


def cache_is_clean(cache: Path) -> list[str]:
    """Return banned snippets found in the cache. Fixture bodies and secrets must not be stored."""
    found: list[str] = []
    if not cache.exists():
        return found
    for path in cache.rglob("*"):
        if not path.is_file():
            continue
        blob = path.read_bytes()
        for banned in BANNED_CACHE_BYTES:
            if banned in blob:
                found.append(f"{path}: {banned.decode()}")
    return found
