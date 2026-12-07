// Drive stock Nightscout's own web page and the glucose card in a real Chromium, for test_rendered_page.py.
//
// Long-running: one JSON command per stdin line, one JSON reply per stdout line ({ ok, ... } or { error }).
//   { op: "open", base, card, timezone }   open the stock page twice and a blank page holding the card
//       "alarms" page: the site's own alarm settings (all on by default), sound muted with ?mute=true
//       "paint" page: every alarm switched off in the browser's own settings (localStorage, as the page's
//                     settings drawer saves them), so the range colour is never held by an alarm
//       The card page runs in `timezone`, chosen by the caller so the card's local time is daytime.
//   { op: "mark" }                          remember how many data updates each page has received
//   { op: "observe", text }                 wait until both pages received a data update after the mark and
//                                           show `text` (null: any), then report what each page displays
//   { op: "cleared" }                       wait until the alarms page no longer shows an alarm
//   { op: "cardpage", card, timezone }       open only the blank page holding the card (no stock page)
//   { op: "card", states, config? }         render the card with these Home Assistant states and report it
//   { op: "pills", base, expect }           open a fresh stock page (its own browser context, alarms off) once the
//                                           server holds the data under test, wait for the pills of the plugins in
//                                           `expect`, and report every pill: classes, label and value text
//   { op: "holds", treatments, mbgs }      wait until the alarms page's own data (sent by its server, from the data the
//                                           server holds in memory) has a treatment of each { eventType, mills } and a
//                                           meter BG at each of the `mbgs` times
//   { op: "close" }
// Colours are what the browser computed (getComputedStyle), behind the reading and of its text.
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";

const require = createRequire(process.env.PLAYWRIGHT_MODULE_DIR ? `${process.env.PLAYWRIGHT_MODULE_DIR}/` : import.meta.url);
const { chromium } = require("playwright");

const ALARM_SETTINGS = ["alarmUrgentHigh", "alarmHigh", "alarmLow", "alarmUrgentLow", "alarmTimeagoWarn",
  "alarmTimeagoUrgent", "alarmPumpBatteryLow"];

// Record the page's socket traffic from the start of every load: the stock client connects its sockets in
// init(), so poll until they exist and subscribe once. The server emits a reading's alarm events before its
// dataUpdate (lib/server/websocket.js), so after a data update the alarm state for that data is final.
const INSTRUMENT = `(() => {
  window.__parity = { updates: 0, alarms: [] };
  const hook = setInterval(() => {
    const client = window.Nightscout && window.Nightscout.client;
    if (!client || !client.socket) return;
    clearInterval(hook);
    client.socket.on("dataUpdate", () => { window.__parity.updates += 1; });
    // Releases before the /alarm namespace (14.1.0) send alarms on the data socket.
    const alarms = client.alarmSocket || client.socket;
    for (const name of ["alarm", "urgent_alarm", "clear_alarm"]) {
      alarms.on(name, (notify) => window.__parity.alarms.push(
        { event: name, level: notify && notify.level, title: notify && notify.title, group: notify && notify.group }));
    }
  }, 5);
})();`;

// What the browser shows: the text, the computed colours behind and of it, and the page's alarm classes.
function effectiveColours(element) {
  const transparent = (colour) => colour === "transparent" || /^rgba\(.*,\s*0\)$/.test(colour);
  let background = "rgba(0, 0, 0, 0)";
  for (let node = element; node; node = node.parentElement || (node.getRootNode && node.getRootNode().host)) {
    const colour = getComputedStyle(node).backgroundColor;
    if (!transparent(colour)) { background = colour; break; }
  }
  return { background, foreground: getComputedStyle(element).color };
}

let browser;
const pages = {};
let card;
let marks = {};

async function stockPage(context, base, paint) {
  if (paint) {
    await context.addInitScript((names) => {
      for (const name of names) localStorage.setItem(name, "false");
    }, ALARM_SETTINGS);
  }
  await context.addInitScript(INSTRUMENT);
  const page = await context.newPage();
  const consoleLines = [];
  page.on("console", (message) => consoleLines.push(message.text().slice(0, 200)));
  page.on("framenavigated", (frame) => frame === page.mainFrame() && consoleLines.push(`navigated to ${frame.url()}`));
  await page.goto(`${base}/?mute=true`, { waitUntil: "load" });
  // The stock client reloads itself once on the browser's "online" event (static/js/client.js); wait for the
  // page that stays, with its sockets subscribed and the current reading drawn.
  await page.waitForTimeout(3000);
  try {
    await page.waitForFunction(() => window.__parity && window.Nightscout && window.Nightscout.client.socket
      && document.querySelector(".currentBG"), null, { timeout: 60000 });
  } catch (error) {
    throw new Error(`the stock page did not open (now at ${page.url()}): ${error.message}\n`
      + consoleLines.slice(0, 40).join("\n"));
  }
  return page;
}

async function readPage(page) {
  return page.evaluate((effective) => {
    const colours = new Function(`return (${effective})`)();
    const current = document.querySelector(".currentBG");
    const container = document.querySelector(".container") || document.querySelector("#container");
    const classes = container.className.split(/\s+/).filter(Boolean);
    return {
      text: current.textContent,
      latest: window.Nightscout.client.latestSGV ? window.Nightscout.client.latestSGV.mgdl : null,
      paint: colours(current),
      classes,
      alarms: window.__parity.alarms.splice(0),
      updates: window.__parity.updates,
      thresholds: window.Nightscout.client.settings.thresholds,
      theme: window.Nightscout.client.settings.theme,
      alarmSettings: Object.fromEntries(["alarmUrgentHigh", "alarmHigh", "alarmLow", "alarmUrgentLow"]
        .map((name) => [name, window.Nightscout.client.settings[name]])),
    };
  }, effectiveColours.toString());
}

async function openCard(cardPath, timezone) {
  const cardContext = await browser.newContext({ timezoneId: timezone });
  card = await cardContext.newPage();
  await card.setContent("<!doctype html><html><body></body></html>");
  await card.addScriptTag({ content: readFileSync(cardPath, "utf8"), type: "module" });
  await card.waitForFunction(() => customElements.get("nightscout-glucose-card"));
}

const commands = {
  async open({ base, card: cardPath, timezone }) {
    browser = await chromium.launch(process.env.PARITY_CHROMIUM ? { executablePath: process.env.PARITY_CHROMIUM } : {});
    pages.alarms = await stockPage(await browser.newContext(), base, false);
    pages.paint = await stockPage(await browser.newContext(), base, true);
    await openCard(cardPath, timezone);
    return { alarms: await readPage(pages.alarms), paint: await readPage(pages.paint) };
  },
  async cardpage({ card: cardPath, timezone }) {
    browser ??= await chromium.launch(process.env.PARITY_CHROMIUM ? { executablePath: process.env.PARITY_CHROMIUM } : {});
    await openCard(cardPath, timezone);
    return {};
  },
  async mark() {
    marks = {};
    for (const [name, page] of Object.entries(pages)) {
      marks[name] = await page.evaluate(() => { window.__parity.alarms.length = 0; return window.__parity.updates; });
    }
    return {};
  },
  async observe({ text }) {
    const out = {};
    for (const [name, page] of Object.entries(pages)) {
      await page.waitForFunction(({ mark, text }) => window.__parity.updates > mark
        && (text === null || document.querySelector(".currentBG").textContent === text),
      { mark: marks[name], text }, { timeout: 30000 });
      out[name] = await readPage(page);
    }
    return out;
  },
  async cleared() {
    // Deleting data sends pages no dataUpdate; the server clears a raised alarm with clear_alarm once its data
    // no longer raises it. Wait for the alarms page to stop alarming.
    try {
      await pages.alarms.waitForFunction(() => {
        const container = document.querySelector(".container") || document.querySelector("#container");
        return !container.classList.contains("alarming");
      }, null, { timeout: 30000 });
    } catch (error) {
      throw new Error(`the page kept its alarm after the data was deleted: ${error.message}`);
    }
    return { alarms: await readPage(pages.alarms) };
  },
  async card({ states, config }) {
    return card.evaluate(({ states, config, effective }) => {
      const colours = new Function(`return (${effective})`)();
      document.body.replaceChildren();
      const element = document.createElement("nightscout-glucose-card");
      element.setConfig({ entity: "sensor.parity_glucose", show_chart: false, show_footer: false,
        show_clock: false, ...config });
      document.body.append(element);
      element.hass = { states };
      const root = element.shadowRoot;
      const value = root.querySelector(".value");
      const alarm = root.querySelector(".alarm");
      return {
        text: value.textContent,
        paint: colours(value),
        alarm: alarm && !alarm.hidden ? alarm.textContent : null,
        footer: [...root.querySelectorAll(".footer span")].map((span) => span.textContent),
        hour: new Date().getHours(),
      };
    }, { states, config: config ?? {}, effective: effectiveColours.toString() });
  },
  async pills({ base, expect }) {
    browser ??= await chromium.launch(process.env.PARITY_CHROMIUM ? { executablePath: process.env.PARITY_CHROMIUM } : {});
    const context = await browser.newContext();
    try {
      const page = await stockPage(context, base, true);
      try {
        await page.waitForFunction((names) => names.every((name) => document.querySelector(`span.pill.${name}`)),
          expect, { timeout: 30000 });
      } catch (error) {
        const present = await page.evaluate(() => [...document.querySelectorAll("span.pill")].map((p) => p.className));
        throw new Error(`the page did not show the pills ${expect.join(", ")} (it shows ${present.join("; ")}): `
          + error.message);
      }
      // Plugins redraw once a second at most (lib/client/index.js updatePlugins); let the last redraw land.
      await page.waitForTimeout(1500);
      return {
        pills: await page.evaluate(() => [...document.querySelectorAll("span.pill")].map((pill) => ({
          classes: pill.className.split(/\s+/).filter(Boolean),
          label: pill.querySelector("label") ? pill.querySelector("label").textContent : null,
          // pluginbase.js updatePillText hides the value (jQuery toggle) when the plugin gives none.
          value: pill.querySelector("em") && pill.querySelector("em").style.display !== "none"
            ? pill.querySelector("em").textContent : null,
          text: pill.textContent,
        }))),
      };
    } finally {
      await context.close();
    }
  },
  async holds({ treatments, mbgs }) {
    try {
      await pages.alarms.waitForFunction(({ treatments, mbgs }) => {
        const ddata = window.Nightscout.client.ddata;
        return treatments.every((want) => (ddata.treatments || []).some((row) => row.eventType === want.eventType
          && row.mills === want.mills))
          && mbgs.every((mills) => (ddata.mbgs || []).some((row) => row.mills === mills));
      }, { treatments, mbgs }, { timeout: 30000 });
    } catch (error) {
      const held = await pages.alarms.evaluate(() => ({
        treatments: (window.Nightscout.client.ddata.treatments || []).map((row) => [row.eventType, row.mills]),
        mbgs: (window.Nightscout.client.ddata.mbgs || []).map((row) => row.mills),
      }));
      throw new Error(`the page's data never held ${JSON.stringify({ treatments, mbgs })}: it holds `
        + `${JSON.stringify(held)}: ${error.message}`);
    }
    return {};
  },
  async close() {
    await browser?.close();
    return {};
  },
};

const lines = createInterface({ input: process.stdin });
for await (const line of lines) {
  if (!line.trim()) continue;
  let reply;
  try {
    const command = JSON.parse(line);
    reply = { ok: true, ...(await commands[command.op](command)) };
  } catch (error) {
    reply = { error: String(error && error.stack || error) };
  }
  process.stdout.write(`${JSON.stringify(reply)}\n`);
  if (reply.ok && line.includes('"close"')) break;
}
