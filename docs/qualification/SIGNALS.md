# Starting signal map

Use this as a list of claims to challenge against [documented behaviour](../../README.md) and source. Preserve entity IDs, attributes, service names and historical values. The [quality notes](../quality/README.md) distinguish canonical data, HA state and displayed text.

| Signal | Claimed source | Decisive observation |
|---|---|---|
| Current glucose and last reading | Legacy v2 bgnow or v3 entries | ID, raw mg/dL and measurement UTC move together. A successful poll does not renew measurement time. |
| Change and direction | Legacy properties or selected v3 observation with matching v2 change | Match time and value. Missing change must not become zero. |
| Alarm and timeago | Site flags, thresholds, approved overrides and separate deadlines | Compare strict boundaries, disabled settings and timer expiry without another poll. |
| IOB, COB and basal | v2 iob, cob and basal | Check native plugin output and missing profile. Basal is disabled by default. |
| 15 and 30 minute forecasts | v2 ar2 | Source-relative targets, original fractional points and independent validity. Missing usable point yields unknown. |
| Last insulin and carbs | Selected treatment collection | Presence, valid zero, timestamp, event type and notes. Separate missing value from denied read. |
| Insulin, cannula, sensor and battery ages | v2 iage, cage, sage and bage in both modes | Preserve whole hours and original event time. No inferred age from unrelated treatments. |
| Insulin remaining | Stock pump property and selected upload | Preserve zero. Do not select another device or old non-empty value. |
| Calendar | v1 or v3 treatment interval | Check overlap, pagination and display-only duration independently. |
| Glucose history | v1 or v3 entries and committed cache | Verify [start,end), complete, partial, unavailable, missing_ranges and as_of. No live trigger replay. |
| Card and chart | Live HA state and history action | Each point keeps its source unit and time. Check gaps, stale styling, badge and numeric extremes separately. |

## Interpret the layers

Auto can try v3 with a subject token. Both explicit legacy settings use a mix of v1 and v2. Explicit v3 uses bearer access for collections and still needs v1 status and v2 properties. A v3 uploader alone proves nothing about the reader. Capture the normalised route, response class and measurement identity without credentials.

For each row record the raw source, stored value, native HA value, serialised state, attributes, rendered result, valid-until rule, cache permission, failure reason, recovery and test ID. Distinguish healthy absence, failed source, site outage, expired data, disabled entity and genuinely known zero. Record missing proof as a gap. Never invent clinical thresholds.

For an unknown forecast first establish whether stock returned a curve. Then check source time and horizon, permission and parse outcome, local deadline, availability, HA publication and card selection. A correct unknown is a valid result. The worker must identify which step explains it.
