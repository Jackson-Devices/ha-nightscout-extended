# Qualification

Read [docs/qualification/ENVIRONMENT.md](docs/qualification/ENVIRONMENT.md) and [docs/qualification/HARNESS.md](docs/qualification/HARNESS.md) before changing setup, receipts, or the parity harness. The packet and the product are the commits named there. Do not treat a branch name as a receipt identity. A comparison that used the wrong run or skipped a required check is not a pass.

Run `python3 -B -m tools.qualification.bootstrap --cache DIR --representative` from the tooling checkout. Supply a private cache outside the checkout. Use `--root PATH` for a separate target. Runner labels are optional metadata. Inventory alone does not establish runtime success. Run `python3 -B -m tools.qualification.gate` for the full tooling checks. Do not release, merge or publish from this runbook.

Before evaluating any PR for promotion, read [the current merge policy](docs/qualification/MERGE-POLICY.md). Check the live repository rules separately. Earlier successful runs cannot substitute for the current required checks.

Start new PRs with [the acceptance contract](docs/qualification/ACCEPTANCE.md). A worker must never approve its own work. Claim landing only after checking the actual destination. Hold incomplete work even when Validate passes.
