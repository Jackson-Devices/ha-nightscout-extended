# Changelog

Each version's section becomes its GitHub release notes, which Home Assistant shows in the update dialog.
Add a section here before tagging a release.

## [0.3.4] - 2026-12-05

### Fixed
- **Glucose card** uses each Home Assistant Recorder sample's own unit or native glucose value. History stays
  correctly scaled across unit changes, and unusable samples leave gaps.
- **Glucose card** displays Nightscout's `LOW` for native readings strictly between 39 and 40 mg/dL. Exactly
  39 mg/dL and readings above 400 mg/dL stay numeric. The alarm badge continues to follow the sensor's alarm state.
- The forecast sensor preserves fractional mg/dL values in its forecast points.
- Raw Nightscout numeric fields use the same JavaScript whitespace conversion as treatment timing; malformed
  control characters are rejected and valid mixed byte-order-mark whitespace is retained.
- V3 current glucose preserves Nightscout's exact direction spelling. Noncanonical aliases no longer
  generate a recognised trend arrow that the stock direction plugin would not recognise.
- Expired AR2 forecasts clear the `forecast` attribute array (while retaining `source_time` and `forecast_time`)
  so external charts and automations do not keep displaying expired glucose predictions.
- Misordered site thresholds now fail closed on `thresholds_mgdl` and raise `thresholds_invalid` (while keeping
  valid finite site fields available so explicit Home Assistant alarm overrides can correct an inverted threshold).
- Local glucose history `.storage` failures raise a distinct `SGVStorageError`, log under `local SGV storage`,
  and create a `sgv_storage_error` Repairs issue instead of reporting a remote Nightscout outage.
- Initial setup rejects non-HTTP(S) URL schemes immediately as `invalid_url`.
- **Glucose card** handles `unknown` safely in `logic.paint`, omits inverted SVG target bands instead of emitting
  negative `<rect>` height, announces CGM error codes without glucose units in `aria-label`, fails closed to
  neutral classification on misordered thresholds, and avoids `NaN%` freshness-bar widths when the staleness span
  is zero or negative.
- Non-string `/api/v2/properties` metadata (`direction.value`, `iob.source`, `cob.source`), `settings.customTitle`,
  and `status.version` values are rejected or fall back safely instead of raising runtime errors.
- V3 SGV history reads fail closed into full range reconciliation when Nightscout reports
  `Nightscout-History-Incomplete: true`.

## [0.3.3] - 2026-11-22

### Added
- **Glucose card colour modes.** By default (`colour_mode: site`) the card now paints readings exactly like
  Nightscout's own display, following your site's theme. `three`, `five`, `custom_three` and `custom_five` are
  available in the card editor. The glucose sensor has a new `site_theme` attribute for this.
- **Glucose card** shows active low and high threshold alarms in a separate, accessible badge. Home Assistant
  uses the site's settings by default and provides individually clearable mg/dL threshold overrides in
  **Configure**. The integration sends no notifications and makes no changes to Nightscout.
- Read-only Nightscout API v3 support and a glucose history action for the bundled card. The integration
  stores recent readings locally and can fetch older ranges on demand.
- Five optional sensors report insulin remaining and the ages of insulin, the cannula, the CGM sensor,
  and the pump battery.

### Fixed
- AR2 forecast horizons expire independently of the current glucose reading and of one another.
- Treatments retain their original Nightscout start and finite served amounts. Exact interval ends are preserved for the calendar, and malformed timing or quantity fields are reported in diagnostics and Repairs.
- The treatments calendar includes events that overlap the displayed range, with Nightscout's 12-hour look-back. A failed, invalid, or incomplete read appears as an error in the calendar.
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
- Finite site threshold values, including zero and negative values, are used as served. Invalid site thresholds get
  a Repairs issue, and the card keeps showing readings without site range colours or bands.
- Status refresh failures keep healthy readings available and report stale site settings after two hours. Home
  Assistant reports unknown site units and prompts for a reload when a site changes its display unit.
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
