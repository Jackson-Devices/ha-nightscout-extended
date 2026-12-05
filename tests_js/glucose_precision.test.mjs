import assert from "node:assert/strict";
import { setImmediate } from "node:timers/promises";
import { test } from "node:test";

const components = new Map();

function element(attributes = {}) {
  return {
    attributes, children: [], hidden: "hidden" in attributes, textContent: "",
    style: { setProperty(name, value) { this[name] = value; } },
    replaceChildren(...children) { this.children = children; },
    setAttribute(name, value) { this.attributes[name] = value; },
  };
}

// Resolve selectors against the registered card's own markup. No card methods,
// internal state, conversion helpers or chart output are replaced.
globalThis.HTMLElement = class {
  attachShadow() {
    let nodes = [];
    this.shadowRoot = {
      set innerHTML(markup) {
        const body = markup.replace(/<style>[\s\S]*?<\/style>/g, "");
        nodes = [...body.matchAll(/<([\w-]+)([^<>]*)>/g)].map(([, tag, raw]) => {
          const attrs = Object.fromEntries(
            [...raw.matchAll(/([\w-]+)(?:="([^"]*)")?/g)].map(([, name, value]) => [name, value ?? ""]),
          );
          return { tag, classes: (attrs.class ?? "").split(/\s+/), target: element(attrs) };
        });
      },
      querySelector(selector) {
        const [tag, cls] = selector.split(".");
        return nodes.find((node) =>
          (!tag || node.tag === tag) && (!cls || node.classes.includes(cls)))?.target ?? null;
      },
    };
    return this.shadowRoot;
  }
};
globalThis.customElements = { get: components.get.bind(components), define: components.set.bind(components) };
globalThis.window = globalThis;
globalThis.window.addEventListener = () => {};
globalThis.window.removeEventListener = () => {};
globalThis.document = { createElement: () => element() };
globalThis.requestAnimationFrame = () => 0;
await import("../custom_components/nightscout_extended/www/nightscout-glucose-card.js");

const MGDL = "mg/dL";
const MMOL = "mmol/L";
const GLUCOSE = "sensor.precision_glucose";
const SOURCE = "2026-01-08T12:00:03.125Z";
const OBSERVATION = Date.parse("2026-01-08T12:04:03.125Z");
const THRESHOLDS = { urgent_low: 48, low: 96, high: 183, urgent_high: 208 };
const COLOURS = {
  urgentLow: "#c62828", low: "#e8615a", inRange: "#3d9a5b", high: "#f2df74", urgentHigh: "#ef7a78",
};

const HA_MMOL_PER_MGDL = { multiply: 125n, divide: 2252n };
const NS_MMOL_PER_MGDL = { multiply: 100000n, divide: 1801559n };

function roundDecimal(value, places, { multiply = 1n, divide = 1n } = {}) {
  const [, sign, whole, fraction = ""] = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(value));
  const numerator = BigInt(sign + whole + fraction) * multiply * 10n ** BigInt(places);
  const denominator = divide * 10n ** BigInt(fraction.length);
  const remainder = numerator % denominator;
  let rounded = numerator / denominator;
  if (2n * remainder >= denominator) rounded += 1n;
  if (2n * remainder < -denominator) rounded -= 1n;
  return Number(rounded) / 10 ** places;
}

function haMmol(mgdl) {
  // Construct the binary64 state string HA Core 2026.10.4 publishes at exact
  // thresholds, where a decimal or reassociated floating-point result can be one ULP apart.
  return String(Number(mgdl) / (180.16 / 10));
}

function sensor(state, unit, attrs = {}) {
  return { state: String(state), attributes: { unit_of_measurement: unit, ...attrs } };
}

function current(state, unit, attrs = {}) {
  return sensor(state, unit, { thresholds_mgdl: THRESHOLDS, source_time: SOURCE, ...attrs });
}

function connectCard(t, { config = {}, glucose, delta, forecast, last, callWS }) {
  const Card = customElements.get("nightscout-glucose-card");
  const card = new Card();
  card.setConfig({
    entity: GLUCOSE, hours_to_show: 1, night_mode: false, show_clock: false,
    show_chart: false, show_footer: true, colour_mode: "five", ...config,
  });
  card.connectedCallback();
  t.after(() => card.disconnectedCallback());
  card.hass = {
    states: {
      [GLUCOSE]: glucose,
      ...(delta ? { "sensor.precision_glucose_change": delta } : {}),
      ...(forecast ? { "sensor.precision_forecast_in_30_minutes": forecast } : {}),
      ...(last ? { "sensor.precision_last_reading": { state: last, attributes: {} } } : {}),
    },
    callWS,
  };
  const find = (selector) => card.shadowRoot.querySelector(selector);
  return {
    find,
    text: (selector) => find(selector).textContent,
    footer: () => find(".footer").children.map(({ textContent }) => textContent),
  };
}

test("precise threshold decisions survive display rounding in both units and older entities", (t) => {
  t.mock.method(Date, "now", () => OBSERVATION);
  const cases = [
    [47.9999, COLOURS.urgentLow], [48, COLOURS.low], [48.0001, COLOURS.low],
    [95.9999, COLOURS.low], [96, COLOURS.inRange], [96.0001, COLOURS.inRange],
    [182.9999, COLOURS.inRange], [183, COLOURS.inRange], [183.0001, COLOURS.high],
    [207.9999, COLOURS.high], [208, COLOURS.high], [208.0001, COLOURS.urgentHigh],
  ];
  for (const [native, colour] of cases) {
    for (const unit of [MGDL, MMOL]) {
      for (const hasNative of [true, false]) {
        const label = `${native} canonical mg/dL in ${unit}, native attribute: ${hasNative}`;
        const attrs = hasNative ? { native_mgdl: native } : {};
        const unitPlaces = unit === MMOL ? 1 : 0;
        const ratio = unit === MMOL ? (hasNative ? NS_MMOL_PER_MGDL : HA_MMOL_PER_MGDL) : undefined;
        const expected = unit === MGDL && hasNative
          ? String(native) : roundDecimal(native, unitPlaces, ratio).toFixed(unitPlaces);
        const card = connectCard(t, { glucose: current(unit === MMOL ? haMmol(native) : native, unit, attrs) });
        assert.equal(card.find(".wrap").style["--ngc-bg"], colour, label);
        assert.equal(card.text(".value"), expected, label);
      }
    }
  }
});

test("mixed-unit scalar values round once and preserve signed changes", (t) => {
  t.mock.method(Date, "now", () => OBSERVATION);
  const cases = [
    { unit: MMOL, sibling: MGDL, change: 0.901, forecast: 181.0609, text: "+0.1", footer: "10.1" },
    { unit: MMOL, sibling: MGDL, change: -2.703, forecast: 181.0607, text: "-0.2", footer: "10.0" },
    { unit: MMOL, sibling: MGDL, change: -0.9007, forecast: 183.821, text: "+0", footer: "10.2" },
    { unit: MGDL, sibling: MMOL, change: 0.09, forecast: 10.02, text: "+2", footer: "181" },
    { unit: MGDL, sibling: MMOL, change: -0.09, forecast: 10.01, text: "-2", footer: "180" },
  ];
  for (const row of cases) {
    const output = connectCard(t, {
      glucose: current(row.unit === MMOL ? haMmol(181.058) : 181.058, row.unit),
      delta: sensor(row.change, row.sibling),
      forecast: sensor(row.forecast, row.sibling),
    });
    assert.equal(output.text(".delta"), row.text, JSON.stringify(row));
    assert.deepEqual(output.footer(), [`30 min ≈ ${row.footer}`], JSON.stringify(row));
  }

  // The half-tenth between these contracts is intentionally visible: the HA
  // fallback above uses 18.016, and a native value follows Nightscout display math.
  const native = connectCard(t, {
    glucose: current(haMmol(181.058), MMOL, { native_mgdl: 181.058 }),
    forecast: sensor(181.058, MGDL, { native_mgdl: 181.058 }),
    delta: sensor(-1, MGDL, { site_units: "mg/dl", recent_mean_mgdl: 100, previous_mean_mgdl: 101 }),
  });
  assert.equal(native.text(".value"), roundDecimal(181.058, 1, NS_MMOL_PER_MGDL).toFixed(1));
  assert.deepEqual(native.footer(), ["30 min ≈ 10.1"]);
  // Stock change with valid bucket means subtracts the separately displayed means.
  assert.equal(native.text(".delta"), "+0");
  const fallback = connectCard(t, { glucose: current(haMmol(181.058), MMOL) });
  assert.equal(fallback.text(".value"), roundDecimal(181.058, 1, HA_MMOL_PER_MGDL).toFixed(1));
  assert.notEqual(native.text(".value"), fallback.text(".value"));
});

test("zero stays numeric; missing and nonfinite states suppress stale native attributes", (t) => {
  t.mock.method(Date, "now", () => OBSERVATION);
  const zero = connectCard(t, {
    glucose: current("0", MMOL, { native_mgdl: 0 }),
    delta: sensor("0", MGDL, { native_mgdl: 0 }),
    forecast: sensor("0", MGDL, { native_mgdl: 0 }),
  });
  assert.equal(zero.text(".value"), "0.0");
  assert.equal(zero.text(".delta"), "+0");
  assert.deepEqual(zero.footer(), ["30 min ≈ 0.0"]);

  for (const invalid of ["unknown", "unavailable", "NaN", "Infinity", "-Infinity", "1e309"]) {
    const siblings = connectCard(t, {
      glucose: current("8.9", MMOL),
      delta: sensor(invalid, MGDL, { native_mgdl: 0 }),
      forecast: sensor(invalid, MGDL, { native_mgdl: 183.125 }),
    });
    assert.equal(siblings.text(".value"), "8.9", invalid);
    assert.equal(siblings.text(".delta"), "", invalid);
    assert.deepEqual(siblings.footer(), [], invalid);

    const glucose = connectCard(t, { glucose: current(invalid, MMOL, { native_mgdl: 183.125 }) });
    assert.equal(glucose.text(".value"), "---", invalid);
    assert.equal(glucose.find(".age").attributes["data-timeago"], "warn", invalid);
  }
});

test("source time controls freshness even when the separate timestamp disagrees", (t) => {
  t.mock.method(Date, "now", () => OBSERVATION);
  const old = "2026-01-08T11:44:01.750Z";
  const cases = [
    [SOURCE, old, "4 min ago", "current"],
    [old, SOURCE, "20 min ago", "warn"],
    ["bad-source-time", SOURCE, "4 min ago", "current"],
    [undefined, undefined, "no data", "warn"],
  ];
  for (const [timestamp, last, age, status] of cases) {
    const output = connectCard(t, {
      glucose: current(183, MGDL, { source_time: timestamp }),
      delta: sensor(1.875, MGDL),
      last,
    });
    assert.equal(output.text(".age"), age);
    assert.equal(output.find(".age").attributes["data-timeago"], status);
    assert.equal(output.text(".delta"), status === "current" ? "+2" : "");
    assert.match(output.find(".wrap").attributes["aria-label"], new RegExp(age));
  }
});

const at = (minutes) => OBSERVATION + minutes * 60_000;
const iso = (ms) => new Date(ms).toISOString();

function chartPaths(card) {
  return [...card.find("svg.chart").innerHTML.matchAll(/<path d="([^"]*)"/g)].map(([, path]) => path);
}

function assertPath(path, expected, minMgdl = 40) {
  const actual = [...path.matchAll(/([ML])(-?\d+\.\d+),(-?\d+\.\d+)/g)];
  assert.equal(actual.length, expected.length, path);
  for (const [index, [, command, sx, sy]] of actual.entries()) {
    const [operation, time, mgdl] = expected[index];
    const refX = 1000 * (time - at(-60)) / (at(30) - at(-60));
    const refY = (300 - mgdl) * 400 / (300 - minMgdl);
    assert.equal(command, operation, path);
    // The card projects onto a tenth of an SVG unit. Allow the half-bin plus
    // 1e-11 SVG units for arithmetic noise, independent of the glucose unit.
    assert.ok(Math.abs(Number(sx) - refX) <= 0.05000000001, `x ${sx} != ${refX} at ${iso(time)}`);
    assert.ok(Math.abs(Number(sy) - refY) <= 0.05000000001, `y ${sy} != ${refY} for ${mgdl} mg/dL`);
  }
}

test("source chart retains fractional geometry and coverage gaps across display units", async (t) => {
  t.mock.method(Date, "now", () => OBSERVATION);
  const points = [[-18, 95.9999], [-16, 183.0001], [-13, 208.009], [-10, 201.65], [-8, 9], [-7, 166.49], [-5, 163.18]];
  const histories = [];
  for (const unit of [MGDL, MMOL]) {
    const queries = [];
    const output = connectCard(t, {
      config: { show_chart: true },
      glucose: current(unit === MMOL ? haMmol(167.458) : 167.458, unit, { native_mgdl: 167.458 }),
      forecast: sensor(178.515, MGDL, {
        native_mgdl: 178.515,
        source_time: unit === MMOL ? iso(at(-5)) : SOURCE,
        forecast: [
          { time: iso(at(-1)), mgdl: 172.5 },
          { time: iso(at(10)), mgdl: 159.431 },
          { time: iso(at(25)), mgdl: 178.515 },
        ],
      }),
      callWS: async (query) => {
        queries.push(query);
        return { response: {
          unit: MGDL, status: "partial", as_of: iso(at(0)),
          readings: points.map(([when, sgv], index) => ({ id: String(index), date: at(when), sgv })).reverse(),
          missing_ranges: [{ start: at(-15), end: at(-14) }],
        } };
      },
    });
    await setImmediate();
    assert.deepEqual(queries, [{
      type: "call_service", domain: "nightscout_extended", service: "get_glucose_history",
      service_data: { entity_id: GLUCOSE, start: iso(at(-60)), end: iso(at(0)) }, return_response: true,
    }]);
    const [history, forecast] = chartPaths(output);
    assertPath(history, [
      ["M", at(-18), 95.9999], ["L", at(-16), 183.0001],
      ["M", at(-13), 208.009], ["L", at(-10), 201.65],
      ["M", at(-7), 166.49], ["L", at(-5), 163.18],
    ]);
    const future = [["M", at(10), 159.431], ["L", at(25), 178.515]];
    assertPath(forecast, unit === MMOL ? future : [
      ["M", Date.parse(SOURCE), 167.458], ["L", at(10), 159.431], ["L", at(25), 178.515],
    ]);
    assert.ok(output.footer().includes("History partial"));
    histories.push(history);
  }
  assert.equal(histories[0], histories[1]);
});

test("Recorder history uses per-point native metadata or units and breaks at unknown data", async (t) => {
  t.mock.method(Date, "now", () => OBSERVATION);
  const measured = at(-17.5);
  const rows = [
    { s: "5.3", lu: at(-17) / 1000, a: { native_mgdl: 95.9999, source_time: iso(measured) } },
    { s: "9.9875", lu: at(-16) / 1000, lc: at(-16.5) / 1000,
      a: { unit_of_measurement: MMOL, source_time: iso(at(-16.25)) } },
    { s: "9.91", lu: at(-15) / 1000, a: { unit_of_measurement: "g/L" } },
    { s: "183.0001", lu: at(-14) / 1000, a: { unit_of_measurement: MGDL, native_mgdl: "198" } },
    { s: "205.735", lu: at(-12) / 1000, a: { unit_of_measurement: MGDL, native_mgdl: 208.009 } },
    { s: "12.1", lu: at(-11) / 1000, a: {} },
    { s: "Infinity", lu: at(-10) / 1000, a: { unit_of_measurement: MGDL, native_mgdl: 179.6 } },
    { s: "unavailable", lu: at(-9) / 1000, a: { unit_of_measurement: MMOL } },
    { s: "0", lu: at(-8) / 1000, a: { unit_of_measurement: MGDL } },
    { s: "154.321", lu: at(-6) / 1000, a: { unit_of_measurement: MGDL } },
  ];
  const queries = [];
  const output = connectCard(t, {
    config: { show_chart: true },
    glucose: current(haMmol(167.458), MMOL, { native_mgdl: 167.458 }),
    callWS: async (query) => {
      queries.push(query);
      if (query.type === "call_service") throw Object.assign(new Error("Not found"), { code: "not_found" });
      return {
        [GLUCOSE]: query.minimal_response || query.no_attributes
          ? rows.map(({ s, lu }) => ({ s, lu })) : rows,
      };
    },
  });
  await setImmediate();
  assert.equal(queries.length, 2);
  assert.equal(queries[1].type, "history/history_during_period");
  assert.equal(queries[1].start_time, iso(at(-60)));
  assert.deepEqual(queries[1].entity_ids, [GLUCOSE]);
  assert.notEqual(queries[1].minimal_response, true);
  assert.notEqual(queries[1].no_attributes, true);
  assert.equal(queries[1].significant_changes_only, false);
  const [history] = chartPaths(output);
  assertPath(history, [
    ["M", measured, 95.9999], ["L", at(-16), 179.9348],
    ["M", at(-14), 183.0001], ["L", at(-12), 208.009],
    ["M", at(-8), 0], ["L", at(-6), 154.321], ["L", Date.parse(SOURCE), 167.458],
  ], 0);
});
