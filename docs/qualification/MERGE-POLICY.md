# Merge eligibility for this repository

This applies only to [Jackson-Devices/ha-nightscout-extended](https://github.com/Jackson-Devices/ha-nightscout-extended), repository ID 1466675277. A passing historical run only describes that historical test. Keep every existing PR in draft until the criteria below hold. No exception for the PR that implements the criteria.

## Additional acceptance conditions

Use [the v2 procedure](ACCEPTANCE.md) alongside this baseline. The independent approval rule adds a formal reviewer requirement on top of v1. Existing comments remain binding. Verify both rules separately.

## Operator action

The [v1 ruleset](../../.github/rulesets/merge-policy-v1.json) is an additive repository rule. Committing the file does not install it. Keep [protect main](https://github.com/Jackson-Devices/ha-nightscout-extended/rules/27893242) intact. Only a repository administrator should install this rule. Do not give an agent or Actions an administration token.

From a reviewed checkout containing this file, use GitHub CLI already authenticated to github.com. Inspect the first response for an existing rule named **Require current validation v1**. If one exists, compare it and stop before creating a duplicate. If absent, run the POST once. Use the returned numeric ID in the last GET.

```sh
gh api --hostname github.com repos/Jackson-Devices/ha-nightscout-extended/rulesets --jq '.[] | [.id,.name,.enforcement]'
gh api --hostname github.com --method POST repos/Jackson-Devices/ha-nightscout-extended/rulesets --input .github/rulesets/merge-policy-v1.json --jq '[.id,.name,.enforcement]'
gh api --hostname github.com repos/Jackson-Devices/ha-nightscout-extended/rulesets/ID
```

Alternatively import the JSON under [Repository settings → Rules → Rulesets](https://github.com/Jackson-Devices/ha-nightscout-extended/settings/rules). Check every field below and explicitly enable Active before saving. Do not replace any other rule.

1. Confirm the source is this repository, target branch, active, no bypass actors or exclusions. Verify the default branch and all 12 named intermediate targets in the file. Compare current open bases with `gh pr list -R Jackson-Devices/ha-nightscout-extended --state open --limit 500 --json number,baseRefName,isDraft`. Cover any new target in the live rule and reviewed manifest before using it. Avoid a wildcard that prevents work on ordinary topic branches.
2. Require pull requests with all conversations resolved. The shared author account cannot approve its own work. Leave this baseline at zero and require one independent approval in the additive v2 rule. Independent review and the documented blocking review convention still apply.
3. Require branches up to date, checks enforced on creation, all 18 contexts from GitHub Actions (app 15368), including `qualification`, `pr-policy` and `merge-policy-v1`. Retain the existing CodeQL high-or-higher and error thresholds. Verify that main's original protections are still active.
4. Inspect an old PR against main and a stacked PR. The new required context should be missing or failing until fresh evidence exists. Leave both in draft. Do not mark a PR ready merely to test the lock. Record the live rule ID, scope, and read-back on the policy PR. Draft status alone is reversible.
5. If installation or verification fails, keep the drafts closed to promotion. Fix the ruleset or forward-fix the workflow. Do not waive a check or give an emergency bypass to workers.

## Work order for the coordinator

| PRs at introduction | Decision | Next evidence |
| --- | --- | --- |
| #2, #3, #4, #5, #7 | Hold. Explicit blocking comment reviews | Resolve each finding or supersede in a separately reviewed PR. No automatic clearance |
| #11–#14 | Hold. Previous green is insufficient | Recreate with the current tooling on a current base and re-run the complete suite |
| #15 | Hold. Product under examination | Keep the Q01–Q15 product and packet identities separate. Complete and review the applicable qualification work |
| #16, #17 | Hold. Historical handoff and permissive receipt validation | Carry the stricter evidence contract and its controls forward. Old PASS claims require revalidation |
| #18, #19 | Hold. Earlier qualification jobs lack the new aggregate | Preserve the runner and receipt controls. Verify the combined change on its actual base |
| Policy PR | Hold pending installation, review and evidence | Verify the live rule separately from the job's successful execution |

Treat the policy PR as the top of the stack. Adding it to a protected intermediate target by reviewed PR can bring the current workflow to that target. A merge changes the next head or base. Recheck the actual diff, scope, ancestry, reviews and evidence at each step. A downstream PR must never be inferred safe from its child's result. Where a stack would fold unrelated work into an old PR, build a clean replacement from the proper base and carry forward only the relevant work plus current gates. Do not bypass the rule to push to an intermediate target. Close superseded PRs only by owner decision.

## What counts

- Validate tests the synthetic merge. The versioned gate checks its ordered base and head parents, compares live PR refs, repository IDs and SHAs, and checks all 12 dependency results and all 16 expanded jobs from the same run and attempt. It requires successful steps, allowing only the inapplicable half of dependency review to skip. A failed, skipped, cancelled, incomplete or stale attempt cannot qualify. Re-run **all jobs** after a transient failure. A partial rerun lacks its own complete evidence.
- The main-only release proof runs downstream and remains required for trusted release evidence. The PR policy is separate so a description or review edit need not repeat the native runs. It also checks the revision and fails when preflight fails. Job evidence does not attest to each individual assertion. Check case-level skips, parity reports, exceptions, receipt provenance and the requirements in [CONTRIBUTING](../../CONTRIBUTING.md) independently.
- A formal change request remains blocking until dismissed or followed by approval from that reviewer. For the shared account, a submitted **Comment** review by an owner, member or collaborator containing “treat it as changes requested” or “treat as changes requested” also blocks. Preserve the review. After verifying the fixes, the same reviewer can submit a fresh **Comment** review on the current head whose entire body is `Resolved blocking review #REVIEW_ID at FULL_HEAD_SHA`. Use the numeric review ID, not the PR number. New commits require reconfirmation. Resolve inline conversations separately. Ordinary issue comments do not count. A shared login cannot demonstrate independent human identity.
- For a new mandatory standard, change the versioned job name, checker, tests, release proof, ruleset and documentation together. Put affected PRs on hold first. Require the new context in GitHub before crediting any historical PR. An older run, a worker label and a hand-written status are insufficient. Review workflow changes independently because an author who can edit the workflow can also alter what a named Actions job does.

Run `python .github/scripts/check_workflow_gates.py`, `python .github/scripts/test_workflow_gates.py` and `python .github/scripts/test_merge_policy.py` in the [preflight environment](ENVIRONMENT.md). Then obtain a fresh hosted run. Never merge or publish from this runbook.
