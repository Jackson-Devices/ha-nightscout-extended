# Worker and reviewer protocol

## Scope and independence

Use the [contribution rules](../../CONTRIBUTING.md), especially U-1 through U-14. Read the packet from the documentation commit. Test the product at **27e251a1761b8e919d0adababf63ab2307ef21c7** in a separate disposable checkout. Record both SHAs. If the product checkout differs, fetch the exact commit or report the missing ref. Do not substitute current main. No local project files, personal accounts, live endpoints or chat history are required.

Audits have no tracked write scope. Run temporary probes in isolated scratch copies only. Use synthetic data and disposable stock servers. Do not post personal data, tokens, response dumps, local paths or security-sensitive details. Follow [the security policy](../../SECURITY.md) privately for sensitive concerns. Do not push, approve, alter settings, submit upstream or deploy during an audit.

For an independent oracle, give a fresh author only the pinned public stock source, HA source, scenario inputs and question. Withhold the product, existing expectations and suspected answer. Freeze the proposed table and its digest before comparison. Describe what isolation was actually achieved. A reviewer who has seen product code may independently reproduce results but cannot claim blind authorship. Handwritten answers copied from product code are not an oracle.

## Reproducible baseline

- [Stock Nightscout 15.0.6](https://github.com/nightscout/cgm-remote-monitor/tree/9cd304f78a5c12401c9711cbd56d2a12eaca0632) at `9cd304f78a5c12401c9711cbd56d2a12eaca0632`, image `sha256:868f024f0aaf746aa9c6f639b4add7a78b07bcf4382f9955c5af61d413cad989`. Use the MongoDB pin in [stock.sh](../../tests_parity/stock.sh). Other versions belong in a separate exploratory result set.
- Test the current product against stock. Legacy upstream `a8acabe41d6380f6647f9863c37bc9d776ffc9cc` is informational. Never use legacy output as expected truth. Cite native file, line and SHA or stock response digest. Check [approved divergences](../../tests_parity/exceptions.json) and their owner links. Swagger describes shapes and may differ from runtime.
- Use a fixed UTC clock shared by the server fixture, client and renderer. Record seed, zone, profile, read mode, settings, package versions and precise command. Reset between profiles. No production calls. Follow [Validate](../../.github/workflows/validate.yml) for environments and [Parity](../../.github/workflows/parity.yml) for site setup, cleanup, reports and exit propagation.

## Focused commands

Run relevant commands from the product root in Linux. Use an isolated Python 3.14 environment for HA with tests_ha/requirements.txt and tools/quality/requirements-ha-toolchain.txt installed. Use Node 24 for card checks. Narrow pytest to files or node IDs from the packet before expanding. A missing dependency is a blocker for that observation.

```sh
git rev-parse HEAD
git status --porcelain
uv run --python 3.13 --with-requirements tests/requirements.txt pytest tests -q
python -m pytest tests_ha/test_glucose_alarm.py -q
node --test tests_js/*.test.mjs
python -B tools/quality/check_ha_rules.py --mode inventory
python -B tools/quality/check_ha_rules.py --mode readiness
python tools/quality/ha_toolchain.py coverage --enforce
python tools/quality/ha_toolchain.py typing --enforce
```

Readiness may legitimately report outstanding evidence. Do not mask its exit code. Live current parity must use PARITY_SUBJECT=current and PARITY_REQUIRE_V3=1 for all three profiles. Use the workflow's exact pytest selection. The offline stock-contract tests run separately in preflight. Count skips, errors, cancellations, missing reports and assertions as distinct outcomes.

## Return format

Follow [the receipt and review contract](EVIDENCE.md). Copy [receipt.json](receipt.json) outside both checkouts. Bind the packet commit and the separate product Git tree. Replace placeholders. Include exactly one result per case in [plan.json](plan.json), with subcase tables linked. Use PASS for complete evidence, FAIL for a reproducible contradiction, GAP for missing proof or undefined policy, BLOCKED for a specific environment or input dependency. Provide expected behaviour, independent authority, observation, reproduction command, artifact or source permalink, and smallest next action. Do not use a blanket PASS across untested combinations.

Run the negative control on a disposable copy only. Show baseline success, intended assertion failure with the single change and restored success. A crash or missing import earns no credit. If the baseline is already failing, preserve the minimal case and explain which control cannot run. Distinguish a surviving mutant from an equivalent transformation. Discard the altered copy.

Reviewer checks candidate identity, unique complete case IDs, actual native source and unit, result counts, no hidden skip, no secret material and no scope drift. Reproduce every consequential failure and at least one boundary pass independently. Report disagreements to the coordinator with both traces. A verified report can contain failures. Only a later verified correction closes a finding.
