# Nightscout Extended for Home Assistant

Brings Nightscout data into Home Assistant, including **insulin on board, carbs on board, the AR2 glucose
forecast**, current basal and the latest glucose with its trend. Nightscout Extended can run alongside the
[built-in Nightscout integration](https://www.home-assistant.io/integrations/nightscout/).

> [!WARNING]
> **Not a medical device. Don't make treatment decisions from it.** Values are read from your Nightscout site and
> can be late, missing or wrong. IOB and COB are only as accurate as the treatments logged in Nightscout and the
> profile settings it calculates them from. The AR2 forecast is a short statistical extrapolation, not a prediction
> of what insulin or food will do. Always confirm with your meter, CGM app or pump.

## Supported sites and devices

Use a Nightscout site with a readable HTTP API that Home Assistant can reach. The stock server used for this
project’s parity tests is Nightscout 15.0.6, using both legacy and v3 collection reads. Other Nightscout versions
or forks may work when they serve the same endpoints and data, but compatibility is unverified. See the
[parity documentation](docs/quality/README.md) and the [stock Nightscout release](https://github.com/nightscout/cgm-remote-monitor/releases/tag/15.0.6).

Nightscout Extended reads the site, so an uploader can supply data when Nightscout accepts its records and
exposes them through the required API or plugin. CGMs, pumps and vendor cloud accounts do not connect directly
to this integration. Compatibility with a particular uploader, pump model or CGM model depends on what it
uploads and what your server reports.

| Feature | What the site must provide |
|---|---|
| Current glucose, change and trend | CGM readings. Legacy mode uses the calculated v2 properties. V3 uses entries and the v2 change when it matches the current reading. Trend names preserve Nightscout's case; noncanonical spellings do not produce a recognised trend arrow. |
| Glucose history and treatments calendar | Readable raw entries and treatments through the selected API. A site that exposes only calculated values cannot supply these records. |
| Insulin on board, carbs on board, forecast and current basal | Enable `iob`, `cob`, `ar2` and `basal`, respectively. Nightscout also needs the relevant treatments and profile data. |
| Insulin remaining | Enable `pump`. The upload selected by Nightscout must include a numeric reservoir amount. |
| Insulin, battery, CGM sensor and cannula ages | Enable `iage`, `bage`, `sage` and `cage`, respectively, and record the relevant events in Nightscout. |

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
| Insulin age | h | Whole hours reported by Nightscout’s `iage` plugin. |
| Pump battery age | h | Whole hours reported by Nightscout’s `bage` plugin. |
| CGM sensor age | h | Whole hours reported by Nightscout’s `sage` plugin, with the selected sensor event type. |
| Cannula age | h | Whole hours reported by Nightscout’s `cage` plugin. |

The age sensors use `/api/v2/properties/iage,cage,sage,bage` for both legacy and v3 collection modes.
Enable the corresponding Nightscout plugins and allow reads of entries and treatments. Home Assistant uses
the whole-hour age that Nightscout computed and preserves its event time as `source_time` in UTC. The
`source_plugin` attribute identifies the plugin. The CGM age also has `event_type`, which is the `Sensor Start`
or `Sensor Change` selected by Nightscout. The other age properties do not report a literal event type.
A plugin that is disabled, omitted by the server or has found no event leaves its sensor unknown. A failed
read or invalid response makes the age group unavailable without replacing the reading with treatment history.

## Nightscout read APIs

Choose the API under [Configuration options](#configuration-options).

| Option | Glucose, treatments and history | Settings and calculated values |
| --- | --- | --- |
| `auto` (default) | Tries v3 with a Nightscout subject token. Uses legacy paths for public reads, API secrets and sites without supported v3 routes. | v1 settings and v2 calculated values |
| `v1` or `v2` | Both select legacy mode. Uses v2 `bgnow`, `delta` and `direction` for current glucose, change and trend, plus v1 entries for history and v1 treatments for events. | v1 settings and v2 calculated values |
| `v3` | Uses v3 entries and treatments with a bearer token exchanged from the subject token. The v2 change applies only if its reading value and time agree with the current v3 reading. | v1 settings and v2 calculated values |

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

### Insulin remaining

The **Insulin remaining** sensor shows the numeric reservoir amount in U for the pump selected by
Nightscout. Enable the `pump` plugin on your site. Both legacy and v3 modes read the calculated
`/api/v2/properties/pump` response with the same read permissions as other v2 properties.
Nightscout pools pump records from its upload window and decides which is current using its pump clock
rules and your site's `PUMP_URGENT_CLOCK` setting. A stale-clock warning can accompany a reported amount.

The sensor keeps zero and fractional values. Its `source_time` and `uploader` attributes use the clock
and device that Nightscout exposes for the selected record. A disabled plugin, missing property,
denied read, or missing numeric amount leaves the sensor unavailable. Text such as `50+ U` cannot supply
an exact reading. The other sensor and calendar reads are independent.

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

Nightscout Extended provides no integration-specific automation conditions. Use Home Assistant’s built-in
conditions with its entities, as in the template example above. [Home Assistant conditions](https://www.home-assistant.io/conditions/)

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
integration that lacks the history action. For a numeric state with a native mg/dL value, the card uses that value
and its paired source timestamp when available. Other samples use Recorder's update time. Without a native value,
the card reconstructs the reading from the unit saved with that state, which can have lower precision. Unusable
states and states without a recognizable unit or native value leave gaps. Earlier samples retain their scale
when the sensor unit changes.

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

Use [Configuration options](#configuration-options) to override a threshold locally. Site alarm switches still
apply. These options affect the badge and its glucose sensor attributes. The card's range colours still follow
the site's glucose ranges.

If a site threshold is missing or invalid, Home Assistant Repairs names the affected fields. The card still
shows current glucose and its history, with neutral colours and no site threshold bands. If Nightscout status
cannot be reached during a refresh, the card keeps the last site settings and hides the local alarm until a
usable status response returns. Repairs reports a stale status after two hours and prompts you to reload
the integration if the site changes its display unit.

The badge reports a local threshold result. Nightscout handles its own settings, predictive alerts, notifications
and acknowledgements. The integration makes no sound, sends no notifications and makes no changes to Nightscout.
Keep your CGM app's alerts on.

## Installation

HACS declares Home Assistant **2025.1.0** as the minimum. The Validate workflow tests **2026.10.4**.
Have your Nightscout site address and, for a
private site, an access token ready before adding the integration.

- **HACS**. In HACS, search for **Nightscout Extended** and select **Download**. If it is absent, open the HACS
  menu, choose **Custom repositories** and add this repository’s GitHub URL with type **Integration**. Then find
  the repository and download the release. [HACS custom repositories](https://www.hacs.xyz/docs/faq/custom_repositories/)
- **Manual installation**. Open **Releases** in this GitHub repository and extract the source archive for the
  release you want to install. Copy the `custom_components/nightscout_extended` folder into your Home Assistant
  configuration directory so the manifest is at `config/custom_components/nightscout_extended/manifest.json`.

Restart Home Assistant, then go to **Settings → Devices & services → Add integration → Nightscout Extended**.

## Setup

| Field | What to enter |
|---|---|
| **Nightscout URL** | The site’s base address, for example `https://mysite.example.com`. A bare hostname uses `https://`. Use the final address Home Assistant can reach directly. |
| **Access token or API secret** | For a private site, create a subject in Nightscout under **Admin tools → Subjects** with the **readable** role and enter its access token. Leave the field blank for a publicly readable site. The API secret grants full access and works in legacy mode only. |

The token needs read access to site status, calculated properties and the entries and treatments used by your
features. Explicit `v3` also requires a subject token that Nightscout can exchange for a bearer token. A site
that serves its dashboard or status can still deny a collection read.

### Configuration options

In **Settings → Devices & services → Nightscout Extended**, select **Configure** next to the site entry.

| Field | Default | Allowed values and effect |
|---|---|---|
| **Update interval** | 60 seconds | 30–900 seconds. The control steps by 10 seconds. Sets how often Home Assistant polls the site. |
| **Nightscout read API** | `auto` | `auto`, `v1`, `v2` or `v3`. Selects how Home Assistant queries the site. See [Nightscout read APIs](#nightscout-read-apis). |
| **Days of glucose history to keep locally** | 1 day | 1–30 whole days. Sets the rolling window for the integration’s local glucose cache. Older ranges can be requested from Nightscout when the site still has the data. This option is independent of Home Assistant Recorder retention. |
| **Include exact treatment count in diagnostics** | Off | Off reports whether this site's current integration data contains any parsed treatment records. Turn it on to report how many. During a treatment-read outage the integration can retain the previous list. |
| **Urgent low threshold (mg/dL)** | Blank, use the site threshold | A positive finite number for the local urgent-low alarm boundary. |
| **Low threshold (mg/dL)** | Blank, use the site threshold | A positive finite number for the local low alarm boundary. |
| **High threshold (mg/dL)** | Blank, use the site threshold | A positive finite number for the local high alarm boundary. |
| **Urgent high threshold (mg/dL)** | Blank, use the site threshold | A positive finite number for the local urgent-high alarm boundary. |

Enter threshold overrides in mg/dL even when displaying mmol/L. The combined site and local thresholds must
increase from urgent low to low to high to urgent high. Clear a field and save to use the site’s value again.

### Change the access token or site address

Use the site entry’s **⋮ → Reconfigure** menu. In **Change Nightscout credentials**, enter a replacement in
**Access token or API secret** or clear the field for a publicly readable site. If Home Assistant shows
**Nightscout needs a new token**, use that reauthentication prompt. Credentials are checked against the saved
URL using your selected read API. To go public while using explicit `v3`, first switch to `auto`, `v1` or `v2`.

For a new URL, add a separate integration entry and select its entities in your dashboards and automations.
The new entry has its own cache and can fetch history from its site. Removing the old entry deletes its local
cache.

## Removing the integration

1. Go to **Settings → Devices & services → Nightscout Extended**. Open **⋮ → Delete** next to the site entry
   and confirm. This removes its entities and the integration’s local glucose cache. Home Assistant Recorder
   history follows Recorder’s own retention policy. Nightscout data stays on the server. [Home Assistant removal instructions](https://www.home-assistant.io/common-tasks/general/#removing-an-integration-instance)
2. Remove dashboard cards, automations and scripts that depend on that entry, or point them to another site.
   The bundled card registers itself, so ordinary installs have no dashboard resource to remove. If you added a
   resource for it manually, remove that resource from your dashboard settings.
3. To uninstall the code after deleting all site entries, open HACS and select **⋮ → Remove** on the
   Nightscout Extended repository. For a manual install, delete the `custom_components/nightscout_extended`
   folder from the Home Assistant configuration directory. Restart Home Assistant after uninstalling the files.
   [HACS repository removal](https://www.hacs.xyz/docs/use/repositories/dashboard/#removing-a-repository)
4. If you created a Nightscout subject just for this integration, you can delete it from **Admin tools → Subjects**
   in Nightscout. Keep a shared subject until you have updated any other clients using it.

To reinstall, follow [Installation](#installation) and add the site again. The new local cache can fill from
data that Nightscout still serves.

## Troubleshooting

| Symptom | What to check |
|---|---|
| Nightscout Extended is missing from **Add integration** | Confirm Home Assistant restarted after installation. Check that the integration folder is under `custom_components` with `manifest.json` directly inside it. Refresh the browser if the integration picker still shows its old list. |
| “Couldn't reach Nightscout at that address, or it didn't answer like a Nightscout site.” | Use the final Nightscout base URL, including its scheme. Check that Home Assistant can reach it and that the TLS certificate is trusted. A redirect or proxy sign-in page in place of the API response prevents setup. |
| “Nightscout rejected the token or API secret.” | Create or replace a **readable** subject token and use **Reconfigure** or the reauthentication prompt. Use `auto`, `v1` or `v2` for public reads or an API secret. Explicit `v3` needs the v3 API and a subject token. |
| “Nightscout status did not specify mg/dL or mmol as its display unit.” | Check the site’s display units and confirm that its status endpoint returns Nightscout site settings. |
| Glucose is old or history has gaps | Check the latest reading in Nightscout and confirm that the uploader is still sending readings. If current glucose works but history has gaps, check raw entries read permission, the site’s retention and any server response limits. See [Glucose history](#glucose-history) for what the cache can still serve during an outage. |
| Calculated sensor is unknown or unavailable | Check the corresponding plugin and its inputs in [Supported sites and devices](#supported-sites-and-devices). An AR2 point can expire. Age sensors need an event and **Insulin remaining** needs a numeric reservoir amount. Enable **Current basal** in Home Assistant if you want to use that disabled-by-default entity. |
| Calendar fails to load or reports too many treatments | Check treatment read permission. Open a shorter range if the read exceeded the server or pagination limits. For malformed treatments, check the treatment issue counts in diagnostics and correct the affected records in Nightscout. |
| Card has no range colour or badge, or the display unit changed | Open **Settings → System → Repairs**. Check the site’s glucose thresholds, display unit and `/api/v1/status.json` if Repairs reports missing or stale settings. A local threshold badge also needs a fresh reading and enabled site alarms. If prompted after a site unit change, reload the entry. An explicit Home Assistant sensor unit still takes precedence. |

To download a report, open the site's **⋮ → Download diagnostics** under **Settings → Devices & services → Nightscout Extended**. The integration reports whether it received status, whether it recognizes the glucose unit, which data fields are populated, and counts of forecast points and known treatment parsing issues. By default it reports only whether the integration has any parsed treatment records for this site. You can opt in to the exact treatment count for this site under [Configuration options](#configuration-options). It omits the site address, credentials, alarm thresholds, glucose and insulin values, measurement times, notes, uploader names and server-supplied text.

Home Assistant adds system and installed-integration metadata, setup timings and Repairs information. The download filename contains the HA config entry ID. Review the full file before sharing it. If you also collect debug logs, review them separately; HA setup messages can include the entry title. [Home Assistant troubleshooting](https://www.home-assistant.io/docs/configuration/troubleshooting/)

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
