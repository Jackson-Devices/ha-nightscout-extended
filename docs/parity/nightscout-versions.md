# Nightscout reference versions and their behaviour differences

The parity suite compares this integration with two stock Nightscout releases:

| Role | Version | Image (pinned by digest) | Released |
|---|---|---|---|
| **Gate**: latest stable | 15.0.9 | `nightscout/cgm-remote-monitor@sha256:28ec928271a293745724f934df2ed9f2cddaf66442de734c2780662171b611a2` | 2026-10-21 |
| **Trace**: much earlier | 14.2.6 | `nightscout/cgm-remote-monitor@sha256:3b5972cf3d0f42b86d41359acf564309bf8855a557ce212149c086509608612a` | 2023-01-13 |
| Previous gate, for comparison | 15.0.6 | `nightscout/cgm-remote-monitor@sha256:868f024f0aaf746aa9c6f639b4add7a78b07bcf4382f9955c5af61d413cad989` | 2026-03-03 |

`latest` on Docker Hub had the same digest as 15.0.9 when this was written.

Every row below comes from diffing `lib/`, `views/` and `static/css/` copied out of the three pinned images. Line numbers are for each version's own file. Run-time results on both servers are in the parity report for each CI run.

## Byte-identical in 14.2.6, 15.0.6 and 15.0.9

These functions have the same text in all three versions (compared by checksum of the function body):

| Behaviour | File | 14.2.6 | 15.0.6 | 15.0.9 |
|---|---|---|---|---|
| Current-reading text (`updateCurrentSGV`) | `lib/client/index.js` | :510 | :518 | :536 |
| Range class (`sgvToColoredRange`) | `lib/client/index.js` | :683 | :691 | :708 |
| When the range class applies (`adjustCurrentSGVClasses`) | `lib/client/index.js` | :495 | :503 | :521 |
| Unit scaling (`scaleBg`) | `lib/client/index.js` | same | same | same |
| Time Ago status (`lib/plugins/timeago.js`) | whole file | same | same | same |
| Simple alarms (`lib/plugins/simplealarms.js`) | whole file | same | same | same |
| mg/dL ⇄ mmol/L functions (`lib/units.js`) | whole file | same | same | same |
| Threshold sanity rules (`verifyThresholds`) | `lib/settings.js` | :298 | :300 | :309 |

The thresholds these functions read are site settings (`BG_HIGH`, `BG_TARGET_TOP`, `BG_TARGET_BOTTOM`, `BG_LOW`, or the Profile editor). Tests must take them as inputs and sweep them; no single site's values define the expected result.

## Behaviour that differs

| # | Behaviour | 14.2.6 | 15.0.6 | 15.0.9 | Effect, exactly |
|---|---|---|---|---|---|
| D-1 | mg/dL per mmol/L (`lib/constants.json:10`) | `18.018018018` | `18.01559` | `18.01559` | mmol text differs for 85 of the 5,001 readings 0.0–500.0 mg/dL in 0.1 steps. Six integers: 109 (6.0 vs 6.1), 309 (17.1 vs 17.2), 318, 327, 336, 345. Mmol thresholds 5.8, 6.3, 16.9, 17.4, 17.9, 18.4, 18.9, 28, 28.5, 29, 29.5, 30 convert to 1 mg/dL more on 14.2.6. Change text (mg/dL site shown in mmol/L): the card, which uses 18.01559, differs from 14.2.6 in 660 of the parity suite's 85,196 change-text cases and matches 15.0.9 in all; with 14.2.6's constant substituted it matches 14.2.6 in all 85,196. |
| D-2 | Threshold unit on an mmol site (`lib/settings.js`) | all four converted only if `bgHigh < 50` (:287) | same (:289) | each threshold converted on its own if `< 30` (:295–298) | On 15.0.9 a mix of mmol and mg/dL thresholds works. On 14.2.6 and 15.0.6, with `bgHigh` ≥ 50, mmol values such as `BG_LOW=3.5` are kept as 3.5 mg/dL. |
| D-3 | Insulin display rounding (`lib/sandbox.js`) | `Math.floor(insulin / 0.01) * 0.01` (:284) | same (:284) | `Math.floor(insulin * 100 + 1e-9) / 100` (:296) | 277 of the 3,001 amounts 0.00–30.00 U display 0.01 U low on 14.2.6 and 15.0.6, e.g. 0.29 U as `0.28`, 1.13 as `1.12`. The same change applies to the bolus-increment form (:281 / :293). |
| D-4 | Trend direction (`lib/plugins/direction.js`) | raw `sgv.direction` (:46) | raw (:46) | `normalizeDirection(sgv.direction)` (:48) | 15.0.9 maps case, spacing and aliases: `flat`→`Flat`, `up`→`SingleUp`, `slight up`→`FortyFiveUp`, etc. (`lib/direction-normalizer.js`). Unknown text stays as sent. |
| D-5 | Insulin age urgent level (`lib/plugins/insulinage.js`) | `age >= insulinInfo.urgent` (:95) | same (:95) | `age >= prefs.urgent` (:92) | `insulinInfo.urgent` is never set, so before 15.0.9 the urgent level is unreachable. |
| D-6 | Pump suspended warning (`lib/plugins/pump.js`) | reads `pump.warnOnSuspend` (:305) | same (:305) | reads `prefs.warnOnSuspend` (:294) | `PUMP_WARN_ON_SUSPEND` has no effect before 15.0.9. |
| D-7 | Sensor age with no sensor change found (`lib/plugins/sensorage.js`) | no display set | no display set | `'n/a '` (:136) | |
| D-8 | Bucketing readings for change and `bgnow` (`lib/plugins/bgnow.js:75–76`) | `_.takeRightWhile` (stops at the first older reading outside the buckets) | same | `.filter` (visits every reading) | Same result for readings in time order; differs only if an older reading falls inside a bucket after one that doesn't. Checked at run time by the parity suite on both servers. |
| D-9 | Temporary target units (`lib/data/ddata.js`) | never converted: the conversion is applied to a clone inside the `filter` callback (:268–292), and `filter` keeps the original | `units: 'mmol'` converts both values; without units, both are converted if either is `< 20` | as 15.0.6 (:455–485) | On 14.2.6 an mmol temporary target such as 5.5 stays 5.5 mg/dL. |
| D-10 | Write and query validation (`lib/api/entries/index.js`, `lib/api/treatments/index.js`) | | | batch writes limited to 10,000 documents; malformed queries answered with HTTP 400; delete status normalised | Read responses for valid queries are unchanged. |
| D-11 | Live-update permission (docs: setup variables, `AUTH_DEFAULT_ROLES`) | | | the websocket applies the read permission | Sites using the default `readable` role are not affected. |
| D-12 | Published v3 filter parameter (`lib/api3/swagger.yaml` `filterParams`) | `type: string` (:686–690) | same | `type: array` of strings, `style: spaceDelimited` (:608–615) | Documentation only: requests such as `date$gte=…` are served the same. The parity suite's contract checker deserialises each query value by the published style, so it checks 15.0.9 requests against 15.0.9's own schema. |
| D-13 | `GET /api/v2/properties` | builds a new sandbox for each request (`lib/api/properties.js:23–25`); no read permission checked | serves the sandbox from the last data load (`lib/api2/properties.js:25,39`); needs `api:entries:read` and `api:treatments:read` (:21–22) | as 15.0.6 (:44–45, :75); selection returns only top-level keys the sandbox has (:78–83) | Values on 15.x can be up to one data-load cycle older than on 14.2.6. A token without both read permissions is refused on 15.x and accepted on 14.2.6. `_pick` (14.2.6, 15.0.6) also accepts dotted paths such as `bgnow.last`; 15.0.9 does not. |
| D-14 | Deleted records (`isValid: false`, written by API v3 DELETE and by AndroidAPS) | returned by v1 reads and counted by the data loader | same | left out of v1 reads, the data loader and cache, and the websocket for entries, treatments, device status, food and profile (`lib/server/soft-deleted.js:34`; `treatments.js:289`, `entries.js:246`, `cache.js:141`) unless the `find` names `isValid` | **A deleted bolus or carb entry still counts in IOB and COB on 14.2.6 and 15.0.6 and does not on 15.0.9.** Checked at run time on both servers by `tests_parity/test_version_trace.py` (14.2.6 served IOB 2.782 U and COB 20 g where only 1.00 U and no carbs were valid; 15.0.9 served 0.862 U and 0 g). |
| D-15 | v1 `count` (`lib/api/index.js:97–140`, `lib/server/count.js`) | `limit(parseInt(count))`: `count=0` returns the whole collection; `1e2` reads as 1 | same (`treatments.js:108–109`) | `count=0` with no date window: the default count; with a two-sided date window: everything in the window; `1?…` reads the leading number; any other non-whole number: refused | Reads that send a whole number ≥ 1 are unchanged. |
| D-16 | `api-secret` header comparison (`lib/server/enclave.js:51`) | case-sensitive SHA-1 hex | SHA-1 hex compared lower-cased | as 15.0.6 | An upper-case SHA-1 secret is refused on 14.2.6 only. |
| D-17 | v3 search sort (`lib/api3/generic/search/input.js:186–192`) | no tie-break | same | `_id` added as the last sort key | With equal sort values (bulk imports, burst uploads) 14.2.6 and 15.0.6 can return a document on two pages and skip another; 15.0.9 cannot. |
| D-18 | Carbs on board (`lib/plugins/cob.js`; 15.0.9 also `lib/client-core/devicestatus/cob.js`) | needs a profile with sensitivity and carb ratio for **any** COB, including a loop's (:27–36); a device COB older than 10 minutes by the server's wall clock falls back to treatments (:48); an OpenAPS block with no `timestamp` is dated now (:120, :134), so it never goes stale; an `openaps` record without COB stops the search, so a Loop COB in the same record is ignored; COB is used as sent (a string stays a string) | same (:27–36, :48, :120, :134) | device COB is shown without a profile (:35–57); staleness uses the calculation time (:43); a block with no `timestamp` is dated by its record's `created_at`; a block whose COB is not a finite number is skipped and the next candidate (newer OpenAPS block, then Loop) is used; numeric strings are converted to numbers; source `Care Portal` is translated (:64); when device COB is current, `treatmentCOB` is a number beside it (:46–51) | **AndroidAPS uploads `openaps.suggested` without `timestamp`: before 15.0.9 its COB is always treated as current; on 15.0.9 it goes stale 10 minutes after the upload and COB falls back to Care Portal treatments.** A Loop or OpenAPS site with no carb ratio shows no COB before 15.0.9. |
| D-19 | Choosing the latest device IOB (`lib/plugins/iob.js:72–83`) | `_.sortBy('mills')`: an entry whose `timestamp` does not parse (`mills` NaN) sorts last, so it is chosen (:77) | same | `sort` treats NaN or missing `mills` as 0, so that entry sorts first and is not chosen (:77) | Only for a devicestatus IOB with an unparseable `timestamp`. Valid timestamps choose the same entry. |
| D-20 | Which entries the data loader keeps (`lib/server/cache.js`, `lib/data/ddata.js:29–50`) | dated only by `mills`, which is set from `created_at` or `sysTime` (ddata.js:38–45); an entry with neither is dropped (cache.js:47–48) | `mills` or else `date` (cache.js:33) | as 15.0.6 (cache.js:47) | **On 14.2.6 an SGV stored without `sysTime` or `created_at` never reaches the current reading, bgnow or the page.** v1 reads with a `find` return it; v1 reads with no `find` and a `count` no larger than the cache are answered from the cache (`lib/api/entries/index.js` 14.2.6 :441–485, 15.0.9 :467–514) and skip it on 14.2.6. The v1 entries API adds `sysTime` to every upload (entries.js 14.2.6 :102–106, 15.0.9 :125–130). API v3 in 14.2.6 removes `created_at` unless `API3_CREATED_AT_FALLBACK_ENABLED` is set and adds no `sysTime` (`lib/api3/generic/collection.js:169–193`), so v3 SGV uploads may be affected; not yet checked at run time. Found when the parity suite's raw-inserted seed showed no reading on 14.2.6; checked at run time by `tests_parity/test_version_trace.py` (newest SGV 131 without `sysTime`: 14.2.6 bgnow 125, 15.0.9 bgnow 131). |
| D-21 | API v3 deduplicating onto a record stored by v1 (`lib/api3/generic/update/validate.js`; 14.2.6 :39, 15.0.9 :28–54, :89) | every immutable field sent must equal the stored value exactly | same | `isSameAsStored`: a first `app` or `device` is accepted on a record that has none, and `date` is accepted when it equals the record's `created_at` instant | A v3 client re-sending a treatment or SGV that an uploader first posted through v1 gets 400 "Field date cannot be modified by the client" (or `app`) before 15.0.9 and a deduplicating 200 on 15.0.9. Checked at run time by `tests_parity/test_v3_api.py` (`test_fallback_fields_deduplicate_against_a_v1_record`, `test_entries_deduplicate_against_a_v1_entry_on_date_and_type`, `test_devicestatus_deduplicates_on_created_at_and_device`, `test_patch_of_a_v1_record_validates_a_first_app`). |
| D-22 | API v3 `limit` (`lib/api3/generic/collection.js` 14.2.6 :83–84, 15.0.9 :85–90) | `!isNaN(limit) && limit > 0 && limit <= max`, then `parseInt` | same | only plain digits (`/^\s*\d+\s*$/`) | Before 15.0.9 `limit=1.5` reads as 1, and `0x10`, `1e2` read as 0 and 1; MongoDB treats a limit of 0 as no limit, so `0x10` returns the whole collection. 15.0.9 answers 400. Checked at run time (`test_search_limit_bounds[1.5-False]`, `test_limit_accepts_plain_digits_only`). |
| D-23 | Markup in API v3 writes (`lib/api3/shared/writePurifier.js`, `lib/server/purifier.js`, 15.0.9 only) | stored as sent | stored as sent | string fields of devicestatus, entries, food, profile and treatments are sanitized (`<script>…</script>safe` is stored as `safe`); settings are not | Notes and other text written through v3 can hold script markup before 15.0.9. Checked at run time (`test_writes_strip_script_markup_except_settings`, `test_purifier_scrubs_nested_strings`). |
| D-24 | v1 food upload `created_at` (`lib/server/food.js` 14.2.6 :7, 15.0.9 :51) | set on the posted value: for an array body that is the array, so each document keeps the client's `created_at` | same (:7) | set on every document to the server clock | Food posted as an array keeps its own time before 15.0.9 and gets the upload time on 15.0.9. Checked at run time (`test_food_from_v1_never_matches_by_created_at`). |
| D-26 | v1 queries naming an `_id` (`lib/server/query.js` `updateIdQuery`) | `ObjectID(query._id)` without `new`, MongoDB driver 3.6.0: works | 15.0.0 only: the same call with MongoDB driver 5.5.0, where `ObjectId` is a class, throws `TypeError: Class constructor ObjectId cannot be invoked without 'new'` (query.js:94); 15.0.1–15.0.7 went back to driver 3.7.3 | rewritten (`query.js:146`, `object-id-forms.js`), driver 5.9.2 | **On 15.0.0 every v1 request that names an entry `_id` answers HTTP 500**, including `DELETE /api/v1/entries/<id>`, so a wrong reading cannot be deleted through v1. Found when the compatibility run's clean-up deletes failed on 15.0.0; reproduced with one request (500 and the stack trace above). Marker: `tests_parity/compatibility.py` `_v1_id_queries_work`. |
| D-25 | v3 paging over equal sort values | see D-17 | see D-17 | see D-17 | Checked at run time: 12 v1-style treatments with one `created_at`, read 3 at a time, repeated `tie-0` and `tie-2` on every page of 14.2.6 (`test_search_paging_is_a_total_order_with_ties`). |

## Same in 14.2.6, 15.0.6 and 15.0.9, but not what a client would expect

Pinned exactly as served by `tests_parity/test_v3_api.py`; a client must not rely on the documented reading.

| ID | Where | Behaviour | Effect |
| --- | --- | --- | --- |
| S-1 | `lib/api3/specific/status.js:43` (`for (let col in cols)`) | the loop variable is the collection **name**, so `col.colName` is `undefined` and every collection is checked as `api:undefined:<operation>` | `/api/v3/status` `apiPermissions` shows the same letters for every collection. A token with `careportal` (`api:treatments:create`) creates treatments yet is shown no `c`; on a site with `AUTH_DEFAULT_ROLES=readable` every token shows `r` everywhere. Never use it to decide what a token may do. |
| S-2 | `lib/api3/storage/mongoCollection/utils.js:67–73` | `$in` and `$nin` split the value on `\|` into **strings**; numbers are not converted | On a numeric field `carbs$in=5\|25` (and even `carbs$in=15`) matches nothing and `carbs$nin=…` matches everything. Works on string fields. |
| S-3 | `lib/authorization/index.js` `resolveAccessToken` | a token's permissions are its subject's roles **plus** `AUTH_DEFAULT_ROLES` | A `denied` token on a `readable` site can read everything. |
| S-4 | v1 `lib/server/profile.js` stores no `utcOffset`; v3 `collection.js` `parseDate` always adds one; `update/validate.js` has no allowance for it | a v3 create whose `created_at` matches a v1 profile is 400 "Field utcOffset cannot be modified by the client" | A v3 client cannot deduplicate onto a profile saved by the v1 profile editor. |
| S-5 | `lib/api3/generic/update/validate.js:79–92` | immutable fields are checked before `validateCommon` | On PATCH a bad `date` or `utcOffset` is reported as "cannot be modified", never "Bad or missing … field". |

## Changed text, same behaviour

Cited files whose text differs but whose result is the same for every input, checked line by line:

| File | 15.0.9 change | Why the result is the same |
|---|---|---|
| `lib/plugins/errorcodes.js:71` | `_.each(rawValues, …)` became `rawValues?.forEach(…)` | `rawValues` is always the array from `value.split(' ')`; both visit the same items in the same order. `code2Display` is unchanged. |
| `static/css/main.css` | added `.pill:hover` (:221) and `.focus-range li:hover`/`:active` (:452–457) | Hover and press styles only. The current-reading paint the card copies is unchanged. |
| `lib/api3/generic/search/operation.js:46–47` | `_each` became `forEach` | Same array, same order. |
| `lib/authorization/endpoints.js` | subject list adds `notes`; storage name errors return 400 | Admin subject endpoints only; the integration does not call them. |
| `lib/server/app.js` | content-security and frame headers, trusted-proxy setting | Response headers only; data is unchanged. |

## What this means for the integration

- The card's current-reading text, colour classes, Time Ago status and simple alarms must match both servers, because the code is identical in both. A mismatch on either is a defect in the integration.
- D-1, D-3 and D-4 change what a person sees. When the gate (15.0.9) and the trace server (14.2.6) differ, the parity report states which version the integration matched. The owner decides whether the integration follows the site's version (`status.version`) or the latest stable.
- D-2 changes the thresholds the server sends. The integration uses the served thresholds as served, so it follows each server automatically.
