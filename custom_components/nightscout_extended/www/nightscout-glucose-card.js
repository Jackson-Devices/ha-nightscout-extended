/**
 * Nightscout Glucose Card: a glanceable bedside/kitchen glucose display for
 * the Nightscout Extended integration. Served and loaded by the integration;
 * use it as `type: custom:nightscout-glucose-card`.
 *
 * It finds the integration's sensors on its own (or from `entity`), colours the
 * screen by the site's Nightscout glucose ranges, dims to coloured-on-black
 * at night, and draws recent readings plus the AR2 forecast behind the number.
 * The glucose sensor supplies a separate local threshold alarm indication.
 */

export const CARD_VERSION = "0.3.3";
const PLATFORM = "nightscout_extended";
const MGDL_PER_MMOL = 18.016; // Home Assistant conversion for decoded entity states and history.
// The connected release's MMOL_TO_MGDL arrives as `site_mgdl_per_mmol` (release.py: 18 up to 14.2.4,
// 18.018018018 to 15.0.3, 18.01559 from 15.0.4); entities from older integration versions get 15.0.9's.
const NIGHTSCOUT_MGDL_PER_MMOL = 18.01559;
const siteFactor = (attrs) =>
  (Number.isFinite(attrs?.site_mgdl_per_mmol) && attrs.site_mgdl_per_mmol > 0
    ? attrs.site_mgdl_per_mmol : NIGHTSCOUT_MGDL_PER_MMOL);
const DEFAULT_THRESHOLDS = { urgent_low: 55, low: 80, high: 180, urgent_high: 260 };

// Sensor translation keys, matched within the same Nightscout device.
const KEYS = {
  glucose: "glucose",
  delta: "glucose_delta",
  trend: "glucose_trend",
  last: "last_reading",
  iob: "iob",
  cob: "cob",
  forecast: "forecast_30",
};

// Nightscout's direction pill (lib/plugins/direction.js): its dir2Char labels by direction name, "-" for any
// other name, the CGM error mark below 39, each followed by U+FE0E (text presentation) as the page renders it.
const DIRECTION_LABELS = {
  NONE: "⇼", TripleUp: "⤊", DoubleUp: "⇈", SingleUp: "↑", FortyFiveUp: "↗", Flat: "→",
  FortyFiveDown: "↘", SingleDown: "↓", DoubleDown: "⇊", TripleDown: "⤋",
  "NOT COMPUTABLE": "-", "RATE OUT OF RANGE": "⇕",
};
// The trend entity's states, for a glucose entity without the direction attribute.
const TREND_NAMES = {
  none: "NONE", triple_up: "TripleUp", double_up: "DoubleUp", single_up: "SingleUp", forty_five_up: "FortyFiveUp",
  flat: "Flat", forty_five_down: "FortyFiveDown", single_down: "SingleDown", double_down: "DoubleDown",
  triple_down: "TripleDown", not_computable: "NOT COMPUTABLE", rate_out_of_range: "RATE OUT OF RANGE",
};

// Nightscout's IOB pill: the property's display, utils.toFixed (two decimals, "0" for 0, no "-0.00"), passed
// through the connected release's sandbox.roundInsulinForDisplayFormat (`site_insulin_display`, release.py):
// Math.floor(x / 0.01) * 0.01 before 15.0.7, Math.floor(x * 100 + 1e-9) / 100 from 15.0.7 (D-3).
function insulinPill(iob, style) {
  let display = iob ? iob.toFixed(2) : "0";
  if (display === "-0.00") display = "0.00";
  const insulin = Number(display);
  return (style === "floor"
    ? Math.floor(insulin / 0.01) * 0.01
    : Math.floor(insulin * 100 + 1e-9) / 100).toFixed(2);
}

function directionPill(direction, cgmError) {
  if (typeof direction !== "string" || !direction) return "";
  const label = cgmError ? "✖" : (Object.hasOwn(DIRECTION_LABELS, direction) ? DIRECTION_LABELS[direction] : "-");
  return `${label}\ufe0e`;
}

const DAY = {
  stale: { bg: "#5f6368", fg: "#ffffff" },
  urgent_low: { bg: "#c62828", fg: "#ffffff" },
  low: { bg: "#e8615a", fg: "#ffffff" },
  in_range: { bg: "#3d9a5b", fg: "#ffffff" },
  high: { bg: "#f2df74", fg: "#1f1f1f" },
  urgent_high: { bg: "#ef7a78", fg: "#ffffff" },
};
const NIGHT_FG = {
  stale: "#8a8a8a", urgent_low: "#ff5a50", low: "#ff8a7a",
  in_range: "#f3e7a6", high: "#ffd84d", urgent_high: "#ff8a7a",
};

// Nightscout 15.0.6 current-reading paint (static/css/main.css): body { background: #000; color: #bdbdbd },
// .urgent .bgButton { color: red }, .warning .bgButton { color: yellow }, .inrange .bgButton { color: #4cff00 }.
// The class comes from lib/client/index.js sgvToColoredRange, which depends on settings.theme.
const NS_PAINT = { background: "#000000", none: "#bdbdbd", urgent: "#ff0000", warning: "#ffff00", inrange: "#4cff00" };
const LEVEL_CLASS = {
  urgent_low: "urgent", low: "warning", in_range: "inrange", high: "warning", urgent_high: "urgent",
};
const COLOUR_MODES = ["site", "three", "five", "custom_three", "custom_five"];
const CUSTOM_KEYS = {
  custom_three: ["urgent", "warning", "inrange"],
  custom_five: ["urgent_low", "low", "in_range", "high", "urgent_high"],
};

// Nightscout 15.0.6 lib/plugins/errorcodes.js code2Display; any other code shows as `${code}??`.
// lib/client/index.js updateCurrentSGV shows code 9 as an empty reading with an hourglass.
const CGM_ERROR_TEXT = { 1: "?SN", 2: "?MD", 3: "?NA", 5: "?NC", 6: "?CD", 9: "?AD", 10: "???", 12: "?RF" };

// The alarm the site's own page raises (glucose sensor site_alarm): simplealarms and AR2 together. "urgent" and
// "warning" are AR2 alarms whose forecast stays within the targets (the page titles them "Check BG").
const ALARM_LABELS = new Map([
  ["urgent_low", "Urgent low alarm"],
  ["low", "Low alarm"],
  ["high", "High alarm"],
  ["urgent_high", "Urgent high alarm"],
  ["urgent", "Urgent alarm: check BG"],
  ["warning", "Alarm: check BG"],
]);

const DEFAULT_CONFIG = {
  hours_to_show: 3,
  night_mode: true,
  night_start: 21,
  night_end: 7,
  stale_minutes: 15,
  show_chart: true,
  show_footer: true,
  show_clock: true,
  fill_screen: false,
  text_size: 100,
  colour_mode: "site",
  // Nightscout's page prints LOW from 39 up to 40 mg/dL and HIGH above 400; by default the card shows the
  // number there (owner decision E-1d). The sensor's own state is always the number.
  limit_text: false,
};

const CHART_LO = 40;   // mg/dL at the bottom of the chart
const CHART_HI = 300;  // mg/dL at the top
const FORECAST_AHEAD_MIN = 30;

/** Exposed for tests; pure functions with no DOM or hass access. */
export const logic = {
  /** The page's fixed text at the meter limits (lib/client/index.js updateCurrentSGV), else null. */
  limitText(mgdl) {
    if (!Number.isFinite(mgdl)) return null;
    if (mgdl >= 39 && mgdl < 40) return "LOW";
    if (mgdl > 400) return "HIGH";
    return null;
  },
  classify(value, ageMin, staleMin, t, thresholdDivisor = 1) {
    if (!Number.isFinite(value) || !Number.isFinite(ageMin) || ageMin > staleMin) return "stale";
    if (value < t.urgent_low / thresholdDivisor) return "urgent_low";
    if (value < t.low / thresholdDivisor) return "low";
    if (value <= t.high / thresholdDivisor) return "in_range";
    if (value <= t.urgent_high / thresholdDivisor) return "high";
    return "urgent_high";
  },
  isNight(hour, cfg) {
    if (!cfg.night_mode || cfg.night_start === cfg.night_end) return false;
    return cfg.night_start > cfg.night_end
      ? hour >= cfg.night_start || hour < cfg.night_end
      : hour >= cfg.night_start && hour < cfg.night_end;
  },
  colors(level, night) {
    return night ? { bg: "#000000", fg: NIGHT_FG[level] } : DAY[level];
  },
  /** Nightscout's range class for a card level: sgvToColoredRange semantics, including the site theme. */
  nativeClass(level, theme) {
    if (level === "stale" || theme === "default") return "";
    if (level === "in_range") return theme === "colors" ? "inrange" : "";
    return LEVEL_CLASS[level] || "";
  },
  /** Background and foreground for a level in the configured colour mode. */
  paint(level, cfg, theme, night) {
    const mode = cfg.colour_mode;
    if (mode === "five") return logic.colors(level, night);
    if (mode === "custom_five") {
      if (level === "stale") return logic.colors("stale", night);
      const colour = cfg.custom_colours[level];
      return night ? { bg: "#000000", fg: colour } : { bg: colour, fg: logic.contrast(colour) };
    }
    const cls = mode === "site" ? logic.nativeClass(level, theme) : level === "stale" ? "" : LEVEL_CLASS[level];
    const fg = !cls ? NS_PAINT.none : mode === "custom_three" ? cfg.custom_colours[cls] : NS_PAINT[cls];
    return { bg: NS_PAINT.background, fg };
  },
  /** Readable text colour on a custom background. */
  contrast(hex) {
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
      .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.4 ? "#1f1f1f" : "#ffffff";
  },
  /** Normalise a configured colour (#rgb, #rrggbb or the editor's [r, g, b]) to #rrggbb, or null if invalid. */
  hexColour(value) {
    if (Array.isArray(value) && value.length === 3
        && value.every((c) => Number.isInteger(c) && c >= 0 && c <= 255)) {
      return "#" + value.map((c) => c.toString(16).padStart(2, "0")).join("");
    }
    if (typeof value !== "string") return null;
    const text = value.trim().toLowerCase();
    if (/^#[0-9a-f]{6}$/.test(text)) return text;
    if (/^#[0-9a-f]{3}$/.test(text)) return "#" + [...text.slice(1)].map((c) => c + c).join("");
    return null;
  },
  /** Nightscout's change text (lib/plugins/bgnow.js): `(v >= 0 ? '+' : '') + v`, v rounded for the unit. */
  formatDelta(delta, mmol) {
    if (!Number.isFinite(delta)) return "";
    const v = mmol ? Math.round(delta * 10) / 10 : Math.round(delta);
    return (v >= 0 ? "+" : "") + String(v === 0 ? 0 : v);
  },
  /** Nightscout's mgdlToMMOL as a number: round(x / the release's MMOL_TO_MGDL, 1 dp). */
  nsMmol(mgdl, factor = NIGHTSCOUT_MGDL_PER_MMOL) {
    return Number((Math.round((mgdl / factor) * 10) / 10).toFixed(1));
  },
  /**
   * Change text exactly as Nightscout computes it (bgnow.js calcDelta): the server's own display when the card
   * shows the site's unit, otherwise each mean rounded to the display unit before subtracting.
   */
  deltaText(attrs, mmol, fallback) {
    const siteMmol = /mmol/i.test(attrs?.site_units || "");
    if (typeof attrs?.site_display === "string" && attrs.site_units !== undefined && siteMmol === mmol) {
      return attrs.site_display;
    }
    const recent = attrs?.recent_mean_mgdl;
    const previous = attrs?.previous_mean_mgdl;
    if (Number.isFinite(recent) && Number.isFinite(previous)) {
      const v = mmol
        ? Math.round((logic.nsMmol(recent, siteFactor(attrs)) - logic.nsMmol(previous, siteFactor(attrs))) * 10) / 10
        : Math.round(recent - previous);
      return (v >= 0 ? "+" : "") + String(v === 0 ? 0 : v);
    }
    return logic.formatDelta(fallback, mmol);
  },
  /** Minutes after which a reading is no longer current: card override, else Nightscout's Time Ago limits. */
  staleAfter(cfg, attrs) {
    if (cfg.stale_override) return cfg.stale_minutes;
    const limits = [attrs?.timeago_warn_minutes, attrs?.timeago_urgent_minutes];
    if (limits.some((v) => v !== undefined)) {
      const enabled = limits.filter((v) => Number.isFinite(v));
      return enabled.length ? Math.min(...enabled) : Infinity;
    }
    return cfg.stale_minutes;
  },
  formatAge(ageMin) {
    if (!Number.isFinite(ageMin)) return "no data";
    const m = Math.floor(ageMin);
    if (m < 1) return "now";
    if (m < 60) return `${m} min ago`;
    return `${Math.floor(m / 60)} h ago`;
  },
  thresholds(attr) {
    const out = { ...DEFAULT_THRESHOLDS };
    for (const k of Object.keys(out)) {
      const v = attr && attr[k];
      // Served values are used as served, including 0 (for example BG_LOW=0).
      if (typeof v === "number" && Number.isFinite(v)) out[k] = v;
    }
    return out;
  },
};

function num(state) {
  if (!state) return NaN;
  const v = Number(state.state);
  return Number.isFinite(v) ? v : NaN;
}

function isMmol(state) {
  return /mmol/i.test((state && state.attributes && state.attributes.unit_of_measurement) || "");
}

function canonicalMgdl(state) {
  const value = num(state);
  if (!Number.isFinite(value)) return NaN;
  const native = state && state.attributes && state.attributes.native_mgdl;
  if (Number.isFinite(native)) return native;
  return value * (isMmol(state) ? MGDL_PER_MMOL : 1);
}

function displayGlucose(state, mmol, factor = siteFactor(state?.attributes)) {
  const value = num(state);
  if (!Number.isFinite(value)) return NaN;
  const native = state.attributes?.native_mgdl;
  if (Number.isFinite(native)) return mmol ? native / factor : native;

  if (isMmol(state) === mmol) return value;
  return mmol ? value / MGDL_PER_MMOL : value * MGDL_PER_MMOL;
}

function formatGlucose(value, mmol) {
  return mmol ? (Math.round(value * 10) / 10).toFixed(1) : String(Math.round(value));
}

/** The main reading as Nightscout's scaleBg prints it: mg/dL unrounded, mmol/L by mgdlToMMOL. */
function readingText(state, mmol) {
  const native = state.attributes?.native_mgdl;
  if (Number.isFinite(native) && Number.isFinite(num(state))) {
    return mmol ? logic.nsMmol(native, siteFactor(state.attributes)).toFixed(1) : String(native);
  }
  const displayed = displayGlucose(state, mmol);
  return Number.isFinite(displayed) ? formatGlucose(displayed, mmol) : "---";
}

function glucoseTimeMs(glucose, last) {
  const source = glucose && glucose.attributes && glucose.attributes.source_time;
  const sourceMs = source === undefined || source === null || source === ""
    ? NaN : new Date(source).getTime();
  if (Number.isFinite(sourceMs)) return sourceMs;
  return last ? new Date(last.state).getTime() : NaN;
}

class NightscoutGlucoseCard extends HTMLElement {
  static getStubConfig() {
    return {};
  }

  static getConfigForm() {
    return {
      schema: [
        {
          name: "entity",
          selector: { entity: { filter: { integration: PLATFORM, domain: "sensor", device_class: "blood_glucose_concentration" } } },
        },
        { name: "name", selector: { text: {} } },
        { name: "fill_screen", selector: { boolean: {} } },
        { name: "hours_to_show", selector: { number: { min: 1, max: 24, mode: "box" } } },
        { name: "text_size", selector: { number: { min: 50, max: 300, step: 10, mode: "slider", unit_of_measurement: "%" } } },
        {
          name: "colour_mode",
          selector: { select: { mode: "dropdown", options: [
            { value: "site", label: "Site theme (matches Nightscout)" },
            { value: "three", label: "Nightscout 3 colours" },
            { value: "five", label: "Card 5 colours" },
            { value: "custom_three", label: "Custom 3 colours" },
            { value: "custom_five", label: "Custom 5 colours" },
          ] } },
        },
        {
          name: "",
          type: "expandable",
          title: "Custom colours (used only by the custom modes)",
          schema: [
            ...CUSTOM_KEYS.custom_three.map((key) => ({ name: `colour_${key}`, selector: { color_rgb: {} } })),
            ...CUSTOM_KEYS.custom_five.map((key) => ({ name: `colour_${key}`, selector: { color_rgb: {} } })),
          ],
        },
        {
          name: "",
          type: "grid",
          schema: [
            { name: "show_chart", selector: { boolean: {} } },
            { name: "show_footer", selector: { boolean: {} } },
            { name: "show_clock", selector: { boolean: {} } },
            { name: "limit_text", selector: { boolean: {} } },
            { name: "night_mode", selector: { boolean: {} } },
            { name: "night_start", selector: { number: { min: 0, max: 23, mode: "box", unit_of_measurement: "h" } } },
            { name: "night_end", selector: { number: { min: 0, max: 23, mode: "box", unit_of_measurement: "h" } } },
          ],
        },
      ],
      computeLabel: (s) => ({
        entity: "Glucose sensor (optional; found automatically)",
        name: "Name shown at the top",
        fill_screen: "Fill the screen (for a panel view on a kiosk)",
        hours_to_show: "Hours of history in the chart",
        text_size: "Size of the clock, age, name and IOB / COB line",
        colour_mode: "Colours",
        colour_urgent: "Custom 3: urgent",
        colour_warning: "Custom 3: warning",
        colour_inrange: "Custom 3: in range",
        colour_urgent_low: "Custom 5: urgent low",
        colour_low: "Custom 5: low",
        colour_in_range: "Custom 5: in range",
        colour_high: "Custom 5: high",
        colour_urgent_high: "Custom 5: urgent high",
        show_chart: "Chart",
        show_footer: "IOB / COB / forecast line",
        show_clock: "Clock",
        limit_text: "LOW / HIGH at the meter limits, as Nightscout shows",
        night_mode: "Dim at night",
        night_start: "Night starts",
        night_end: "Night ends",
      })[s.name],
    };
  }

  setConfig(config) {
    if (!config || typeof config !== "object") throw new Error("Invalid configuration");
    const cfg = { ...DEFAULT_CONFIG, ...config };
    // An explicit stale_minutes overrides the site's Nightscout Time Ago limits.
    cfg.stale_override = config.stale_minutes !== undefined && config.stale_minutes !== null;
    for (const key of ["hours_to_show", "night_start", "night_end", "stale_minutes", "text_size"]) {
      cfg[key] = Number(cfg[key]);
      if (!Number.isFinite(cfg[key])) throw new Error(`${key} must be a number`);
    }
    if (typeof cfg.limit_text !== "boolean") throw new Error("limit_text must be true or false");
    cfg.hours_to_show = Math.min(48, Math.max(1, cfg.hours_to_show));
    cfg.text_size = Math.min(400, Math.max(25, cfg.text_size));
    if (!COLOUR_MODES.includes(cfg.colour_mode)) {
      throw new Error(`colour_mode must be one of: ${COLOUR_MODES.join(", ")}`);
    }
    cfg.custom_colours = {};
    if (CUSTOM_KEYS[cfg.colour_mode]) {
      const problems = [];
      for (const key of CUSTOM_KEYS[cfg.colour_mode]) {
        const option = `colour_${key}`;
        const colour = logic.hexColour(cfg[option]);
        if (cfg[option] === undefined || cfg[option] === null || cfg[option] === "") problems.push(`${option} is missing`);
        else if (!colour) problems.push(`${option} must be a colour like #33aa55`);
        else cfg.custom_colours[key] = colour;
      }
      if (problems.length) throw new Error(`colour_mode ${cfg.colour_mode}: ${problems.join("; ")}`);
    }
    this._config = cfg;
    this._history = { t: 0, key: null, pts: [], busy: false };
    if (this._root) this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._ids = this._findEntities();
    this._fetchHistory();
    this._render();
  }

  connectedCallback() {
    if (!this._root) this._build();
    this._timer = setInterval(() => this._render(), 20000); // clock, age, night switch
    this._onResize = () => this._render();
    window.addEventListener("resize", this._onResize);
    // After layout, so a fill_screen card can measure where it starts.
    requestAnimationFrame(() => this._render());
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    clearTimeout(this._alarmTimer);
    window.removeEventListener("resize", this._onResize);
  }

  getCardSize() {
    return 6;
  }

  getGridOptions() {
    return { columns: 12, rows: 6, min_columns: 6, min_rows: 4 };
  }

  // ---- entities ---------------------------------------------------------

  _findEntities() {
    const hass = this._hass;
    if (!hass) return {};
    const reg = hass.entities || {};
    let glucoseId = this._config.entity;
    if (!glucoseId) {
      glucoseId = Object.keys(reg).find(
        (id) => reg[id].platform === PLATFORM && reg[id].translation_key === KEYS.glucose
      );
    }
    if (!glucoseId) {
      // No registry info: only this integration's glucose sensor carries thresholds_mgdl.
      glucoseId = Object.keys(hass.states).find(
        (id) => id.startsWith("sensor.") && hass.states[id].attributes && hass.states[id].attributes.thresholds_mgdl
      );
    }
    if (!glucoseId) return {};

    const ids = { glucose: glucoseId };
    const device = reg[glucoseId] && reg[glucoseId].device_id;
    const siblings = device
      ? Object.keys(reg).filter((id) => reg[id].device_id === device && reg[id].platform === PLATFORM)
      : [];
    const base = glucoseId.replace(/_glucose$/, "");
    for (const [name, key] of Object.entries(KEYS)) {
      if (name === "glucose") continue;
      const byKey = siblings.find((id) => reg[id].translation_key === key);
      // Fall back to the default entity IDs when the registry has no translation keys.
      const guess = `${base}_${{ delta: "glucose_change", trend: "glucose_trend", last: "last_reading",
        iob: "insulin_on_board", cob: "carbs_on_board", forecast: "forecast_in_30_minutes" }[name]}`;
      ids[name] = byKey || (hass.states[guess] ? guess : undefined);
    }
    return ids;
  }

  _state(name) {
    const id = this._ids && this._ids[name];
    return id && this._hass ? this._hass.states[id] : undefined;
  }

  // ---- history ----------------------------------------------------------

  _fetchHistory() {
    const h = this._history;
    const id = this._ids && this._ids.glucose;
    if (!this._config.show_chart || !id || !this._hass || !this._hass.callWS || h.busy) return;
    const last = this._state("last");
    const key = `${id}|${last ? last.state : ""}|${this._config.hours_to_show}`;
    if (key === h.key && Date.now() - h.t < 60000) return;
    h.busy = true;
    const mmol = isMmol(this._state("glucose"));
    this._hass
      .callWS({
        type: "history/history_during_period",
        start_time: new Date(Date.now() - this._config.hours_to_show * 3600000).toISOString(),
        entity_ids: [id],
        minimal_response: true,
        no_attributes: true,
        significant_changes_only: false,
      })
      .then((r) => {
        h.pts = ((r && r[id]) || [])
          .map((p) => [(p.lu || p.last_updated_ts || 0) * 1000, Number(p.s) * (mmol ? MGDL_PER_MMOL : 1)])
          .filter((p) => p[0] > 0 && Number.isFinite(p[1]));
        h.key = key;
      })
      .catch(() => {})
      .finally(() => {
        h.t = Date.now();
        h.busy = false;
        this._render();
      });
  }

  // ---- DOM --------------------------------------------------------------

  _build() {
    this._root = this.attachShadow({ mode: "open" });
    this._root.innerHTML = `
      <style>
        :host { display: block; height: 100%; }
        ha-card { display: block; height: 100%; overflow: hidden; position: relative; border: none; }
        .wrap {
          container-type: size; position: relative; box-sizing: border-box;
          /* An explicit width keeps aspect-ratio from deriving the width from a stretched
             height (e.g. in a horizontal stack in portrait), which pushed it off the side. */
          width: 100%; height: 100%; min-height: 200px; aspect-ratio: 16 / 10;
          display: grid; grid-template-rows: auto 1fr auto auto auto;
          padding: 3cqh 3cqw 2cqh;
          background: var(--ngc-bg); color: var(--ngc-fg);
          font-family: var(--ngc-font, var(--ha-font-family-body, Roboto, system-ui, sans-serif));
          transition: background 0.6s ease, color 0.6s ease;
        }
        svg.chart { position: absolute; left: 0; right: 0; top: 12%; bottom: 14%; width: 100%; height: 74%;
          pointer-events: none; }
        .top, .mid, .alarm, .bar, .footer { position: relative; z-index: 1; }
        .top { display: grid; grid-template-columns: 1fr auto 1fr; align-items: center;
          font-size: calc(max(12px, min(5cqh, 3.2cqw)) * var(--ngc-text-scale, 1)); }
        .clock, .age { opacity: 0.85; }
        .age { justify-self: end; }
        .name { font-size: 1.6em; font-weight: 500; text-align: center; white-space: nowrap;
          overflow: hidden; text-overflow: ellipsis; }
        .mid { display: flex; align-items: center; justify-content: center; gap: 2cqw; min-height: 0; }
        .value { font-size: min(56cqh, 36cqw); line-height: 1; letter-spacing: -0.02em;
          font-variant-numeric: tabular-nums; }
        .side { display: flex; flex-direction: column; align-items: flex-start; line-height: 1; }
        .arrow { font-size: min(22cqh, 14cqw); }
        .delta { font-size: min(14cqh, 9cqw); }
        .alarm { justify-self: center; padding: 0.18em 0.7em; border: 1px solid currentColor;
          border-radius: 999px; font-weight: 600;
          font-size: calc(max(12px, min(5cqh, 3.2cqw)) * var(--ngc-text-scale, 1)); }
        .bar { justify-self: center; width: 70%; height: min(2.4cqh, 14px); margin: 1cqh 0 1.6cqh;
          border-radius: 999px; background: color-mix(in srgb, var(--ngc-fg) 25%, transparent); }
        .fill { height: 100%; border-radius: inherit; background: var(--ngc-fg); transition: width 0.6s ease; }
        .footer { justify-self: center; font-size: calc(max(11px, min(4cqh, 2.8cqw)) * var(--ngc-text-scale, 1)); opacity: 0.8; white-space: nowrap; }
        .footer span + span::before { content: "·"; margin: 0 0.9em; }
        .missing { padding: 16px; }
        [hidden] { display: none !important; }
      </style>
      <ha-card>
        <div class="wrap" role="img">
          <svg class="chart" viewBox="0 0 1000 400" preserveAspectRatio="none" aria-hidden="true"></svg>
          <div class="top"><span class="clock"></span><span class="name"></span><span class="age"></span></div>
          <div class="mid"><span class="value"></span><div class="side"><span class="arrow"></span><span class="delta"></span></div></div>
          <div class="alarm" hidden></div>
          <div class="bar"><div class="fill"></div></div>
          <div class="footer"></div>
        </div>
        <div class="missing" hidden>Nightscout Extended glucose sensor not found. Set <code>entity</code> on the card.</div>
      </ha-card>`;
    const $ = (s) => this._root.querySelector(s);
    this._el = {
      card: $("ha-card"), wrap: $(".wrap"), chart: $("svg.chart"), clock: $(".clock"), name: $(".name"),
      age: $(".age"), value: $(".value"), arrow: $(".arrow"), delta: $(".delta"), bar: $(".bar"),
      fill: $(".fill"), footer: $(".footer"), alarm: $(".alarm"), missing: $(".missing"),
    };
  }

  _render() {
    if (!this._root || !this._config) return;
    const el = this._el;
    const cfg = this._config;
    const g = this._state("glucose");
    el.wrap.hidden = !g;
    el.missing.hidden = !!g;
    clearTimeout(this._alarmTimer);
    if (!g || !this._hass) {
      el.alarm.hidden = true;
      el.alarm.textContent = "";
      return;
    }

    const mmol = isMmol(g);
    const errorCode = g.attributes?.cgm_error_code;
    const hasError = Number.isInteger(errorCode);
    const value = num(g);
    // A newest raw CGM error code is what Nightscout displays and classifies (updateCurrentSGV).
    const mgdl = hasError ? errorCode : canonicalMgdl(g);
    const last = this._state("last");
    const lastMs = glucoseTimeMs(g, last);
    const now = Date.now();
    const ageMin = (now - lastMs) / 60000;
    const t = logic.thresholds(g.attributes && g.attributes.thresholds_mgdl);
    // Compare in the stored unit to avoid a floating-point round trip.
    const mmolFallback = !hasError && mmol && Number.isFinite(mgdl) && !Number.isFinite(g.attributes?.native_mgdl);
    const comparisonValue = mmolFallback ? value : mgdl;
    const comparisonDivisor = mmolFallback ? MGDL_PER_MMOL : 1;
    const staleAfter = logic.staleAfter(cfg, g.attributes);
    const level = logic.classify(comparisonValue, ageMin, staleAfter, t, comparisonDivisor);
    const stale = level === "stale";
    const night = logic.isNight(new Date().getHours(), cfg);
    const theme = g.attributes?.site_theme;
    const themeMissing = cfg.colour_mode === "site" && typeof theme !== "string";
    const c = logic.paint(themeMissing ? "stale" : level, cfg, theme, night);

    el.wrap.style.setProperty("--ngc-bg", c.bg);
    el.wrap.style.setProperty("--ngc-fg", c.fg);
    el.wrap.style.setProperty("--ngc-text-scale", String(cfg.text_size / 100));
    this._sizeCard();

    el.clock.textContent = cfg.show_clock
      ? new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }).replace(/\s?[AP]M$/i, "")
      : "";
    el.name.textContent = cfg.name || "";
    el.age.textContent = logic.formatAge(ageMin);

    const limit = cfg.limit_text && !hasError && Number.isFinite(g.attributes?.native_mgdl)
      ? logic.limitText(g.attributes.native_mgdl) : null;
    el.value.textContent = hasError
      ? (errorCode === 9 ? "" : CGM_ERROR_TEXT[errorCode] || `${errorCode}??`)
      : limit || readingText(g, mmol);

    const alarmUntil = Date.parse(g.attributes?.site_alarm_until);
    const alarm = !stale && alarmUntil > now ? ALARM_LABELS.get(g.attributes?.site_alarm) : undefined;
    el.alarm.hidden = !alarm;
    el.alarm.textContent = alarm || "";
    if (alarm && this.isConnected) {
      this._alarmTimer = setTimeout(() => this._render(), Math.min(alarmUntil - now, 2147483647));
    }
    const trend = this._state("trend");
    const direction = g.attributes && "direction" in g.attributes
      ? g.attributes.direction : TREND_NAMES[trend ? trend.state : ""];
    // The page marks a newest SGV below 39 as a CGM error (direction.updateVisualisation, lastSGVMgdl() < 39).
    el.arrow.textContent = stale ? "" : directionPill(direction, hasError && errorCode < 39);
    const deltaState = this._state("delta");
    el.delta.textContent = stale || !deltaState || !Number.isFinite(num(deltaState))
      ? "" : logic.deltaText(deltaState.attributes, mmol, displayGlucose(deltaState, mmol));
    const barSpan = Number.isFinite(staleAfter) ? staleAfter : cfg.stale_minutes;
    const pct = Number.isFinite(ageMin) ? Math.max(0, Math.min(100, 100 - (ageMin / barSpan) * 100)) : 0;
    el.fill.style.width = `${pct}%`;

    el.footer.hidden = !cfg.show_footer;
    if (cfg.show_footer) {
      const parts = [];
      if (stale) parts.push("⚠ No recent reading");
      if (themeMissing) parts.push("⚠ Site theme unavailable: update the integration or pick a colour mode");
      const iob = num(this._state("iob"));
      const cob = num(this._state("cob"));
      const fc = displayGlucose(this._state("forecast"), mmol, siteFactor(g.attributes));
      if (Number.isFinite(iob)) parts.push(`IOB ${insulinPill(iob, g.attributes?.site_insulin_display)} U`);
      // Nightscout's COB pill (lib/plugins/cob.js updateVisualisation): Math.round(cob * 10) / 10.
      if (Number.isFinite(cob)) parts.push(`COB ${Math.round(cob * 10) / 10} g`);
      if (Number.isFinite(fc) && !stale) parts.push(`30 min ≈ ${formatGlucose(fc, mmol)}`);
      el.footer.replaceChildren(...parts.map((p) => Object.assign(document.createElement("span"), { textContent: p })));
    }

    const readingLabel = limit ? limit : `${el.value.textContent} ${mmol ? "mmol/L" : "mg/dL"}`;
    const alarmLabel = alarm ? `, ${alarm}` : "";
    el.wrap.setAttribute(
      "aria-label",
      stale ? `No recent glucose reading (${el.age.textContent})`
        : `Glucose ${readingLabel}, ${el.delta.textContent}, ${el.age.textContent}${alarmLabel}`
    );

    el.chart.style.display = cfg.show_chart ? "" : "none";
    if (cfg.show_chart) this._drawChart(c.fg, t, stale ? null : [lastMs, mgdl]);
  }

  _sizeCard() {
    const card = this._el.card;
    if (!this._config.fill_screen) {
      card.style.height = "";
      card.style.borderRadius = "";
      this._el.wrap.style.aspectRatio = "";
      return;
    }
    // Fill from where the card starts to the bottom of the screen, header or not.
    const r = this.getBoundingClientRect();
    const top = r.width || r.height ? Math.max(0, Math.round(r.top + window.scrollY)) : null;
    card.style.height = top === null ? "calc(100vh - var(--header-height, 0px))" : `calc(100dvh - ${top}px)`;
    card.style.borderRadius = "0";
    this._el.wrap.style.aspectRatio = "auto";
  }

  _drawChart(col, t, current) {
    const now = Date.now();
    const t0 = now - this._config.hours_to_show * 3600000;
    const t1 = now + FORECAST_AHEAD_MIN * 60000;
    const X = (ms) => (((ms - t0) / (t1 - t0)) * 1000).toFixed(1);
    const pts = this._history.pts.filter((p) => p[0] >= t0);
    if (current && Number.isFinite(current[0]) && Number.isFinite(current[1])
        && (!pts.length || current[0] > pts[pts.length - 1][0])) pts.push(current);

    const fc = this._state("forecast")?.attributes?.forecast;
    const forecast = current && pts.length && Array.isArray(fc)
      ? fc.map((p) => [new Date(p.time).getTime(), Number(p.mgdl)])
        .filter(([time, mgdl]) => Number.isFinite(time) && Number.isFinite(mgdl))
      : [];

    // Keep the default chart scale whenever the visible data and target fit.
    let lo = Math.min(CHART_LO, t.low, t.high);
    let hi = Math.max(CHART_HI, t.low, t.high);
    for (const [time, mgdl] of pts.concat(forecast)) {
      if (time < t0 || time > t1 || !Number.isFinite(mgdl)) continue;
      lo = Math.min(lo, mgdl);
      hi = Math.max(hi, mgdl);
    }
    const Y = (v) => ((1 - (Math.min(hi, Math.max(lo, v)) - lo) / (hi - lo)) * 400).toFixed(1);
    const line = pts.map(([time, mgdl], i) => `${i ? "L" : "M"}${X(time)},${Y(mgdl)}`).join("");

    let fline = "";
    if (forecast.length) {
      const lastPt = pts[pts.length - 1];
      fline = `M${X(lastPt[0])},${Y(lastPt[1])}` +
        forecast.map(([time, mgdl]) => `L${X(time)},${Y(mgdl)}`).join("");
    }
    const dash = 'vector-effect="non-scaling-stroke"';
    this._el.chart.innerHTML = `
      <rect x="0" y="${Y(t.high)}" width="1000" height="${Y(t.low) - Y(t.high)}" fill="${col}" opacity="0.18"/>
      <line x1="0" x2="1000" y1="${Y(t.high)}" y2="${Y(t.high)}" stroke="${col}" stroke-opacity="0.5" stroke-width="2" stroke-dasharray="10 8" ${dash}/>
      <line x1="0" x2="1000" y1="${Y(t.low)}" y2="${Y(t.low)}" stroke="${col}" stroke-opacity="0.5" stroke-width="2" stroke-dasharray="10 8" ${dash}/>
      <line x1="${X(now)}" x2="${X(now)}" y1="0" y2="400" stroke="${col}" stroke-opacity="0.15" stroke-dasharray="4 6" ${dash}/>
      <path d="${line}" fill="none" stroke="${col}" stroke-opacity="0.35" stroke-width="4" stroke-linejoin="round" stroke-linecap="round" ${dash}/>
      <path d="${fline}" fill="none" stroke="${col}" stroke-opacity="0.3" stroke-width="3" stroke-dasharray="2 8" stroke-linecap="round" ${dash}/>`;
  }
}

if (!customElements.get("nightscout-glucose-card")) {
  customElements.define("nightscout-glucose-card", NightscoutGlucoseCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "nightscout-glucose-card",
    name: "Nightscout Glucose",
    description: "Large glucose display with trend, history chart and night mode (Nightscout Extended).",
    preview: true,
    documentationURL: "https://github.com/aperetti/ha-nightscout-extended#glucose-card",
  });
  console.info(`%c NIGHTSCOUT-GLUCOSE-CARD %c ${CARD_VERSION} `, "color:#fff;background:#3d9a5b", "");
}
