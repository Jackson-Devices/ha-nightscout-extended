# Main calendar no-overlap comparison (AC-5.9)

This is a separate historical reference from the upstream fork-point comparator.
The reviewed `main` source is `f0e1f7bda4abdb8e333de0375c97d5e7ce49af5f`.
It is pinned; never resolve a mutable `main` ref when producing a receipt. A
future baseline change needs explicit review and a new pinned reference.

GitHub Actions checks out the reference at `.parity-main`. For any local runner,
including Codex, Cursor or a manual shell, prepare a clean separate checkout:

```sh
git worktree add --detach ../nightscout-calendar-main f0e1f7bda4abdb8e333de0375c97d5e7ce49af5f
export PARITY_MAIN_ROOT="$(cd ../nightscout-calendar-main && pwd)"
```

The baseline probe refuses a different commit, tracked edits, nonignored
untracked files or an import from the candidate. The test uses a disposable
stock site on `127.0.0.1:1337` only; do not point it at a real Nightscout
deployment. With the existing parity Python environment and stock profile
already running, execute:

```sh
python -m pytest tests_parity/test_treatment_calendar_range.py::test_calendar_no_overlap_matches_pinned_main -c tests_parity/pytest.ini -v
```

Repeat on all three stock profiles as part of normal Validate. The comparison
seeds exactly four synthetic rows in an otherwise empty range, asserts exactly
three expected IDs (the end boundary is excluded), runs the real installed
calendar implementation at each revision with the same stock store, compares
the events and checks the store has not changed. It never permits a cached-poll
fallback, a skipped or absent gate result, or synthetic event output from main.
