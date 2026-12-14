# Qualification

Read [docs/qualification/ENVIRONMENT.md](docs/qualification/ENVIRONMENT.md) and [docs/qualification/HARNESS.md](docs/qualification/HARNESS.md) before changing setup, receipts, or the parity harness. The packet and the product are the commits named there. Do not treat a branch name as a receipt identity. A comparison that used the wrong run or skipped a required check is not a pass.

`tools/qualification/cursor.sh` and `tools/qualification/codex.sh` call the same bootstrap. A missing capability stays missing. Do not release, merge, or publish from this runbook.
