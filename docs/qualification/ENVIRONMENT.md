# Running qualification on any capable host

This is the operator's guide for the [queue](plan.json). It describes the previous division of labour and a portable replacement. The repository provides the inputs. The operator supplies a compatible execution environment. This document does not create VMs, change network settings, dispatch agents or confer write access.

## Bootstrap a replacement coordinator

Open the fork revision containing this runbook and the qualification tools. Record its full commit as the packet revision. The original documentation-only branch lacks the runner. Read the [index](README.md), [worker contract](WORKER.md) and [promotion policy](PROMOTION.md) there. The separate product under examination is `qa/platinum-medical-gates` at `27e251a1761b8e919d0adababf63ab2307ef21c7`. Never use a moving branch name as the receipt identity.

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

### Native parity requires an isolated runner

The original Q01–Q15 product uses fixed Docker names and port 1337. The newer tooling checkout has a different harness. In the tooling checkout, [stock.sh](../../tests_parity/stock.sh) names containers, the network, and the host port from the identity in `PARITY_STATE_DIR`. `stop` removes only resources labelled for that run. Use distinct directories and distinct run IDs. Repeated IDs can map to the same resource names, and different IDs can share a port. A second run whose host port is already published fails and leaves the first run in place. The container still listens on port 1337 inside the image. [conftest.py](../../tests_parity/conftest.py) and the sandboxed candidate probe read that same identity; the probe receives `PARITY_BASE_URL` because its process does not inherit `RUNNER_TEMP`. GitHub Actions still runs one site per runner. The [harness definition](HARNESS.md) is the definition of ready and the definition of done for this behaviour.

Use a dedicated disposable VM and Docker daemon per concurrent run, or serialise the entire start, test, report and stop lifecycle on a dedicated runner. Never start or stop on a shared daemon with unknown ownership. Use fresh state per run. Follow the workflow's unconditional cleanup. Verify no harness containers or network remain after cancellation. Record a blocked native lane if Docker is unavailable. Keep offline work and read-only evidence inspection running.

Use the two image digests in stock.sh. Run mgdl-default, mgdl-custom and mmol-custom. Current requires PARITY_REQUIRE_V3=1 and PARITY_SUBJECT=current. Verify actual wire selection. Preserve the current exit code. Reset stock for the legacy report and compare against the pinned upstream tree using the workflow's copied harness. Legacy remains informational. Full GitHub parity is required for promotion. A targeted Cloud probe need not duplicate the entire CI suite.

## E5 · Qualify a workload on any runner

No account, model or vendor is part of the acceptance rule. A human operator, local process, virtual machine or hosted agent can use the same commands. A runner needs the capabilities of its assigned work only. Use a disposable Linux environment for the complete suite. A planning worker can use a read-only checkout without Docker or HA. No vendor SDK, persistent service, secret or agent API is required.

Start in the **tooling checkout** containing this document. Run the commands below from its root. Choose a private cache outside the checkout. Use a separate writable cache per concurrent worker. To measure the pinned product, specify its clean checkout as the target. To qualify this tooling revision itself, use its own root as the target. Never copy the new harness into the old product and call that an unchanged product test.

```bash
set -euo pipefail
task=$(mktemp -d)
target=$(pwd)
runner=(python3 -B -m tools.qualification.bootstrap --root "$target" --cache "$task/cache")
"${runner[@]}" > "$task/inventory.json"
"${runner[@]}" --collect > "$task/collection.json"
# A collection can provision the cache. Use a new one for an actual cold proof.
proof=(python3 -B -m tools.qualification.bootstrap --root "$target" --cache "$task/proof" --representative)
"${proof[@]}" > "$task/cold.json"
UV_OFFLINE=1 "${proof[@]}" > "$task/warm.json"
python3 - "$task/cold.json" "$task/warm.json" <<'PY'
import json, pathlib, sys
cold, warm = [json.loads(pathlib.Path(p).read_text()) for p in sys.argv[1:]]
if [r["cache"] for r in (cold, warm)] != ["cold", "cached"]:
    raise SystemExit("wrong cache lifecycle")
for r in (cold, warm):
    if r["status"] != "ok" or not r["checkout"]["clean"] or not r["checkout"]["commit"]:
        raise SystemExit("invalid or unbound runner result")
if not cold["agreement"] or cold["agreement"] != warm["agreement"]:
    raise SystemExit("workload drift")
print(cold["checkout"]["commit"], cold["agreement"])
PY
```

Read [the harness contract](HARNESS.md) before interpreting a report. When using different machines, first verify the product and tooling commits independently. Cross-host comparison needs the same target and resolved runtime. Compare the actual inventory, dependency versions and tests when fingerprints differ. Store the full results privately with the worker receipt. A digest detects differences, it cannot authenticate the operator.

### Routing and limits

| Requested work | Required evidence | Inadequate evidence |
|---|---|---|
| Planning and source inspection | Pinned files and necessary history | A branch name without the selected revision |
| Tool readiness | Inventory with any requested `--require` probes present | A successful inventory without the requested capability |
| Test collection | Successful `--collect` with nonempty distinct IDs | Package installation alone |
| Representative execution | API, card and real HA alarm tests with matching pass counts, cold and warm agreement | An exit code without collection evidence |
| Native comparison | Isolated Docker resources and actual wire observations under the three profiles | Docker info, a fake daemon or the representative fingerprint |
| Interactive UI | Installed browser observations on the required HA version | Node-only rendering tests |
| Release | Trusted full workflow at the intended main SHA plus recorded decisions | Any worker assertion or PR-only run |

`--provider` is an optional descriptive string. Omit it freely. Existing shell aliases only supply this metadata. It cannot grant access, select tests or change agreement. Repeat `--require` for tool probes such as `git`, `docker` or `shellcheck`. Unknown names and missing requested tools fail. Docker availability never grants native parity. A browser probe recognises the configured Chrome executable only. Document an independent browser check when appropriate.

### Native Windows and restricted hosts

The complete shell/Docker lifecycle still requires a working Linux-compatible environment; Windows or a
provider label is neither an exemption nor an automatic failure. Inventory and standalone Python/Node
checks may run natively. The actual Bash probe executes a sentinel command: an inaccessible WSL launcher
or Git Bash fails. Require it explicitly with `--require bash --require docker` for native work, and still
run the native stock comparisons separately. Docker availability alone does not earn native credit.

For a Windows runner with CPython 3.13 and 3.14 installed at explicit paths, set
`QUAL_PYTHON_313` and `QUAL_PYTHON_314` to their absolute executable paths (PowerShell example below).
The version probe executes those binaries and rejects a mismatched or prerelease version; the provisioner
uses the measured exact version or explicit path. It selects `Scripts/python.exe` on Windows and
`bin/python` on POSIX. uv package and managed-interpreter directories are private children of the
task-owned cache, not implicit shared AppData. `UV_OFFLINE=1` is preserved. A cache located inside the
target checkout is rejected before provisioning.

```powershell
$env:QUAL_PYTHON_313 = 'C:\Python313\python.exe'
$env:QUAL_PYTHON_314 = 'C:\Python314\python.exe'
python -B -m tools.qualification.bootstrap --cache C:\workspace\private-ns-run-cache
# Add --representative only when both interpreters, Node 24 and uv are reported present.
# Full qualification additionally requires the shell/Docker lifecycle tests.
```

The paths above are examples, not installed-interpreter claims. A missing shell or interpreter is an
explicit blocker: do not skip its acceptance test or substitute mocked observations for full qualification.
The Node-22 rejection fixture uses a real platform-correct launcher. The full gate continues to require
every test, including the cold/warm and shell isolation controls.

## Engineering status

| Work | Enforced here | Remaining proof |
|---|---|---|
| E1 | Open command and capability reporting with explicit workload selection | Measure on a fresh host before assigning work |
| E2 | API and HA installations use group keys and verify installed version sets. Offline API installation uses a second environment | Produce reviewed transitive hash locks for every platform. Package metadata does not verify installed file contents |
| E3 | Simulated lifecycle tests plus hosted stock runs | Simultaneous real profiles on one daemon, interruption and cleanup. Keep isolation until demonstrated |
| E4 | Receipt and resume controls | Operator identity, evidence review and durable coordination across machines require separate proof |
| E5 | Anonymous invocation and arbitrary metadata share one contract. CI compares clean installs and reuse on a single hosted runner | Independent hosts must furnish their own evidence. Changing a label does not demonstrate another host |

The reference is [Validate](../../.github/workflows/validate.yml). One complete hosted qualification job runs after preflight. Editing the PR description runs the policy workflow without launching this full job. The job and its preflight dependency are checked by the workflow validator. Local runner reports never substitute for hosted evidence.
