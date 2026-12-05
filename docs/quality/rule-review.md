# PR 15 quality review

The starting inventory at [9390f9a](https://github.com/Jackson-Devices/ha-nightscout-extended/commit/9390f9ac6c9f787b5cc2ef5dd08cc1b8c78b9ad6) had 14 open rules and 34 manual rules. Each decision below applies to the named rule and the source in the checkout under review. The release checker keeps unsigned decisions pending.

## The 14 previously open rules

| Rule | Fork change or evidence | Remaining decision |
|---|---|---|
| `common-modules` | Both entity platforms instantiate classes using the same [coordinator entity base](../../custom_components/nightscout_extended/entity.py). The registry and platform tests check entity and device identity. | Executable verifier and [regression controls](../../tools/quality/test_ha_rules.py). |
| `parallel-updates` | Both read-only coordinator platforms declare their concurrency policy. A native [calendar service test](../../tests_ha/test_platform_quality.py) overlaps two different event windows with a coordinator update. | Executable verifier checks every forwarded platform. |
| `docs-removal-instructions` | [Removal instructions](../../README.md#removing-the-integration) distinguish entry removal, local data, HACS and manual uninstall. | Follow the path for one site on a disposable multi-site installation. Confirm which data and dashboard resources remain. |
| `docs-configuration-parameters` | [Configuration options](../../README.md#configuration-options) document all eight settings. | Compare the labels, defaults, ranges, advanced controls and units with the installed form. |
| `docs-supported-devices` | [Supported sites and devices](../../README.md#supported-sites-and-devices) names the tested server and the data each feature requires. | Confirm a reader can distinguish server compatibility from compatibility with an individual pump, sensor or uploader. |
| `docs-troubleshooting` | [Troubleshooting](../../README.md#troubleshooting) traces setup, feature and data symptoms to actions. | Walk through a denied read and a missing plugin. Check that the steps identify the problem without requesting sensitive data. |
| `exception-translations` | [Exception tests](../../tests_ha/test_translated_errors.py) exercise HA's translation keys. [Lifecycle tests](../../tests_ha/test_lifecycle_contracts.py) distinguish invalid input from a storage failure. The two English catalogs now retain all five Repairs messages. | Inspect representative action, calendar, auth and retry text in HA. Confirm the displayed language is actionable and excludes transport or clinical details. |
| `docs-conditions` | [Integration-specific conditions](open-applicability.md#docs-conditions) | **Exempt.** The [fork owner approved](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/15#issuecomment-7438900133) Home Assistant’s exception for an integration that provides no conditions. |
| `discovery` | [Stock service discovery evidence](open-applicability.md#discovery) | Owner decides whether the supported user-hosted site has a discoverable protocol or qualifies for the published exception. |
| `discovery-update-info` | [Address-update evidence](open-applicability.md#discovery-update-info) | Owner decides whether lack of a discovery signal qualifies for this separate exception. |
| `dynamic-devices` | [Device membership evidence](open-applicability.md#dynamic-devices) | Owner confirms whether each entry's one service device satisfies the fixed-device exception. |
| `stale-devices` | [Device removal evidence](open-applicability.md#stale-devices) | Owner confirms whether service-device removal with the config entry satisfies this rule's exception. |
| `brands` | [Bundled assets and official registry lookup](open-applicability.md#brands) | **Open.** The fork can accept bundled branding. Official Core credit requires registry assets for the exact domain. The rule has no exemption. |
| `reconfiguration-flow` | [Credential change](../../README.md#change-the-access-token-or-site-address) validates against the saved site. [Flow tests](../../tests_ha/test_reconfigure_quality.py) check identity, retries and reload. | **Open for host relocation.** The configured URL identifies the site. The review needs an authoritative way to prove a new address belongs to the same site before carrying its history and automations across. A different URL currently needs its own entry. |

## The 34 baseline manual decisions

Each rule has a source-linked entry with observed behavior, named tests where relevant, remaining gaps and a specific question. The decision packets distinguish missing implementation, missing evidence and choices under the published exceptions.

| Rules | Review packet |
|---|---|
| 13 Bronze | [Polling, installation and setup, dependencies, entity identity and naming, actions and triggers](review-bronze.md) |
| 7 Silver | [Action failures, unload, setup parameters, availability, ownership, logging and reauthentication](review-silver.md#silver) |
| 13 Gold | [Devices, diagnostics, documentation, entity metadata and translations, and Repairs](review-gold.md) |
| 1 Platinum | [The Nightscout client's async network path and executor boundaries](review-silver.md#async-dependency) |

## Recording a decision

Use a protected review on the fork. Several decisions can share one review when the reviewer identifies each rule and its rationale individually. On the candidate checkout, run `python tools/quality/check_ha_rules.py --review-scope RULE` for the source-bound decision record. For an applicable rule, record the reviewer's GitHub identity and protected review permalink. For a supported exemption, record the fork owner's decision, the published exception and its factual basis. If the evidence reveals a defect or a missing prerequisite, leave the rule pending and record what would resolve it. The [inventory and release procedure](README.md#quality-gates) describes the separate exact-commit checks at release.
