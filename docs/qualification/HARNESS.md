# Qualification harness definition

This integration reports measurements from medical devices. A comparison counts only when it used one run, one loopback port, and one profile. A process that exits 0 after talking to a different run, or after skipping a required check, is not a pass.

## Definition of ready

- **DoR-H1** The stock commit and image digest are the pins in `tests_parity/stock.sh`.
- **DoR-H2** Each run has its own `PARITY_STATE_DIR`. Container names, the network, and the host port come from that directory's identity.
- **DoR-H3** Inputs are synthetic. A live site, token, or patient record is not an input.
- **DoR-H4** A sandboxed candidate probe is given `PARITY_BASE_URL` for that identity. It does not inherit `RUNNER_TEMP`.

## Definition of done

- **DoD-H1** `stop` removes only containers and the network labelled for that run. A foreign label is refused, and the other run stays up.
- **DoD-H2** A second run whose host port is already published fails. The first run's containers remain.
- **DoD-H3** `python3 -B -m tools.qualification.bootstrap --cache DIR --representative` exits non-zero when a required capability is missing or when the API, card, or installed Home Assistant representative check exits non-zero. Node 22 is not accepted as Node 24.
- **DoD-H4** A receipt `PASS`, `FAIL`, or `GAP` includes a command, evidence, and observation. `PASS` has an empty gap and is not listed as unexecuted. Follow the [handback contract](EVIDENCE.md) for pinned permalinks, checked artifact digests, prerequisite reviews and the two checkout identities. Never include local paths or secrets. `BLOCKED` names the blocker. A control `PASS` or `FAIL` records the change, baseline, failure, and restoration.
- **DoD-H5** An assigned attempt is resumed. It is not dispatched a second time.
- **DoD-H6** The dependency cache stores per-group installation metadata and Python environments. It does not store fixture bodies or secrets.
- **DoD-H7** The runner label is optional and has no effect on capability selection, installed packages or agreement. No runner name requires a code change.
- **DoD-H8** Inventory can report missing tools. Collection and execution must fail on missing prerequisites. An empty or incomplete run, a skipped qualification control or changed warm installation cannot be credited.
- **DoD-H9** Only a successful representative run emits a workload fingerprint. It covers checkout identity and cleanliness, relevant runtimes, input pins, dependency groups, collected IDs and passed counts. Paths, elapsed time, labels, optional probes and cache state are excluded. Check the expected revision independently.

Run `python3 -B -m tools.qualification.gate` from the tooling root on Linux with the two Python versions, uv and Node 24 available. This job exercises real API, HA and card workloads. It uses a simulated Docker lifecycle to check control logic. Real native comparisons run separately. See [the runner guide](ENVIRONMENT.md#e5--qualify-a-workload-on-any-runner).
