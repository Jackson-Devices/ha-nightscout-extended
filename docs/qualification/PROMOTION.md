# From audit evidence to a contribution

## Triage

Deduplicate findings by cause. Assign an ID, affected SHAs and modes, smallest input, expected authority, actual result, impact, test owner and verification owner. Separate product faults, incorrect tests, missing evidence, unsupported environments and owner decisions. Prioritise wrong value, time, identity, cross-site disclosure, data loss or false readiness over cosmetic or speculative changes. A failing test based on an incorrect expectation needs an oracle review first.

## Small remediation PRs

1. An independent reproducer freezes the smallest synthetic failing example. Record the original failing assertion on the unchanged parent. If only evidence is missing, document the gap and demonstrate a meaningful mutation.
2. Before implementation fill the [PR template](../../.github/pull_request_template.md) on the authorised fork. Name one root cause, base and dependency, pinned source lines, observable change, exact permissible paths, numbered acceptance cases, test names, exclusions, rollback and owner decisions. Never combine feature edits with workflow edits.
3. The implementer receives that scope. Add a focused regression and the smallest fix. Preserve the standard HA SensorEntity API, canonical precision, identifiers and existing assertions. List every assertion delta and why. No skip, weakened bound or self-approved exception. Include migration, changelog, version, CARD_VERSION and README when applicable.
4. A different verifier repeats parent failure, corrected pass, mutation failure and restored pass. Inspect neighbouring signals and all affected modes. Attach exact head evidence and compare diff to scope. Reject unrelated changes. Keep unresolved items unticked.
5. Batch related verification before pushing. The existing fork runs full CI even for draft PRs after preflight. Use targeted disposable checks while developing. An edited description runs PR policy separately. Never bypass required checks to reduce cost.

## Integrated candidate

Reconcile Q01 before planning merges. Rebuild the combined tree, compare against the intended manifest, then run trusted Validate, all current stock profiles with no unapproved mismatches, HACS, hassfest, dependency review, strict typing, coverage and all CodeQL languages with no new alerts. Check current review comments and exact emitted check names. Recompute manual source scopes. Do not transfer PR evidence to a new main commit.

Exercise install, upgrade from the supported predecessor, reload, removal and rollback in disposable HA using the actual package. Check package paths, version, card assets, data preservation and recovery from a failed upgrade using a synthetic snapshot. Preserve the previous package and compatible snapshot together. Escalate irreversible migrations.

Keep the separate specialist security review as a handoff before upstream submission. Prepare small upstream contributions with their own tests, compatibility notes and rationale. Keep fork-only planning and governance separate. Do not submit, tag, publish or merge on the strength of this document. Release evidence requires the exact trusted main SHA, approved exceptions and completed readiness checks. A successful inventory check is insufficient.
