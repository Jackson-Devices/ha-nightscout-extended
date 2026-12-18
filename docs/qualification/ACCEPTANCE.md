# Acceptance and landing on this repository

The required `pr-policy` job and the new `acceptance-v2` job both fail when the evidence is incomplete. See [issue 21](https://github.com/Jackson-Devices/ha-nightscout-extended/issues/21). The [v1 rule](MERGE-POLICY.md) remains mandatory. A successful Validate run alone does not establish eligibility. A local report never establishes landing.

## Operator

The [additive rule](../../.github/rulesets/acceptance-v2.json) requires one current independent approval, approval after the last push, resolved conversations, strict updating and the new status from GitHub Actions on the same targets. Retain both prior rules. Check the live fields and covered refs before crediting the installation. A committed JSON file or a passing fixture is insufficient.

The verifier checkout in both workflows is pinned to [b8c9b76b3f7c](https://github.com/Jackson-Devices/ha-nightscout-extended/tree/b8c9b76b3f7c43c479a1cbf1de657bc3d4ba463e). Changes to its source in a feature PR do not replace the executed verifier. Protect the workflow entry points through GitHub review. Reject an unreviewed pin rotation, a change to the required job names or a substitute job. The repository rules identify the Actions app and context. They cannot establish which person controls an account or infer the quality of a human review.

## Ready

1. Open a draft against a covered target with a current base. Use separate tooling and product checkouts where required by [the audit packet](README.md). No agent may approve itself, lower required checks or publish a release.
2. Start with the two specification files only, under `acceptance/pr-N/` using the actual PR number. Reserve the PR number with a draft if necessary. See the [contract](../../acceptance/pr-20/contract.json) and [oracle](../../acceptance/pr-20/oracle.py). Do not copy their product assumptions. Include both files in the complete expected path list. Use exact paths including both sides of moves. Specify rollback, assertion changes, one independently sourced oracle per AC, exact stock commit and image, target, base and all 14 universal rules with their AC mappings. Each product oracle needs a link to a pinned stock line. No new parity exceptions are accepted through this gate.
3. For every AC, use a unique sequential ID, explicit input domains and one uniquely named test for every combination. A case has `test`, `inputs` and a typed scalar or null `expected`. Include equality, transitions, missing inputs, applicable modes, failures and recovery. Use separate ACs for distinct partitions. Up to 12 axes and 10,000 combinations per AC. Larger spaces require a reviewed decomposition. A reviewer must challenge omitted axes and irrelevant tests. The verifier exhausts declared domains and cannot discover unstated requirements.
4. Independently inspect the specification and oracle. To freeze them, submit a GitHub **Comment review** with exactly `READY-v2 HASH`, using the printed contract hash from the case job. An issue comment is insufficient. Use a different authorised user account from the PR author. The review commit must contain just the two specification files relative to base, remain an ancestor and have identical specification files at final verification. For the 15 pre-existing PRs only, independent review of the complete exact head is also permitted to requalify historical work. This cannot reconstruct a prior review. A later change invalidates that form of review.
5. Implement within scope. New scope or expectations require a freshly reviewed contract. An incomplete draft should be red. Reconcile changes to the base before re-running. Never merge blindly down a stack.

## Mandatory existing work

The [frozen minimum combinations](../../.github/scripts/acceptance_minima.json) come from the five blocking reviews and the nine later PR descriptions. The verifier reads the pinned copy. They set the minimum inputs to test. They do not certify the answers. Read the linked source for the full requirement including original objections. For each PR, keep each numbered AC in order. Start the claim with its recorded requirement and include every named axis and typed value. Extend axes and add ACs as necessary. Freeze the complete expected results and executable tests before crediting work.

| Source | Obligations | Minimum combinations |
| --- | ---: | ---: |
| [#2](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/2#pullrequestreview-6014744698) | 6 | 38 |
| [#3](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/3#pullrequestreview-6014582292) | 8 | 346 |
| [#4](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/4#pullrequestreview-6014737626) | 5 | 96 |
| [#5](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/5#pullrequestreview-6014591881) | 9 | 114 |
| [#7](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/7#pullrequestreview-6014721967) | 7 | 67 |
| [#11](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/11) | 4 | 27 |
| [#12](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/12) | 3 | 22 |
| [#13](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/13) | 3 | 26 |
| [#14](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/14) | 3 | 26 |
| [#15](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/15) | 3 | 60 |
| [#16](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/16) | 5 | 74 |
| [#17](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/17) | 8 | 67 |
| [#18](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/18) | 5 | 33 |
| [#19](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/19) | 5 | 85 |
| **Total** | **74** | **1,081** |

The input labels identify fixtures. For example, a string representing a numeric JSON field must be instantiated with its intended wire type. The calendar overlap AC alone requires 8 starts × 9 durations. The fourth threshold profile is the original review's BG_LOW=0 case. It needs actual evidence in addition to the normal three site profiles. The two independent host labels in #17 require distinct observed runs. Substituting two labels on one host is insufficient. Keep #16's original 23-file scope separate from later policy changes.

For #4 and #5, the owner must decide the unresolved rule in a PR comment before implementation. The recorded default uses stock retention and the stock calendar margin. The verifier requires an owner comment exactly matching `OWNER-v2 HASH DECISION` using the contract hash and the pinned decision text. A different decision requires separate governance review and a new verifier revision. A shared author login alone cannot approve promotion.

A replacement PR must retain the applicable source obligations. The frozen number lookup applies to the original PR numbers. Reviewers must check replacement provenance and refuse a reduced contract. A conflicted old branch may need a separately reviewed replacement before it can run current CI. The original holds stay in place.

## Observations

Run tests only on a disposable host without credentials or private data. A temporary directory alone is not a sandbox. The read-only case job extracts a fresh archive three times, executes the reviewed Python oracle with isolated imports and JSON on stdin, and collects JSON from stdout. The oracle receives an array of test IDs and input objects. Return one object per measurement with keys `test`, `inputs`, `status` (exactly `executed`) and `actual`. Measure the implementation. Do not read expected values to manufacture results. Candidate code can misreport observations, so independent source review and reproduction remain essential.

The original and restored results must match every frozen expected value with identical digests. A unique one-site replacement in the declared implementation path must make the nominated test fail. An exception, a missing result, a duplicate or a skipped test cannot serve as mutation evidence. The runner never executes a command from the contract. Keep synthetic data small. The hosted oracle gets a 120 second timeout per pass and uses the pinned preflight Python dependencies.

## Done

1. Obtain a complete successful Validate run for the current head and base. Re-run the full suite after an incomplete attempt. Inspect the current product profile results and CodeQL. Compare every test and assertion change, negative control and exception decision with the frozen requirements. Independently repeat consequential behaviour. Reject unsupported claims.
2. Only after verification, render the exact description locally from a clean head checkout using the pinned verifier. The command prints Markdown with ticked items. Review its truth before posting. Keep the draft unticked while incomplete.

```sh
python3 -I .github/scripts/acceptance_v2.py render PR_NUMBER VALIDATE_RUN_ID "A specific summary of the verified change"
```

3. Apply the accurate description to trigger PR policy. The review job compares the current run and attempt, base, head, tested tree, PR text, contract digest and observation digest. It prints the digest to be reviewed before checking approvals. Inspect the evidence independently. An authorised reviewer other than the author must submit an **Approve review** with the exact body `DONE-v2 HASH` after the readiness review. The live rule additionally requires approval after the last push. Any relevant change invalidates prior evidence. Do not rely on a stale green badge.
4. Verify the required checks, review record and unresolved threads on GitHub. Never confuse a draft, HOLD or ELIGIBLE with a merge. The post-merge `Verify landing` workflow checks the recorded destination, resulting tree, ancestry and retained scoped content. A merge into a staging branch establishes nothing about main. Re-check after subsequent changes or reverts in a current full clone with read-only GitHub access.

```sh
GITHUB_REPOSITORY=Jackson-Devices/ha-nightscout-extended GITHUB_REPOSITORY_ID=1466675277 PR_NUMBER=N python3 -I .github/scripts/acceptance_v2.py landing
```

A landing report is point-in-time. No release is authorised here. Keep Q01–Q15 evidence and the trusted main release gate separate.
