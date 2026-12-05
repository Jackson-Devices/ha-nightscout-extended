# Home Assistant quality and glucose accuracy

Use the fork's Validate workflow or run the same commands in a Linux checkout. Use the disposable stock Nightscout and MongoDB images in `tests_parity/stock.sh`. All fixtures are synthetic. CI uses Home Assistant 2026.10.4 via `pytest-homeassistant-custom-component`.

## Quality gates

The [PR 15 review packet](rule-review.md) records the disposition of all 14 previously open rules and links the evidence and remaining decision for each of the 34 original manual rules.

The [official Integration Quality Scale](https://contributors.home-assistant.io/core/quality-scale/rules/) is cumulative. The [inventory](ha-rules.json) records evidence and outstanding decisions for 20 Bronze, 10 Silver, 21 Gold and 3 Platinum rules. The snapshot identifies the source revision. Refresh it deliberately when adopting a new scale revision.

| Gate | What a pass establishes |
|---|---|
| Preflight | The inventory covers the pinned list, its checked source evidence resolves, checker controls pass, and expensive jobs depend on preflight. |
| Validate | Hassfest, HACS, project tests, stock comparisons and the configured code-quality jobs run against the candidate. The HA job measures every shipped Python module and exercises config flow branches. Strict mypy resolves the installed HA types. |
| Release readiness | The inventory has no unresolved applicable rules or unsupported exemptions. The tag also needs successful trusted Validate evidence for its exact commit. The read-only evidence job must succeed before the job with publishing permission can start. |

Run `python tools/quality/check_ha_rules.py --mode inventory` and then `--mode readiness` to see the difference between a valid inventory and completed evidence. Use the release command before tagging. In a Python 3.14 environment with `tests_ha/requirements.txt` and `tools/quality/requirements-ha-toolchain.txt` installed, run `python tools/quality/ha_toolchain.py coverage --enforce` and `python tools/quality/ha_toolchain.py typing --enforce`. The printed raw counts and missing branches identify the outstanding code. Official rules also require judgments about usability, documentation, applicability and ownership. Passing software checks cannot award an official HA rating.

The release job runs `python -B tools/quality/check_ha_rules.py --mode readiness --validate-sha "$commit"` on the clean tagged checkout. This credits the three measured rules only when GitHub supplies successful, complete Validate evidence for that same commit on the fork's main branch. A local readiness run without that evidence lists the measured rules as pending. For a manual rule, use `--review-scope RULE` to prepare the source digests for a protected pull request. The reviewer checks the linked decision and the applicability of the evidence.

## Which number is compared

| Layer | Independent expectation | Failure the comparison should catch |
|---|---|---|
| Stock API | Keep the stock glucose or forecast value in mg/dL paired with its measurement or prediction timestamp through reads. | Ingestion chooses a newer poll time, drops a fractional value or reinterprets the site display preference as the reading unit. |
| HA sensor | Retain canonical mg/dL and compare the converted number with the rational factor 18.016 at floating-point precision. Compare the public state with HA’s own serialization of that number. | Early rounding, sign loss, zero treated as absent, or a display-unit change altering stored history. |
| Card | Compare numeric text and boundary behavior with stock’s display functions and site settings. Use the native value when available. | Reusing the rounded text for a threshold or applying HA’s slightly different divisor to stock’s display. |
| Chart | Use the unit and timestamp belonging to each historical sample. Preserve fractional AR2 values until rendering. | A switch of units rescales yesterday’s graph, a missing reading becomes zero, or forecasts turn into whole mg/dL before HA publishes them. |

For example, 181.059 mg/dL becomes approximately 10.04990009 mmol/L in HA. Pinned Nightscout divides by 18.01559 and formats the same reading as **10.1**. Rounding the HA state to one decimal would produce **10.0**. In both cases the original value is 181.059 mg/dL. A third-party entity that only exposes a rounded state cannot supply the lost digits. Threshold decisions for the integration's own sensors can use the canonical value. See [Nightscout units](https://github.com/nightscout/cgm-remote-monitor/blob/9cd304f78a5c12401c9711cbd56d2a12eaca0632/lib/units.js), [Nightscout constants](https://github.com/nightscout/cgm-remote-monitor/blob/9cd304f78a5c12401c9711cbd56d2a12eaca0632/lib/constants.js) and [the HA converter](https://github.com/home-assistant/core/blob/2026.10.4/homeassistant/util/unit_conversion.py).

HA 2026.10.4 writes float states using 15 significant digits. It also serializes a timestamp-class sensor state at whole-second precision. The integration’s source timestamp attribute retains the fractional second and its native glucose attribute retains the original number. The tests compare each public field at the precision its interface promises. [HA float serialization](https://github.com/home-assistant/core/blob/2026.10.4/homeassistant/helpers/entity.py#L1069-L1083) · [HA timestamp serialization](https://github.com/home-assistant/core/blob/2026.10.4/homeassistant/components/sensor/__init__.py#L599-L614)

The battery also covers exact custom alarm edges, freshness around time limits, disabled alarms, sensor error codes and recovery, independent forecast expiry, quiet polls, late backfill and failure halfway through an update. Shape validation uses the pinned server's Swagger where published. Derived properties use stock responses and source. The historical integration remains a diagnostic comparison. Current deviations must satisfy the owner's [exception register](../../tests_parity/exceptions.json). The three stock profiles exercise default mg/dL, custom mg/dL and custom mmol/L settings. These checks qualify data handling and display for the pinned software and cases.
