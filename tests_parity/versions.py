"""The stock Nightscout releases the parity suite runs against (docs/parity/nightscout-versions.md).

15.0.9 is the latest stable release and gates merges. 14.2.6 is a much earlier release: running the same
suite against it shows which behaviour changed between versions. Every other official image from 14.1.0 (the
oldest on Docker Hub; there are no 12.x or 13.x images) is pinned for the compatibility table
(tests_parity/compatibility.py) and never gates. tests_parity/stock.sh takes the image from here and records
the version in the state directory; every test reads the running version from there.

Digests and schema checksums were read from the pulled images (docker inspect RepoDigests; git hash-object and
sha256 of lib/server/swagger.json and lib/api3/swagger.json; 14.1.0 ships its v1 schema at the app root).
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
    "15.0.8": StockRelease(
        "15.0.8", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:15.0.8@sha256:"
        "462266b2dac62f7fddc4656051039e53449f649d2a38851d6decd3a8b42e7301",
        {
            "v1": SchemaSource("server/swagger.json", "779b4495b1c3ca7e6c1770fcdde9ca4f051cb324",
                               "6cf2be15ebbfd8736d3a18c25a995c6fe049759543756b841b72e61042d5eff5"),
            "v3": SchemaSource("api3/swagger.json", "747a140af96dfdc7948f9ef6d47f16171f0a5912",
                               "7022ed4de222b7e892a5f0004d785bc0fdb5946834b08104184faca302c7f850"),
        },
    ),
    "15.0.7": StockRelease(
        "15.0.7", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:15.0.7@sha256:"
        "4399411fad4014352832865266207eb1ba4e3ec4129e4776ae3142a4e9abe913",
        {
            "v1": SchemaSource("server/swagger.json", "b041d5a2850e5e64c49ebc5dce321f151c9bc193",
                               "c3777a701b3e319e515389dd2de4f3f0826e31a886b00a5957db880ca2f7b478"),
            "v3": SchemaSource("api3/swagger.json", "20a8830a2142215cc5b4b57bff03e26aaa64752c",
                               "76e53f883a1604a763412b11e6d0ba61b902b8f1a529656d24175790fc59d7f6"),
        },
    ),
    "15.0.6": StockRelease(
        "15.0.6", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:15.0.6@sha256:"
        "868f024f0aaf746aa9c6f639b4add7a78b07bcf4382f9955c5af61d413cad989",
        {
            "v1": SchemaSource("server/swagger.json", "b041d5a2850e5e64c49ebc5dce321f151c9bc193",
                               "c3777a701b3e319e515389dd2de4f3f0826e31a886b00a5957db880ca2f7b478"),
            "v3": SchemaSource("api3/swagger.json", "20a8830a2142215cc5b4b57bff03e26aaa64752c",
                               "76e53f883a1604a763412b11e6d0ba61b902b8f1a529656d24175790fc59d7f6"),
        },
    ),
    "15.0.5": StockRelease(
        "15.0.5", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:15.0.5@sha256:"
        "87746b7bb2a5d949222599f30b4e31c7a7964a55fbebbe6e1306c24f753a61c3",
        {
            "v1": SchemaSource("server/swagger.json", "b041d5a2850e5e64c49ebc5dce321f151c9bc193",
                               "c3777a701b3e319e515389dd2de4f3f0826e31a886b00a5957db880ca2f7b478"),
            "v3": SchemaSource("api3/swagger.json", "20a8830a2142215cc5b4b57bff03e26aaa64752c",
                               "76e53f883a1604a763412b11e6d0ba61b902b8f1a529656d24175790fc59d7f6"),
        },
    ),
    "15.0.4": StockRelease(
        "15.0.4", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:15.0.4@sha256:"
        "e48465232099aef45c63cec2be03df5059590a4af6bb27e2218e3994a68996ff",
        {
            "v1": SchemaSource("server/swagger.json", "b041d5a2850e5e64c49ebc5dce321f151c9bc193",
                               "c3777a701b3e319e515389dd2de4f3f0826e31a886b00a5957db880ca2f7b478"),
            "v3": SchemaSource("api3/swagger.json", "20a8830a2142215cc5b4b57bff03e26aaa64752c",
                               "76e53f883a1604a763412b11e6d0ba61b902b8f1a529656d24175790fc59d7f6"),
        },
    ),
    "15.0.3": StockRelease(
        "15.0.3", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:15.0.3@sha256:"
        "f604dc4c03ca650d8bc8e769f3bfe7dcaacb8c70500e4511b353b86aff89e58e",
        {
            "v1": SchemaSource("server/swagger.json", "b041d5a2850e5e64c49ebc5dce321f151c9bc193",
                               "c3777a701b3e319e515389dd2de4f3f0826e31a886b00a5957db880ca2f7b478"),
            "v3": SchemaSource("api3/swagger.json", "20a8830a2142215cc5b4b57bff03e26aaa64752c",
                               "76e53f883a1604a763412b11e6d0ba61b902b8f1a529656d24175790fc59d7f6"),
        },
    ),
    "15.0.2": StockRelease(
        "15.0.2", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:15.0.2@sha256:"
        "ad29ca7a4de6c8829eda593a1e33350d9649f568a443ed011ea0796b88dd3a56",
        {
            "v1": SchemaSource("server/swagger.json", "b041d5a2850e5e64c49ebc5dce321f151c9bc193",
                               "c3777a701b3e319e515389dd2de4f3f0826e31a886b00a5957db880ca2f7b478"),
            "v3": SchemaSource("api3/swagger.json", "20a8830a2142215cc5b4b57bff03e26aaa64752c",
                               "76e53f883a1604a763412b11e6d0ba61b902b8f1a529656d24175790fc59d7f6"),
        },
    ),
    "15.0.1": StockRelease(
        "15.0.1", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:15.0.1@sha256:"
        "4e3f6fda1fe9ca820ac330059a3789ec33abc4c08e535f398cba4d8c5700567b",
        {
            "v1": SchemaSource("server/swagger.json", "b041d5a2850e5e64c49ebc5dce321f151c9bc193",
                               "c3777a701b3e319e515389dd2de4f3f0826e31a886b00a5957db880ca2f7b478"),
            "v3": SchemaSource("api3/swagger.json", "20a8830a2142215cc5b4b57bff03e26aaa64752c",
                               "76e53f883a1604a763412b11e6d0ba61b902b8f1a529656d24175790fc59d7f6"),
        },
    ),
    "15.0.0": StockRelease(
        "15.0.0", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:15.0.0@sha256:"
        "164988e19a8e656907971b3f8a9a5b6926510b8a2478879cd5c4c7f00934302a",
        {
            "v1": SchemaSource("server/swagger.json", "b041d5a2850e5e64c49ebc5dce321f151c9bc193",
                               "c3777a701b3e319e515389dd2de4f3f0826e31a886b00a5957db880ca2f7b478"),
            "v3": SchemaSource("api3/swagger.json", "20a8830a2142215cc5b4b57bff03e26aaa64752c",
                               "76e53f883a1604a763412b11e6d0ba61b902b8f1a529656d24175790fc59d7f6"),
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
    "14.2.5": StockRelease(
        "14.2.5", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:14.2.5@sha256:"
        "00c3b4833f1bc7cb6ed4df63138b19033464dc58f88215c2e3b9e63e5db9a6e1",
        {
            "v1": SchemaSource("server/swagger.json", "b041d5a2850e5e64c49ebc5dce321f151c9bc193",
                               "c3777a701b3e319e515389dd2de4f3f0826e31a886b00a5957db880ca2f7b478"),
            "v3": SchemaSource("api3/swagger.json", "67a54d97d95301753648d881d051d0b7353ae3de",
                               "23a4f28ec23c24df24e8f1b76e28371633d2d9bb71f13a0bcb348a396241197f"),
        },
    ),
    "14.2.4": StockRelease(
        "14.2.4", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:14.2.4@sha256:"
        "06e57a53ae7a444eae0a245b2a4c996f5ab11e3790cf5b3c72eadf4e4a88c627",
        {
            "v1": SchemaSource("server/swagger.json", "b6bacf3ebc482a516ea17a694c6b28315b17594c",
                               "8145c3c185ffd373ec057fa89dcb4568791bc048f51be039d3b38b2bc0471314"),
            "v3": SchemaSource("api3/swagger.json", "67a54d97d95301753648d881d051d0b7353ae3de",
                               "23a4f28ec23c24df24e8f1b76e28371633d2d9bb71f13a0bcb348a396241197f"),
        },
    ),
    "14.2.3": StockRelease(
        "14.2.3", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:14.2.3@sha256:"
        "257a0d7a9a69372fd0ddc050539fe22145b0a79471d9aa713812c8ea8bd2ab1a",
        {
            "v1": SchemaSource("server/swagger.json", "b6bacf3ebc482a516ea17a694c6b28315b17594c",
                               "8145c3c185ffd373ec057fa89dcb4568791bc048f51be039d3b38b2bc0471314"),
            "v3": SchemaSource("api3/swagger.json", "67a54d97d95301753648d881d051d0b7353ae3de",
                               "23a4f28ec23c24df24e8f1b76e28371633d2d9bb71f13a0bcb348a396241197f"),
        },
    ),
    "14.2.2": StockRelease(
        "14.2.2", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:14.2.2@sha256:"
        "e1b10b0a9d392b0982da6580fe6cb12cd2df0b0fc8c011f3b81c4d3d148d8326",
        {
            "v1": SchemaSource("server/swagger.json", "bc5589b786e3c6d117707591b2fe49da96c32fe6",
                               "17b207a5a2b546726f7872cf0508679a49d9fa84b8538486f8bb88cdaf63ab4b"),
            "v3": SchemaSource("api3/swagger.json", "67a54d97d95301753648d881d051d0b7353ae3de",
                               "23a4f28ec23c24df24e8f1b76e28371633d2d9bb71f13a0bcb348a396241197f"),
        },
    ),
    "14.2.1": StockRelease(
        "14.2.1", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:14.2.1@sha256:"
        "99deeee1bdd235266831e439027c24c70639d4a8885c49cd8ba618804f6dc72a",
        {
            "v1": SchemaSource("server/swagger.json", "abfc23371e89259390026943d6fd7220d869d905",
                               "5c8227f4cbfb564cf105535cf0d4d66c6f74f871f87bfe40c840c3e6b4c0e8f5"),
            "v3": SchemaSource("api3/swagger.json", "67a54d97d95301753648d881d051d0b7353ae3de",
                               "23a4f28ec23c24df24e8f1b76e28371633d2d9bb71f13a0bcb348a396241197f"),
        },
    ),
    "14.2.0": StockRelease(
        "14.2.0", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:14.2.0@sha256:"
        "d903e917b1116939bb6a61508896793f620c661bbb822d1e6382687916738770",
        {
            "v1": SchemaSource("server/swagger.json", "1a2ecb4972ed9ef78598b28951cffecd61e522f0",
                               "c5d5a6c84df863addb904e20ecdd3b0f93191b886695d442eb8cf9597c13dc38"),
            "v3": SchemaSource("api3/swagger.json", "67a54d97d95301753648d881d051d0b7353ae3de",
                               "23a4f28ec23c24df24e8f1b76e28371633d2d9bb71f13a0bcb348a396241197f"),
        },
    ),
    "14.1.0": StockRelease(
        "14.1.0", "compat: compatibility table only",
        "docker.io/nightscout/cgm-remote-monitor:14.1.0@sha256:"
        "f7426d5b1106982e541e0aed510328761dffa75d44af80d5bf12918383db37f2",
        {
            "v1": SchemaSource("../swagger.json", "cf8844996574926c3be4a4f3658b15eca2b5b4ef",
                               "a20b69b7446b8c466ad6cfe209a396cc23c36e2d7fdb2c25dcaf2a0191297250"),
            "v3": SchemaSource("api3/swagger.json", "b20bb0e6761911abdcc19f56e845a91fa80e2194",
                               "2f080578651ab2b24f98b4b9941635bc803a4aa98a2a5482249904235888ab7a"),
        },
    ),
}
GATE = "15.0.9"
MONGO_IMAGE = (
    "docker.io/library/mongo:5.0.32@sha256:"
    "5e3e87afd24d75e722884d777c5713d254f7e88ba65381b5d6484f75a21b73e3"
)


TRACE = "14.2.6"


def release(version: str) -> StockRelease:
    if version not in RELEASES:
        raise RuntimeError(f"unknown stock Nightscout version {version!r}; expected one of {sorted(RELEASES)}")
    return RELEASES[version]
