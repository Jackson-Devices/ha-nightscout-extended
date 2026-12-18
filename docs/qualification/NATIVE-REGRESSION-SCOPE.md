# Native regression scope staging proposal (not the installed verifier)

## Problem reproduced on #27/#28
The v2 verifier pinned at b8c9b76b3f7c43c479a1cbf1de657bc3d4ba463e prohibits any product PR changing tests_parity/. The existing product produces 17 failures in the 99-case ECMAScript whitespace matrix (hosted #27 Validate run 50312435963). Red-first tests cannot be landed separately with mandatory green checks, and a product-only change cannot carry the native parity tests. The integrated #28 rehearsal also includes foreign acceptance/pr-20 files and governance/runner changes; it cannot be landed as one product PR. No bypass or status substitution is acceptable.

## Proposed narrow changes and acceptance criteria
- AC1: product + new, regular, flat tests_parity/test_*.py module can be eligible only when the exact module path and SHA256 are in native_regressions in the independently frozen contract. Existing contracts without this optional register remain valid when no native module changes.
- AC2: missing, extra, malformed and stale digest entries reject; existing files, deletions, nested paths, symlinks, executable modules, fixture/runtime/exception changes reject.
- AC3: all existing scope, release metadata, foreign contract, test-exclusion, approval, current checks and red/restored mutation requirements remain mandatory. Workflow and gate changes still cannot ship in a product PR.
- AC4: no self-installation: this candidate is governance-only and does not rotate the verifier pin or change live rules. Run all governance tests and have the independent reviewer reproduce negative controls before a separate reviewed pin rotation.
- AC5 (follow-on, not implemented here): independently reviewed, exact assertion correction of already false expectations must have a separate structured register. Preserve actual expression, equality operator, all non-corrected literal values, test name and test count. Do not permit arbitrary removal or weakening. For the existing direction spelling mismatch, prove old and corrected strings against the pinned stock HTTP response; require old product red and fixed product green. Keep other assertion changes blocked.
- AC6 (follow-on, not implemented here): enable a contract-bound extra JUnit inventory, unioned with immutable mandatory inventory, without allowing product changes to tools/quality or workflow entry points. Reject empty/duplicate names, omissions, failures, skips, wrong profile, stale report and missing artifact. Test exact baseline, mutated and restored report identity per profile.

## Landing order
1. Complete and independently review #20. This branch is a proposal, not an installed gate. Review and land the policy-only scope/inventory/fixture changes under the old pinned verifier, then review a separate pin rotation. Do not combine these with feature code.
2. Preserve #27 as red diagnostic (never merge) and #28 as integration rehearsal (never merge as-is). Record native and HA assertion-level failures from #27. Use actual pinned stock results as evidence.
3. Once the approved base contains the new governance, create a draft product PR against that covered base. Freeze its actual contract and oracle before implementation; independently obtain READY. Each required case must be observed; product hash review occurs only after release version and card metadata are final. No reuse of prior head-bound approval.
4. Reapply the minimal product diff and separately frozen regression modules. Existing false assertion repair requires AC5. Re-run three stock profiles, exact JUnit inventory, HA and card, mutation controls and aggregate; require independently authored DONE, no bypass. Do not promote #27 or #28.

## Verification
Local: python -m unittest discover -s .github/scripts -p "test_*.py" (85 tests passed). The current draft is partial; AC5/AC6 are deliberately fail-closed, not claimed implemented. The installed pin is unchanged.
