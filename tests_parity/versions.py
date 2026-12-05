"""The stock Nightscout releases the parity suite runs against (docs/parity/nightscout-versions.md).

15.0.9 is the latest stable release and gates merges. 14.2.6 is a much earlier release: running the same
suite against it shows which behaviour changed between versions. tests_parity/stock.sh starts either one and
records which in the state directory; every test reads the running version from there.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SchemaSource:
    image_path: str
    git_blob: str
    sha256: str


@dataclass(frozen=True)
class StockRelease:
    version: str
    role: str
    image: str
    schemas: dict[str, SchemaSource]


RELEASES = {
    "15.0.9": StockRelease(
        "15.0.9", "gate: latest stable",
        "docker.io/nightscout/cgm-remote-monitor:15.0.9@sha256:"
        "28ec928271a293745724f934df2ed9f2cddaf66442de734c2780662171b611a2",
        {
            "v1": SchemaSource("server/swagger.json", "bc23837bd405bb0c629cabdd938888a3ccd731eb",
                               "ed150108cca3cffd6442e165c903a92c2c36035a34d61cf0825997636bb3c7ab"),
            "v3": SchemaSource("api3/swagger.json", "62abb35abaa0a1658e30106909ba7df4c1035116",
                               "60afd6b5b33c7ce5da959239ad61ab92091dccfa52dde9cdb0458ef957e35aea"),
        },
    ),
    "14.2.6": StockRelease(
        "14.2.6", "trace: much earlier release",
        "docker.io/nightscout/cgm-remote-monitor:14.2.6@sha256:"
        "3b5972cf3d0f42b86d41359acf564309bf8855a557ce212149c086509608612a",
        {
            "v1": SchemaSource("server/swagger.json", "b041d5a2850e5e64c49ebc5dce321f151c9bc193",
                               "c3777a701b3e319e515389dd2de4f3f0826e31a886b00a5957db880ca2f7b478"),
            "v3": SchemaSource("api3/swagger.json", "67a54d97d95301753648d881d051d0b7353ae3de",
                               "23a4f28ec23c24df24e8f1b76e28371633d2d9bb71f13a0bcb348a396241197f"),
        },
    ),
}
GATE = "15.0.9"
MONGO_IMAGE = (
    "docker.io/library/mongo:5.0.32@sha256:"
    "5e3e87afd24d75e722884d777c5713d254f7e88ba65381b5d6484f75a21b73e3"
)


def release(version: str) -> StockRelease:
    if version not in RELEASES:
        raise RuntimeError(f"unknown stock Nightscout version {version!r}; expected one of {sorted(RELEASES)}")
    return RELEASES[version]
