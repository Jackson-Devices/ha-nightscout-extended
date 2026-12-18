# How to check a handback

The checker handles untrusted, synthetic results locally. Keep raw evidence and review records in a private task workspace outside both checkouts. Never commit handbacks, credentials, patient data or private paths. Run from the clean tooling checkout with Python 3.13 or 3.14.

## Coordinator

1. Record the tooling revision with `git rev-parse HEAD`. Give each worker that packet commit, one task, and the original product commit in [plan.json](plan.json). Provide the clean product checkout separately. Keep the review index under coordinator control. Never accept the worker's own review file.
2. Run `python3 -B -m tools.qualification.evidence` to check the graph. Expect 15 jobs, 49 cases, Q01–Q04 initially ready and no write scope. The pinned graph must agree with the written case headings, controls and deliverables. Change the checker and its negative tests in review if the programme changes.
3. Verify the product tree with `git -C "$product" rev-parse 'HEAD^{tree}'`. Derive the commit and tree yourself. An agent label or a hash typed into its environment description is insufficient.
4. Give workers only the evidence authorised for their roles. Keep neutral oracle authors in an isolated context. A different display name cannot prove independence.

## Worker

Copy [receipt.json](receipt.json) as `Qnn.json` in the private evidence workspace. Use the following field rules.

| Field | Requirement |
|---|---|
| task, candidate, product_tree, packet_commit | Exact assignment, product commit, product Git tree and tooling commit. The tool compares them with the two clean checkouts. |
| worker and environment | Give a non-secret worker reference, version strings, profile, clock and seed. For static reviews describe the static input and use a meaningful non-random seed description. |
| dependencies | One lowercase SHA-256 of each prerequisite receipt's exact bytes, in the order of the task's `after` list. No prefix, omissions or extras. |
| results | Copy one object per case, exactly once in plan order. Use strings. For PASS, FAIL and GAP include expected, authority, command, observed and evidence. A GAP also explains the missing proof. A PASS must have no gap. |
| unexecuted | List exactly the BLOCKED case IDs. Record a specific reason in each blocked row's gap. A partly observed case with outstanding combinations is a GAP. |
| control | PASS or FAIL requires change, baseline, intended failure and restored observations. A passing control cannot have a gap. GAP or BLOCKED requires an explanation in control.gap. |
| independent_review | Leave pending. Record findings and the next action for the human or independent reviewer. |

For a private artifact use `sha256:` plus 64 lowercase hex digits. Store its exact non-empty file contents at `$receipts/evidence/<64 hex digits>`. The verifier hashes the contents. A missing, empty, substituted or symlinked artifact fails. A result may instead reference a permanent URL under this fork for a full commit, a blob at a full commit, an Actions run attempt or job. Branches, short SHAs, query strings, local paths and arbitrary URLs fail. A link's syntax is checked offline. The reviewer must open it, confirm relevance, confirm the tested revision and inspect the actual result. A digest cannot prove that an assertion or observation is true.

## Independent handback and review

```bash
# Set product and receipts to absolute private paths. Run from the tooling root.
python3 -B -m tools.qualification.evidence --task Q01 --product "$product" --receipts "$receipts"
```

The return gives the exact file digest, case outcomes, control outcome and pending review. Exit zero means a **well-formed report**. A valid report may describe a reproducible failure. Never use this exit status to claim the product passed or publish a release.

After independent reproduction and checking the actual deliverable, the coordinator records the review separately. For a dependent check such as Q05 the private review index has this shape. Replace the placeholders.

```json
{
  "Q01": {
    "sha256": "digest returned for the reviewed Q01.json",
    "reviewer": "separate reviewer reference",
    "usable": true
  }
}
```

`usable` means this reviewed report supplies the inputs a downstream task needs. A valid defect finding can be useful. Keep it false while evidence is insufficient. A separate reviewer reference and coordinator control are required. This file is a trust input. The program cannot authenticate a person, a VM or authorship. Maintain its access control and review history independently.

```bash
python3 -B -m tools.qualification.evidence --task Q05 --product "$product" \
  --receipts "$receipts" --reviews "$review_index"
```

The checker visits the entire prerequisite graph, recomputes receipt digests and checks each reviewed dependency. For Q10, changing Q01 also invalidates Q05 until it is checked against the updated Q01. The top-level result always awaits its own independent review. No evidence command is executed and no URL is fetched.

## Recovery and boundaries

Persist ledger changes with one authorised coordinator. Saving uses a temporary file in the same directory followed by replacement. A failed replacement preserves the previous receipt of assignment. Reconcile task status with the actual execution host before retrying. This is **single-writer** recovery. It does not provide distributed locking, automatic dispatch, worker authentication, a privacy scanner or proof that an uploaded result came from a particular model.

Preflight runs offline controls on the actual plan and synthetic reports. The full qualification job requires those controls to execute. No private report is uploaded by CI. A green tooling PR does not mark the 49 audit cases as completed.
