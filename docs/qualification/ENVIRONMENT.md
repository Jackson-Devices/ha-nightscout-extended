# Running qualification from Codex or Cursor

This is the operator's guide for the [queue](plan.json). It describes the previous division of labour and a portable replacement. The repository provides the inputs. Each provider provisions its own compute. This document does not create VMs, change network settings, dispatch agents or confer write access.

## Bootstrap a replacement coordinator

Open the fork branch `docs/qualification-handoff-27e251a`. Record its full commit as the packet revision. Read the [index](README.md), [worker contract](WORKER.md) and [promotion policy](PROMOTION.md) there. The separate product under examination is `qa/platinum-medical-gates` at `27e251a1761b8e919d0adababf63ab2307ef21c7`. Never use a moving branch name as the receipt identity.

> Coordinate the read-only qualification of Jackson-Devices/ha-nightscout-extended. Read docs/qualification/ENVIRONMENT.md and plan.json on the packet revision. Confirm product and packet identities. Run the capability checks before expensive work. Issue one ready packet per fresh worker. Keep an external ledger of assignments, collect receipt.json plus sanitised evidence, have another worker verify each return, and release dependent cases when their inputs are verified. Start with Q01–Q04. No production edits, upstream action, deployments, owner decisions or live data. Stop only the affected path on a blocker. Return a restartable ledger and a short list of decisions.

## What the original controller did

The parent broke work into named assignments, followed up with the same workers when necessary, commissioned independent review and assembled a candidate. It also managed distinct hosted verification sessions. In later batches a verifier received an exact commit and Git tree, or a base plus a checksummed patch and expected resulting tree. It ran preflight first and returned focused observations. The parent reconciled the evidence and published the intended fork changes. GitHub Actions independently tested the published revision. A task summary alone cannot replace that evidence.

| Role | Required capability | Keep separate |
|---|---|---|
| Coordinator | Read refs, queue, prior receipts, CI and worker results | Keep publication and approval separate from audit workers. |
| Contract author | Fresh context with approved public native inputs only | No candidate tree, earlier answers, implementation-derived hypotheses or product history. |
| Auditor | Pinned product, task brief, synthetic fixtures and relevant tools | Temporary probes only. No pushes or workflow launches. |
| Verifier | Clean independent checkout and receipt identifiers | Reproduce results without inheriting modified worker files. |
| Hosted CI | Trusted workflow on the published revision | Release readiness needs its own exact main evidence. |

The earlier source-isolated author environment was distinct from the ordinary integration checkout. An early check found the VM's network restriction did not cover hosted chat tools. Audit repository mounts, conversation history, connectors, inherited context and available tools separately. An ordinary subagent with inherited context cannot claim blind authorship. For an independent oracle, send **only** a neutral scenario and native references to a separate clean context, freeze its expected table and digest, then give the comparison worker the packet. If this cannot be demonstrated, label the result non-blind. Preserve the old reference set separately and re-pin inputs for the current stock version. Do not assume the older math-review branch or its lock files exist here.

## Running the queue without platform-specific state

1. Persist one row per attempt in the authorised task workspace outside the product checkout. Include task ID, attempt number, packet SHA, product SHA and tree, provider, worker reference, dependency receipt digests, state, evidence location and reviewer. Never include tokens, private URLs or patient data. Use a durable restricted location for handbacks. A VM scratch directory alone will not survive replacement.
2. Move a row through ready, assigned, returned and reviewed. Use blocked for a specific missing dependency. One coordinator owns assignment. Check for an active attempt before retrying. Supersede older attempts explicitly. After interruption reload the ledger and evidence, reconcile live assignments and resume only unfinished work.
3. Run Q01–Q04 independently where capacity permits. If only one session is available, process them in order and obtain separate review. A product-blind author must not receive the Q packet containing likely answers. Route each focused case to the least expensive capable worker. Do not relay full chat histories.
4. Match results to the packet's case IDs exactly once, including failures, gaps and blockers. Verify the separate negative control, evidence, environment and tree. An independent reviewer repeats consequential failures and a boundary pass. Reject missing IDs, stale SHAs, unexecuted claims and unexplained skips. A reviewed failure can feed another investigation. It does not establish product readiness.
5. If a common setup step fails, retain its first actionable error. Run independent checks and repair the shared prerequisite once. Reassign only missed cases. After a source change identify affected dependencies and invalidate their old evidence. Follow [promotion](PROMOTION.md) for subsequent fixes.

## Reproduce the environment

Use a disposable Linux x86-64 environment with Bash, Git, curl, tar, sha256sum, uv, Python 3.13 and 3.14, Node 24, ShellCheck and the pinned actionlint in [preflight](../../.github/workflows/workflow-lint.yml). Record actual versions. Fetch the two revisions and any necessary ancestry during setup. Q01 needs history and read access to PR metadata. A shallow clone may be sufficient for a single sensor test but cannot prove ancestry.

From a clean packet checkout, create a separate product worktree in a fresh task-owned directory. If the commit is unavailable, retrieve it from the fork or report BLOCKED. Never reset a user's checkout.

```bash
set -euo pipefail
packet=$(git rev-parse HEAD)
product=27e251a1761b8e919d0adababf63ab2307ef21c7
git cat-file -e "$product^{commit}"
work=$(mktemp -d)
git worktree add --detach "$work/product" "$product"
cd "$work/product"
test "$(git rev-parse HEAD)" = "$product"
test -z "$(git status --porcelain)"
printf 'packet=%s product=%s tree=%s\n' "$packet" "$product" "$(git rev-parse HEAD^{tree})"
```

If a provider disallows worktrees, use two clean checkouts and the same identity checks. For a future patch-based verifier, validate the base and patch SHA-256 before applying to an isolated copy. Compare the resulting staged tree from git write-tree to the supplied tree. Reject mismatches. Prefer immutable Git commits whenever possible.

### Capability checks

| Capability | Prove it before claiming it |
|---|---|
| Static review | Required paths and historical refs resolve. Record which GitHub metadata is accessible. |
| API and card | Run standalone API on Python 3.13 and card tests on Node 24. Check test counts and exit codes. |
| Installed HA | Python 3.14 with tests_ha/requirements.txt and tools/quality/requirements-ha-toolchain.txt. Verify HA 2026.10.4 and pytest-homeassistant-custom-component 0.13.375, then exercise actual HA setup and an entity assertion. |
| Native parity | Separate Python 3.14 environment with tests_ha/requirements.txt and tests_parity/requirements.txt. Verify Docker daemon access, pinned images, private network, loopback, docker exec and docker cp. |
| UI or compatibility | An actual installed browser or separate compatible HA matrix. A Node helper or import check cannot earn this credit. |

Use the exact [Validate](../../.github/workflows/validate.yml), [preflight](../../.github/workflows/workflow-lint.yml) and [parity](../../.github/workflows/parity.yml) commands for matching CI claims. The following setup mirrors the separate dependency groups. Run only the groups needed. Prefer the pinned workflow over the short unpinned development examples. Recreate environments when inputs change.

```bash
uv venv --python 3.13 "$work/api"
uv pip install --python "$work/api/bin/python" -r tests/requirements.txt
uv venv --python 3.14 "$work/ha"
uv pip install --python "$work/ha/bin/python" -r tests_ha/requirements.txt -r tools/quality/requirements-ha-toolchain.txt
uv venv --python 3.14 "$work/parity"
uv pip install --python "$work/parity/bin/python" -r tests_ha/requirements.txt -r tests_parity/requirements.txt
"$work/ha/bin/python" -c 'from importlib.metadata import version; print(version("homeassistant"), version("pytest-homeassistant-custom-component"))'
```

Install the preflight requirements in their own environment as specified in the workflow. Verify actionlint's archive checksum. Preflight includes policy controls, stock contract controls, inventory, syntax and lint. If preflight fails, stop dependent runtime work. After preflight, focused examples are:

```bash
"$work/api/bin/python" -m pytest tests -q
node --test tests_js/*.test.mjs
"$work/ha/bin/python" -m pytest -c tests_ha/pytest.ini tests_ha/test_glucose_alarm.py -q
```

If setup and agent phases use different shells, save the non-secret workspace path in task state and re-establish the variables and working directory. Do not rely on activated shells or background services surviving a snapshot. Record resolved dependencies and image digests. Keep installation caches separate from datasets, credentials, active test sites and reports.

### Native parity has an exclusive runner requirement today

[stock.sh](../../tests_parity/stock.sh) names containers, the network, and the host port from the identity in `PARITY_STATE_DIR`. `stop` removes only resources labelled for that run. Two state directories are two runs. A second run whose host port is already published fails and leaves the first run in place. The container still listens on port 1337 inside the image. [conftest.py](../../tests_parity/conftest.py) and the sandboxed candidate probe read that same identity; the probe receives `PARITY_BASE_URL` because its process does not inherit `RUNNER_TEMP`. GitHub Actions still runs one site per runner. The [harness definition](HARNESS.md) is the definition of ready and the definition of done for this behaviour.

Use a dedicated disposable VM and Docker daemon per concurrent run, or serialise the entire start, test, report and stop lifecycle on a dedicated runner. Never start or stop on a shared daemon with unknown ownership. Use fresh state per run. Follow the workflow's unconditional cleanup. Verify no harness containers or network remain after cancellation. Record a blocked native lane if Docker is unavailable. Keep offline work and read-only evidence inspection running.

Use the two image digests in stock.sh. Run mgdl-default, mgdl-custom and mmol-custom. Current requires PARITY_REQUIRE_V3=1 and PARITY_SUBJECT=current. Verify actual wire selection. Preserve the current exit code. Reset stock for the legacy report and compare against the pinned upstream tree using the workflow's copied harness. Legacy remains informational. Full GitHub parity is required for promotion. A targeted Cloud probe need not duplicate the entire CI suite.

## Provider adapters and next engineering work

- **Codex Cloud** uses its own [setup and maintenance scripts](https://developers.openai.com/codex/cloud/environments/). Recheck runtime, network policy and tool access in a fresh task after changes. Old sessions do not prove new settings.
- **Cursor Cloud** provisions its own [environment](https://cursor.com/docs/cloud-agent/setup). Use its installation phase for repeatable dependency setup and its start phase for required services. Run a fresh and a resumed worker before accepting the configuration. Local Cursor can use a dedicated Linux VM instead.
- **GitHub Actions** remains the common reference for both. A matching successful job is evidence for its tested SHA and case set only. It cannot validate an unpushed mutation or replace an independent reproduction.

The E1–E5 tooling is implemented under `tools/qualification/`. Its definition of ready and definition of done are in [HARNESS.md](HARNESS.md). The original acceptance table remains the contract:

| Order | Deliverable | Acceptance |
|---|---|---|
| E1 | Shared bootstrap, capability report and short root AGENTS.md pointing to this runbook | Cold and cached runs agree on versions, pins and collected test IDs on both providers. A missing capability is explicit. No silent fallback. |
| E2 | Pin resolved dependency sets and invalidate caches using Python, OS, architecture, requirements and fixture digests | A changed input rebuilds only its affected groups. No fixture data or secrets persist. Verify offline execution after provisioning. |
| E3 | Make native harness resources run-specific across shell, Python and every direct Docker caller | Start two independent synthetic profiles, cancel one and prove the other remains healthy. Verify no leftovers, label ownership, port isolation and cancelled-run recovery. Keep serialisation until proven. |
| E4 | Add a queue and receipt validator plus a durable resume test | Reject duplicate or missing cases, mismatched trees, stale dependency receipts, claimed passes without proof and invalid controls. Interrupt and resume without duplicate dispatch. |
| E5 | Thin provider setup adapters and qualification receipts | Fresh and cached Codex and Cursor runs reproduce the same representative API, HA and card checks. Record native support separately. Reject a deliberately broken fixture and pass after restoration. |

No provider's saved VM, permissions or conversation history are assumed portable. Do not add credentials, live Nightscout settings or private handback locations to the repository.
