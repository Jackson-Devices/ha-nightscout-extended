# Changelog

Each version's section becomes its GitHub release notes, which Home Assistant shows in the update dialog.
Add a section here before tagging a release.

## [Unreleased]

### Added
- **Untested Nightscout releases are flagged.** When the site reports anything other than one of the 18 official
  releases the integration is tested against (14.1.0 to 15.0.9), including a newer release, a development build
  or an unreadable version, Home Assistant raises a repair notice saying so and the glucose sensor's
  `site_release_tested` is `false` (`site_release` is the version reported). The notice clears itself once the site
  reports a tested release. Before, such a site silently got the nearest release's rules.
- **Glucose alarm sensor** (disabled by default). The alarm your Nightscout page raises (`site_alarm`) as an
  entity of its own: `urgent_high`, `high`, `low`, `urgent_low`, `urgent`, `warning` or `none`, with `until`. The
  glucose sensor stays numeric, so graphs and long-term statistics are unaffected.
- **Card option `limit_text`.** Shows Nightscout's `LOW` and `HIGH` at the meter limits, as its page does (below
  40 and above 400 mg/dL). Off by default: the card shows the number there.
- **Glucose freshness sensor** (disabled by default): Nightscout's Time Ago status, `current`, `warn` or
  `urgent`, as the page computes it; the page raises its stale-data alarm for the last two. It changes at the exact
  millisecond without waiting for a refresh.
- **`page_text` on the glucose alarm sensor**: what Nightscout's page prints instead of the number (`LOW`, `HIGH`,
  a CGM error code). The glucose sensor stays the served number at every value, 39 to 40 mg/dL included.
- **Alarms are silenced after a treatment, as on your Nightscout page.** Nightscout's treatment notifications
  silence alarms while a treatment or meter BG is under 10 minutes old; the glucose alarm is now `none` then, with
  `snoozed_until`, and the card's badge follows. Automated OpenAPS and Loop treatments and announcements do not
  silence it. Nightscout does not report its `TREATMENTNOTIFY_INCLUDE_BOLUSES_OVER`, so it is a new option; left
  blank, a bolus alone does not silence the alarm in Home Assistant. Home Assistant shows the alarm again once the
  treatment is 10 minutes old, even where Nightscout's longer snooze keeps it silent.
- **Device sensors** for the cannula, sensor, insulin and pump battery ages, the uploader battery, the pump
  (reservoir, battery, status) and the OpenAPS and Loop status. Each exists only where the site enables the plugin,
  and carries the value, pill text and level the connected release computes.

### Fixed
- **Timed alarm changes chain.** When an alarm or snooze ended on its own, the next scheduled change was not set
  up until the next refresh, so a snooze ending before its alarm left the alarm showing past its end.
- **Alarm badge shows the alarm your Nightscout page raises.** Before, the badge applied Nightscout's threshold
  alarm rule (simplealarms) on every site and never showed AR2 forecast alarms. A stock site that sets no
  thresholds and no `ALARM_TYPES` runs AR2 alone. On such a site the badge showed threshold alarms the page never
  raises, and missed the forecast alarms it does raise, e.g. an urgent alarm for a steady 56 mg/dL.
  The new glucose attribute `site_alarm` is what the page raises, and the badge shows it:
  - the threshold alarm, where the site runs simplealarms;
  - the alarm the server's AR2 plugin reports, where the site runs AR2;
  - the higher of the two where it runs both; at the same level, AR2's.
  The page shows only what its own alarm switches allow, and so does the badge. AR2 alarms that name no side show
  as "Urgent alarm: check BG" or "Alarm: check BG". `simple_alarm` now reports a threshold alarm only on sites
  that run simplealarms. Silencing on the Nightscout page is not reflected.
- **Follows your Nightscout release.** Where Home Assistant recomputes what Nightscout's page shows, it now uses
  the connected release's own rules: the mmol/L conversion (18 up to 14.2.4, 18.018018018 to 15.0.3, 18.01559
  from 15.0.4) for the card's readings, change text and the alarm badge, and the IOB rounding (from 15.0.7 the
  1e-9 allowance, before it a plain floor). The glucose sensor exposes `site_mgdl_per_mmol` and
  `site_insulin_display`; an unknown or newer release gets 15.0.9's rules.
- **Glucose change** stays as Nightscout serves it when 39 or a CGM error code is the newest entry; Nightscout's
  page keeps showing the change of the valid readings beside LOW or the error code.
- **Glucose trend** is the direction Nightscout serves, also when 39 or a CGM error code is newest: on 15.0.9
  that is normalised text (e.g. `slight up` is `FortyFiveUp`) and nothing once the reading is no longer current.
  The trend sensor now has `triple_up` and `triple_down`.
- **Glucose card arrow** is Nightscout's direction pill: `⤊` and `⤋`, `⇼` for NONE, `-` for NOT COMPUTABLE and
  unknown names, `⇕` for RATE OUT OF RANGE, and `✖` when a CGM error code is newest.
- **Glucose card IOB and COB** are Nightscout's pills: IOB floored to 0.01 U as 15.0.9 does (`0.00`, never
  `-0.00`), COB in tenths of a gram (`12.5 g`, not `13 g`). The COB sensor suggests one decimal place.

### Tested
- **Alarm silencing after treatments against the rendered page** (`tests_parity/test_treatment_snooze.py`): a fresh
  stock server per case, an urgent low reading after: no treatment, a meal bolus 1 and 11 minutes before, a Loop
  temp basal, an OpenAPS correction bolus, an announcement (alone and after a bolus), a BG check, a meter BG with
  an older treatment and alone, and a treatment after the alarm is already showing. The glucose alarm entity must
  be the alarm the page raises, with `snoozed_until` when the treatment is 10 minutes old; without the bolus
  setting it must never show less alarm than the page. Passes on 14.1.0 (which has no bolus setting), 14.2.6 and
  15.0.9.
- **Device plugins against stock** (`tests_parity/test_device_plugins.py`): a stock server with the device plugins
  enabled, at their defaults and with every limit and display option changed. In four scenarios (nothing recorded;
  ages, pump, uploader and both loops; a restarted sensor, empty reservoir, volts, a suspended pump and failed
  loops; a patch pump, charging uploader and a loop recommendation) every device entity must equal what the server
  serves, and its text and level the pill the stock page draws. IOB (with its source: a rig's or Loop's own, else
  the treatments'), COB and basal must equal what the server serves, and the card's IOB and COB the page's own
  pills. Passes on 14.1.0, 14.2.6 and 15.0.9.
- **`limit_text` and the glucose alarm sensor on the rendered page**: the threshold sweep renders the card with
  `limit_text` too, whose text must equal the page's for every reading, and the alarm entity must equal the
  page's alarm.
- **Every official Nightscout release from 14.1.0 to 15.0.9** (18 releases, mg/dL default, mg/dL custom and mmol/L
  custom sites): Home Assistant shows what that release serves in every area
  ([docs/parity/compatibility.md](docs/parity/compatibility.md)). 12.x and 13.x have no official images.
- **Each release against its own published API schemas**: the served documents equal the image's files, and every
  response read matches them apart from seven defects of Nightscout's own documents, each traced to its cause
  (`P-1` to `P-7` in [docs/parity/nightscout-versions.md](docs/parity/nightscout-versions.md)).
- **The card against Nightscout's own rendered page**, in a real browser. For each release and nine site
  configurations, a second stock server runs with swept thresholds and is read in Chromium. The configurations
  include thresholds the server adjusts or converts itself, and simplealarms, AR2 or both. Each reading on either
  side of every served threshold must match the page in three ways:
  - the same text;
  - the same computed background and text colours;
  - the same alarm in the badge.
- **On every push**, the Compatibility workflow reruns the whole parity suite on all 18 releases with all three
  site profiles and rebuilds the compatibility table; it fails on any Home Assistant mismatch, unexplained server
  difference or missing report, and when Docker Hub has an official release the suite does not pin or a pinned tag
  has moved. The workflow gate requires it to run after preflight, read-only, on every pinned release and profile.

## [0.3.3] - 2026-11-22

### Added
- **Glucose card colour modes.** By default (`colour_mode: site`) the card now paints readings exactly like
  Nightscout's own display, following your site's theme. `three`, `five`, `custom_three` and `custom_five` are
  available in the card editor. The glucose sensor has a new `site_theme` attribute for this.
- **Glucose card** shows active low and high threshold alarms in a separate, accessible badge. Home Assistant
  uses the site's settings by default and provides individually clearable mg/dL threshold overrides in
  **Configure**. The integration sends no notifications and makes no changes to Nightscout.

### Fixed
- **Glucose card**: exact Nightscout thresholds show the correct colour in mg/dL and mmol/L, including for
  older glucose entities without canonical values. Change and forecast now follow the card's glucose unit
  even when their Home Assistant entities use a different unit.
- **Glucose card** keeps readings such as 39 and 401 mg/dL numeric in either display unit and uses Nightscout's
  mmol/L rounding for native values. The chart expands vertically when needed so extreme readings remain distinct.
- Glucose, change and forecast sensors expose `native_mgdl` for the unrounded mg/dL value. The glucose
  sensor also includes `source_time`, pairing the reading with its original timestamp.
- **CGM error codes** show as Nightscout shows them when they are the newest entry: an empty value for 9
  (sensor warm-up), `???` for 10, `?SN`, `?NC` and the other codes, with the error's time. The glucose sensor
  reports no reading (unknown) while an error code is newest and exposes it as `cgm_error_code`.
- **Glucose card change text** is Nightscout's own, e.g. `+0` and `-0.1`, including when the card shows a
  different unit from the site. The change sensor exposes `site_display`, `recent_mean_mgdl` and
  `previous_mean_mgdl` for this.
- **Glucose card** marks a reading as old at your site's Time Ago warning and urgent limits
  (`ALARM_TIMEAGO_WARN_MINS`, `ALARM_TIMEAGO_URGENT_MINS`) instead of a fixed 15 minutes, unless you set
  `stale_minutes` on the card. The glucose sensor exposes `timeago_warn_minutes` and `timeago_urgent_minutes`.
- A site threshold of 0 (for example `BG_LOW=0`) is used as served instead of being replaced by a default.
- Fractional mg/dL readings are shown unrounded, as Nightscout shows them.

## [0.3.2] - 2026-11-21

### Changed
- **Glucose card**: the clock, reading age, name and IOB/COB line no longer shrink to an unreadable size on a small
  card. A new `text_size` option (in percent, also in the card editor) makes them bigger or smaller.

## [0.3.1] - 2026-11-13

### Fixed
- **Glucose card** no longer gets cut off on the right when it sits next to a taller card in a horizontal stack,
  e.g. on a tablet in portrait. It now fills its slot instead of growing wider than it.

## [0.3.0] - 2026-11-12

### New
- **Glucose card** (`custom:nightscout-glucose-card`): a large, glanceable glucose display for a tablet or bedside
  screen, with the trend arrow, change, reading age, a chart of recent readings and the AR2 forecast, and IOB/COB.
  It's coloured by your Nightscout alarm levels, dims to coloured text on black at night, and can fill the screen
  on a kiosk. It's served by the integration and loads on every dashboard automatically; no resource or extra
  card to install. See the README for options.
- The **Glucose** sensor has a new `thresholds_mgdl` attribute with your site's alarm levels (`BG_LOW`,
  `BG_TARGET_BOTTOM`, `BG_TARGET_TOP`, `BG_HIGH`), in mg/dL. Nightscout's defaults fill in any that aren't set.

## [0.2.0] - 2026-11-09

### New
- **Treatments calendar**: every Nightscout treatment (meals, boluses, notes, temporary targets) as a calendar
  event, including ones logged for a future time. Use a calendar trigger to set an alarm before a planned meal; see
  the README for an example automation.
- **Last carbs** and **Last insulin** sensors, with the time, event type and notes as attributes.

### Note
- Log future meals as notes rather than with carbs filled in, so Nightscout doesn't count them in carbs on board
  before they're eaten.

## [0.1.0] - 2026-11-09

### New
- Glucose, glucose change, trend and last-reading sensors.
- Insulin on board and carbs on board (Nightscout `iob` and `cob` plugins).
- AR2 forecast at 15 and 30 minutes, with the full predicted curve as an attribute.
- Current basal (disabled by default).
- Setup from the UI with a read-only access token or the API secret, re-authentication, and an adjustable update
  interval.
- Follows the site's mg/dL or mmol/L setting.
