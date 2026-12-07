"""Compare the official Nightscout images on Docker Hub with the releases the parity suite pins (versions.py).

    python3 tests_parity/official_releases.py

Fails, listing each, when Docker Hub has an official release (a plain major.minor.patch tag) from the oldest
pinned release on that versions.py does not pin, or when a pinned tag now points at a different image than its
pinned digest. Either means the compatibility table and release.py TESTED_RELEASES no longer describe what users
can run. Development and other suffixed tags are not releases and are ignored.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from versions import RELEASES  # noqa: E402

REPOSITORY = "nightscout/cgm-remote-monitor"
TAGS = f"https://hub.docker.com/v2/repositories/{REPOSITORY}/tags?page_size=100"
RELEASE_TAG = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def _key(version: str) -> tuple[int, int, int]:
    return tuple(int(part) for part in version.split("."))  # type: ignore[return-value]


def _digest(row: dict) -> str:
    """The digest `docker pull` resolves the tag to: the index digest of a multi-architecture tag, or the one
    image's manifest digest for a single-architecture tag (14.x), which Docker Hub lists under images[]."""
    if isinstance(row.get("digest"), str):
        return row["digest"]
    images = [image.get("digest") for image in row.get("images") or [] if isinstance(image, dict)]
    return images[0] if len(images) == 1 and isinstance(images[0], str) else ""


def official_tags(url: str = TAGS) -> dict[str, str]:
    """Every plain release tag on Docker Hub with its image (index) digest."""
    tags: dict[str, str] = {}
    pages = 0
    while url:
        pages += 1
        if pages > 50:
            raise SystemExit("Docker Hub tag listing did not end after 50 pages")
        request = urllib.request.Request(url, headers={"Accept": "application/json",
                                                       "User-Agent": "parity-official-releases"})
        with urllib.request.urlopen(request, timeout=30) as response:
            page = json.load(response)
        for row in page.get("results", []):
            name = row.get("name")
            if isinstance(name, str) and RELEASE_TAG.fullmatch(name):
                tags[name] = _digest(row)
        url = page.get("next")
    return tags


def problems(tags: dict[str, str]) -> list[str]:
    oldest = min(map(_key, RELEASES))
    found = []
    for version in sorted(tags, key=_key):
        if _key(version) < oldest:
            continue
        if version not in RELEASES:
            found.append(f"{version}: official release on Docker Hub that versions.py does not pin")
            continue
        pinned = RELEASES[version].image.rpartition("@")[2]
        if tags[version] != pinned:
            found.append(f"{version}: Docker Hub tag now points at {tags[version] or 'no digest'}, pinned {pinned}")
    for version in sorted(set(RELEASES) - set(tags), key=_key):
        found.append(f"{version}: pinned but no longer tagged on Docker Hub")
    return found


def main() -> int:
    tags = official_tags()
    found = problems(tags)
    newer = [v for v in tags if _key(v) >= min(map(_key, RELEASES))]
    print(f"{len(newer)} official releases on Docker Hub from {min(RELEASES, key=_key)}; {len(RELEASES)} pinned")
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
