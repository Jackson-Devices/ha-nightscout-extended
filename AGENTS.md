# Agent Operating Contract

This repository processes **medical glucose data**. Accuracy and strict 1:1 parity with pinned stock Nightscout take precedence over speed. Every AI agent and human contributor must follow [`CONTRIBUTING.md`](CONTRIBUTING.md) and these hard rules.

## Pinned Nightscout Reference (U-3)
- **Commit:** `9cd304f78a5c12401c9711cbd56d2a12eaca0632` (stock Nightscout `15.0.6`)
- **Stock image digest:** `sha256:868f024f0aaf746aa9c6f639b4add7a78b07bcf4382f9955c5af61d413cad989` (from `tests_parity/stock.sh`)
- **Never** invent or copy dummy SHAs/digests from unit tests. **Never** change behaviour because of Swagger schemas or "what seems nicer" without an owner-approved exception in `tests_parity/exceptions.json`.

## Mandatory Local Verification (Before Pushing)
1. **Run the single-command preflight:**
   ```bash
   uv run --no-project --with-requirements .github/scripts/requirements-preflight.txt \
     python tools/quality/preflight_local.py --pr-body /tmp/pr-body.md --base origin/main --draft
   ```
   Do **not** run `python3 .github/scripts/check_pr_policy.py` bare — without `--local` or `EVENT_NAME=pull_request`, it exits 0 without checking anything.
2. **Run strict HA typing & branch coverage in a Python 3.14 venv** (includes `habluetooth==9.0.0`):
   ```bash
   uv venv --python 3.14 /tmp/ha-venv
   uv pip install --python /tmp/ha-venv/bin/python \
     -r tests_ha/requirements.txt -r tools/quality/requirements-ha-toolchain.txt -r tests_parity/requirements.txt
   /tmp/ha-venv/bin/python tools/quality/ha_toolchain.py typing --enforce
   /tmp/ha-venv/bin/python tools/quality/ha_toolchain.py coverage --enforce
   /tmp/ha-venv/bin/python -m pytest --disable-plugin-autoload --noconftest -c /dev/null -q tests_parity/test_stock_contract.py
   ```
3. **Standalone API tests inside the HA venv require `--disable-plugin-autoload`:**
   ```bash
   /tmp/ha-venv/bin/pytest --disable-plugin-autoload -q tests
   ```
   Running `pytest tests` without `--disable-plugin-autoload` triggers `pytest-asyncio` `configure_event_loop` errors — do **not** "fix" `tests/` or `pytest.ini` for that.
4. **Verify live GitHub ruleset parity when touching governance:**
   ```bash
   uv run --no-project --with-requirements .github/scripts/requirements-preflight.txt \
     python .github/scripts/merge_policy.py live-rulesets
   ```
5. Remove `/tmp/ha-venv` and any scratch files before finishing.

## Mandatory Draft-First PR Workflow (U-9)
`Validate` runs three Docker stock Nightscout profiles (~28 minutes). `pr-policy` runs in ~45 seconds and enforces real head-SHA CI evidence on **Ready** PRs:
1. Open the PR as **Draft** (`gh pr create --draft ...`) with filled-in template sections (`U-3`, `DoR-2`, `U-7`, `AC-1..N`, `U-1..U-14`, `U-6`, `U-8`).
2. Wait for `Validate` (and GHAS `CodeQL`) to complete **green** on `HEAD_SHA`. **Do NOT push dummy commits** — every push cancels the running 28-minute `Validate` job!
3. Update the PR description with the exact `HEAD_SHA` and real completed `https://github.com/Jackson-Devices/ha-nightscout-extended/actions/runs/<id>` links on every `AC-N`, `U-4`, `U-5`, and `## Verification at head`. Never write `"verified locally"` or `"Pending"` on a Ready PR.
4. Run `gh pr ready <number>` and wait for the ~45s `pr-policy` check (which verifies cited runs via the GitHub Actions API) to turn green.
5. Hand the PR to the repository owner for Admin review and merge.

## Hard Prohibitions (Shared GitHub Account)
Because agents operate under the owner's GitHub account:
- **Never** merge a PR (`gh pr merge`, `--admin`, or otherwise) or push directly to `main`.
- **Never** post `"Resolved blocking review ..."` / `"Resolved blocking comment ..."` or resolve review threads.
- **Never** edit `tests_parity/exceptions.json` without an owner-authored PR/issue comment permalink.
- **Never** mix `custom_components/` changes with governance/CI files (`.github/**`, `CONTRIBUTING.md`, `SECURITY.md`, `AGENTS.md`, `ruff.toml`, or `tools/quality/{check_ha_rules.py,test_ha_rules.py,ha_toolchain.py,preflight_local.py,coverage.ini,mypy.ini,requirements-ha-toolchain.txt}`). Note: `tools/quality/required_cases.py` **may** be expanded in product PRs (additions only).
- **Never** add `# type: ignore`, `# noqa`, `# pragma: no cover/branch`, JS `@ts-ignore`/`eslint-disable`, test skips/xfails/todos, empty tests, or remove entries from `tools/quality/required_cases.py`.
- **Never** delete remote branches or close issues without explicit owner approval.
