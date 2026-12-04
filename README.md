# Nightscout Extended for Home Assistant

Brings the values Nightscout already calculates into Home Assistant: **insulin on board, carbs on board, the AR2
glucose forecast**, current basal, and the latest glucose with its trend. Home Assistant's built-in Nightscout
integration only provides glucose. This one can run alongside it.

> [!WARNING]
> **Not a medical device. Don't make treatment decisions from it.** Values are read from your Nightscout site and
> can be late, missing or wrong. IOB and COB are only as accurate as the treatments logged in Nightscout and the
> profile settings it calculates them from. The AR2 forecast is a short statistical extrapolation, not a prediction
> of what insulin or food will do. Always confirm with your meter, CGM app or pump.

## Sensors

| Sensor | Unit | Notes |
|---|---|---|
| Glucose | mg/dL or mmol/L | Follows your Nightscout's unit setting; attributes `direction`, `delta`, `thresholds_mgdl` (the site's glucose range thresholds), canonical `native_mgdl`, paired `source_time`, plus `simple_alarm` and its expiry `simple_alarm_until` when applicable |
| Glucose change | mg/dL or mmol/L | Change since the previous reading; attribute `native_mgdl` holds the canonical integration value |
| Glucose trend | – | Rising quickly … Falling quickly |
| Last reading | timestamp | When the latest CGM value was taken |
| Insulin on board | U | Nightscout `iob` plugin; attribute `source` (e.g. Care Portal, Loop, OpenAPS) |
| Carbs on board | g | Nightscout `cob` plugin |
| Forecast in 15 minutes | mg/dL or mmol/L | Nightscout `ar2` plugin; attribute `native_mgdl` holds the canonical integration value |
| Forecast in 30 minutes | mg/dL or mmol/L | Attributes `native_mgdl` and `forecast` (the whole predicted curve) |
| Last carbs | g | Most recent treatment with carbs; attributes `time`, `event_type`, `notes` |
| Last insulin | U | Most recent treatment with insulin; same attributes |
| Current basal | U/h | Disabled by default; enable it if you use a pump |
| Insulin age | h | Hours since the latest nonfuture `Insulin Change` in the site's retained treatments. Attributes `source_time` (UTC) and `event_type` identify the change. |
| Pump battery age | h | Hours since the latest nonfuture `Pump Battery Change` in retained treatments, with UTC `source_time` and `event_type`. Battery percentages and device uploads leave this age unchanged. |
| CGM sensor age | h | Hours since the latest nonfuture `Sensor Start` or `Sensor Change` in the site's retained treatments. Attributes `source_time` (UTC) and `event_type` identify the event. |
| Cannula age | h | Hours since the latest nonfuture `Site Change` in the site's retained treatments. Attributes `source_time` (UTC) and `event_type` identify the site change. |

Insulin age uses the Nightscout treatments read permission. It is unknown when the retained history contains no eligible
change, and unavailable when the lookup fails. Boluses leave the selected change timestamp intact. With the legacy API,
the retained range uses the UTC `created_at` field that Nightscout writes for treatments. Older imports without a
stored `created_at` field require v3 for age lookup.

## Nightscout read APIs

Under **Settings → Devices & services → Nightscout Extended → Configure**, choose the read API
and the number of whole days of glucose history to retain locally (1–30, default 1).

| Option | Glucose, treatments and history | Settings and calculated values |
| --- | --- | --- |
| Auto (default) | Tries v3 with a readable Nightscout subject token, otherwise uses the legacy paths below. | v1 settings and v2 calculated values |
| v1 or v2 | v2 `bgnow`, `delta` and `direction` for current glucose, change and trend; v1 entries for history and v1 treatments for events. | v1 settings and v2 calculated values |
| v3 | Uses v3 entries and treatments with a bearer token exchanged from the subject token. The v2 change applies only if its reading value and time agree with the current v3 reading. | v1 settings and v2 calculated values |

The legacy path supports public sites, readable tokens and the API secret. Explicit v3 requires a readable
subject token and reports errors if v3 is unavailable or permission is denied. All modes read status from
`/api/v1/status.json` and use `/api/v2/properties` for calculated insulin on board, carbs on board, basal,
and AR2. The integration uses the timestamp of the actual AR2 source to pick each horizon independently.
A forecast point can expire while the other horizon still has a usable point. An unavailable AR2 plugin,
a missing curve or an expired point leaves the corresponding forecast unknown.

Glucose values use Nightscout's mg/dL readings regardless of an entry's `units` label. The newest CGM
error is shown with its original timestamp. Readings of 39 and 401 mg/dL stay numeric. The last reading
stays visible as it ages. The glucose sensor's `timeago` attribute follows your site's enabled warning
and urgent thresholds, and the default card shows the age without the normal glucose range colour.
Current v3 selection uses stock 15.0.6's two-day startup window. With a shorter local history window,
an older current reading can be fetched and cached in memory without extending local retention.
Earlier history remains available through the action below.

## Glucose history

The bundled card uses the history action and shows gaps where coverage is missing or measurements are far
apart. Backfilled readings appear in this chart and in history action results. Home Assistant Recorder and
automations continue to receive live entity updates only, without retroactive state changes or trigger replay.

Use the site's primary **Glucose** sensor. The caller needs permission to read that entity. The range
includes the start and excludes the end. Supply ISO 8601 timestamps with an offset.

```yaml
- action: nightscout_extended.get_glucose_history
  data:
    entity_id: sensor.nightscout_glucose
    start: "2026-01-08T12:00:00+00:00"
    end: "2026-01-08T13:00:00+00:00"
  response_variable: glucose_history
```

- `readings` contains `id`, `date` (UTC epoch milliseconds), `sgv` (a number in mg/dL), and `direction`
  (a string or null), sorted by measurement time and ID. `unit` is always `mg/dL`.
- `status` is `complete` when the full range was checked, even if it contains no readings. `partial` means
  some of the range is known. `unavailable` means none of the requested range could be verified.
- `missing_ranges` lists uncovered intervals as `{start, end}` in UTC epoch milliseconds. `as_of` is
  the oldest coverage check used in the response (an ISO UTC timestamp or null).

Committed local history stays readable during an outage. Home Assistant asks Nightscout for uncovered
dates on demand. Recently fetched ranges can be reused briefly in memory and do not extend local retention.
V1 rereads the retained range on each poll. It adds returned readings and updates records with the same ID.
An omitted record stays in local history until it ages out because V1 cannot establish whether it was
hard-deleted. V3 applies reported soft deletes through the change feed and checks the retained range
periodically for hard deletes and older uploads. Server limits or missing raw-read permission can leave
gaps, even when a legacy current glucose reading is available. Recovery depends on the records
Nightscout makes available.

CGM sensor age uses the same treatment history. `Sensor Change` wins if both events have the same timestamp.
New glucose readings leave the sensor event timestamp intact.

### Insulin remaining

The **Insulin remaining** sensor shows the amount reported by AAPS for a Dana-i pump, in U.
It accepts zero and fractional values. Its `source_time` is the AAPS-observed pump-contact time,
shown in UTC. A reading is available for up to and including 60 minutes after contact.

Under **Configure**, you can enter the exact `device` label from your site's Nightscout device status
as **Reservoir uploader**. The label identifies the uploader and can include the phone model.
AAPS uploaders can share a label, so use a distinct source if you have multiple uploaders.
If you leave the option blank, Home Assistant saves the first unambiguous uploader that supplies a
valid reading. Reloading or restarting keeps that binding. An explicit choice takes precedence.
The live `uploader` attribute shows the label and is excluded from Recorder attributes and diagnostics.

This sensor uses `/api/v3/devicestatus` or the equivalent legacy `/api/v1/devicestatus/` read.
Nightscout needs to permit device-status reads. A denied read, missing or stale contact, ambiguous
uploader, or invalid or conflicting latest amount marks this sensor unavailable. Glucose and the
treatments calendar continue to use their own reads.

## Treatments calendar

`calendar.<site>_treatments` shows every Nightscout treatment as an event: meals, boluses, notes, temporary
targets, and anything logged for a **future** time. The summary reads like `Meal Bolus: 30 g carbs`,
`Correction Bolus: 0.5 U insulin`, or the first line of a note. The full note is in the event description.

A calendar view reads treatments created up to 12 hours before the range starts, then displays events
whose interval overlaps the range. Events with no positive interval are shown for five minutes so
they are visible. A failed or incomplete read shows a calendar error. Open a shorter range if
Nightscout returns too many treatments to complete the read.

### Example: an alarm before a planned meal

Log a note at the meal's time in Nightscout (or let an app do it; Kitchen Carbs sends planned meals as
`Planned meal: …` notes). A calendar trigger fires at the event's start, or a set time before it:

```yaml
automation:
  - alias: Mealtime reminder
    triggers:
      - trigger: calendar
        event: start
        entity_id: calendar.nightscout_treatments
        offset: "-0:10:00"   # 10 minutes before
    conditions:
      - condition: template
        value_template: "{{ trigger.calendar_event.summary.startswith('Planned meal') }}"
    actions:
      - action: notify.notify
        data:
          title: Mealtime in 10 minutes
          message: "{{ trigger.calendar_event.summary }}"
```

Home Assistant checks calendars for upcoming events every 15 minutes, so a reminder for something logged less than
15 minutes ahead may be skipped.

> Log future meals as **notes**, not with carbs filled in. Nightscout counts carbs and insulin from the
> treatment's time onwards whether or not they happened, so a planned meal with carbs would show up in COB and the
> forecast if it's skipped.

A sensor shows *unknown* when its Nightscout plugin is off. Enable `iob`, `cob`, `ar2` and `basal` in Nightscout's
`ENABLE` setting to get them all.

## Glucose card

The integration comes with a glanceable glucose display for a kitchen tablet, a bedside screen or any dashboard.
It loads automatically: there's no resource to add. In a dashboard, **Add card → Nightscout Glucose**, or:

```yaml
type: custom:nightscout-glucose-card
name: Sam
```

| Day | Night (coloured text on black) |
|---|---|
| ![Glucose card](docs/glucose-card.png) | ![Glucose card at night](docs/glucose-card-night.png) |

- **Big numeric reading, trend arrow and change**, with how long ago it was taken and a bar that empties as it gets
  older. Readings such as 39 and 401 mg/dL stay numeric in either display unit.
- **Colours follow your Nightscout glucose ranges** (`BG_LOW`, `BG_TARGET_BOTTOM`, `BG_TARGET_TOP`, `BG_HIGH`).
  By default they also follow your site's Nightscout theme, exactly as Nightscout's own display does; see
  [Colour modes](#colour-modes). The card shows a warning once there's been no reading for 15 minutes.
- **A separate alarm badge** shows an active Low, Urgent low, High or Urgent high threshold alarm. It disappears
  when the reading is no longer fresh or the alarm clears. The badge and its accessible text stay separate from
  the reading and its colour.
- **Chart behind the number** with recent readings, the target range, and the AR2 forecast as a dotted line. The
  vertical scale expands to show out-of-range points such as 401 mg/dL at their own height.
- **Night mode** from 21:00 to 07:00 by default.
- **IOB, COB and the 30-minute forecast** along the bottom.
- mg/dL or mmol/L, following the sensor's unit.

The card finds the integration's sensors automatically. Set `entity` if you have more than one Nightscout site.
Range colours, the reading, change and forecast use the sensors' canonical `native_mgdl` attributes. When the
card displays native values in mmol/L, it uses Nightscout's rounding. Older entities without those attributes fall
back through each entity's own displayed unit. The chart falls back to Recorder when connected to an older
integration that lacks the history action. That fallback reconstructs older displayed states, so it can have
lower precision and can mis-scale points recorded before a glucose sensor unit change.

| Option | Default | |
|---|---|---|
| `entity` | found automatically | The *Glucose* sensor of the site to show |
| `name` | none | Text at the top, e.g. whose readings these are |
| `fill_screen` | `false` | Fill the screen from the card's top edge down, for a panel view on a kiosk (works with the header hidden) |
| `hours_to_show` | `3` | Hours of history in the chart (1–48) |
| `text_size` | `100` | Size of the clock, reading age, name and IOB/COB line, in percent. They grow and shrink with the card and never go below a readable minimum; raise this on a small card |
| `show_chart`, `show_footer`, `show_clock` | `true` | Turn parts off |
| `night_mode` | `true` | Dim to coloured text on black at night |
| `night_start`, `night_end` | `21`, `7` | Night hours (0–23) |
| `stale_minutes` | site's Time Ago limit | Minutes without a reading before the card shows it as stale. Unset, the card follows your Nightscout site's Time Ago warning/urgent limits (15 if the integration can't read them) |
| `colour_mode` | `site` | How readings are coloured; see [Colour modes](#colour-modes) |
| `colour_urgent`, `colour_warning`, `colour_inrange` | none | Colours for `custom_three`, e.g. `"#d32f2f"` |
| `colour_urgent_low`, `colour_low`, `colour_in_range`, `colour_high`, `colour_urgent_high` | none | Colours for `custom_five` |

For a full-screen display, put the card alone in a **panel** view and set `fill_screen: true`.

### Colour modes

Every mode decides **which range a reading is in** the same way: raw mg/dL against your site's thresholds,
as Nightscout does. Modes change only how that range is painted.

| `colour_mode` | Looks like |
|---|---|
| `site` (default) | **Matches Nightscout.** Black background; the reading is red when urgent, yellow for a warning and green when in range, using Nightscout's own stylesheet colours. Your site's `THEME` decides which ranges are coloured, as on the Nightscout page: `default` colours nothing, `colorblindfriendly` colours urgent and warning only, `colors` colours all three. |
| `three` | Nightscout's three colours (urgent, warning, in range), whatever your site's theme |
| `five` | The card's own five full-background colours (urgent low, low, in range, high, urgent high), with coloured text on black at night |
| `custom_three` | Like `three`, with your colours: `colour_urgent`, `colour_warning`, `colour_inrange` |
| `custom_five` | Like `five`, with your colours: `colour_urgent_low`, `colour_low`, `colour_in_range`, `colour_high`, `colour_urgent_high` |

Only `site` matches Nightscout's display. The others are opt-in differences the repository owner approved.
Custom colours are hex (`"#d32f2f"` or `"#d33"`); the card editor's colour pickers produce them for you. They're
in the editor's *Custom colours* section, which is used only by the custom modes. A custom mode with a missing or
invalid colour shows a configuration error instead of guessing one. A reading that isn't current is shown without
a range colour, like Nightscout.

### Local threshold alarms

Home Assistant evaluates the latest reading it received using Nightscout's enabled simple threshold rules and
the Nightscout site's units. The site thresholds apply by default. The badge needs a recent reading and
available site alarm settings.

To override a threshold locally, open **Settings → Devices & services → Nightscout Extended → Configure** and
enter a value in the corresponding field:

- **Urgent low threshold (mg/dL)**
- **Low threshold (mg/dL)**
- **High threshold (mg/dL)**
- **Urgent high threshold (mg/dL)**

Use mg/dL even when the site or card displays mmol/L. Clear a field and save to use the Nightscout value for that
threshold again. Site alarm switches still apply. These options affect the badge and its glucose sensor attributes.
The card's range colours still follow the site's glucose ranges.

If a site threshold is missing or invalid, Home Assistant Repairs names the affected fields. The card still
shows current glucose and its history, with neutral colours and no site threshold bands. If Nightscout status
cannot be reached during a refresh, the card keeps the last site settings and hides the local alarm until a
usable status response returns. Repairs reports a stale status after two hours and prompts you to reload
the integration if the site changes its display unit.

The badge reports a local threshold result. Nightscout handles its own settings, predictive alerts, notifications
and acknowledgements. The integration makes no sound, sends no notifications and makes no changes to Nightscout.
Keep your CGM app's alerts on.

## Installation

**Marketplace (HACS):** search for *Nightscout Extended* and install. Until it's in the default list, add this
repository with **Add from link** (or *Custom repositories*, category *Integration*).

**Manual:** copy `custom_components/nightscout_extended` into your Home Assistant `config/custom_components/` folder.

Restart Home Assistant, then go to **Settings → Devices & services → Add integration → Nightscout Extended**.

## Setup

- **URL**: your Nightscout address, e.g. `https://mysite.example.com`.
- **Access token or API secret**: create a token in Nightscout under **Admin tools → Subjects** with the
  **readable** role and paste it here. The API secret works too, but it gives full write access, so a read-only
  token is safer. Leave it empty if your site is publicly readable.

The update interval (default 60 s) can be changed under the integration's **Configure** button.

## Example: forecast chart

The `forecast` attribute is a list of `{time, mgdl}` points, which you can plot with e.g. ApexCharts card:

```yaml
type: custom:apexcharts-card
graph_span: 3h
span: { end: hour, offset: +1h }
series:
  - entity: sensor.nightscout_glucose
  - entity: sensor.nightscout_forecast_in_30_minutes
    name: Forecast
    data_generator: |
      return entity.attributes.forecast.map(p => [new Date(p.time).getTime(), p.mgdl]);
```

## Development

```bash
uv run --with pytest --with aiohttp pytest tests -q                       # parsing and auth
uv run --python 3.14 --with pytest-homeassistant-custom-component \
  pytest tests_ha -q -c tests_ha/pytest.ini -p no:cacheprovider          # inside Home Assistant
node --test tests_js/*.test.mjs                                           # glucose card logic
```

The card is a single dependency-free file, `custom_components/nightscout_extended/www/nightscout-glucose-card.js`.
Its `CARD_VERSION` must match `manifest.json` (a test checks this); the version is part of the URL Home Assistant
loads it from, so browsers fetch the new card after an update.

### Releasing

1. Add a section for the new version at the top of `CHANGELOG.md` and bump `version` in `manifest.json` and
   `CARD_VERSION` in the card.
2. Commit, then tag and push: `git tag v0.3.0 && git push origin main v0.3.0`.

The *Release* workflow checks that the tag matches `manifest.json`, then publishes the release with that
version's changelog section as its notes (which Home Assistant shows in the update dialog).
