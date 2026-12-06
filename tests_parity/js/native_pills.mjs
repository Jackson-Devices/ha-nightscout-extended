// Nightscout's own IOB and COB pills (lib/plugins/iob.js and cob.js updateVisualisation), from the release's source.
// Input (stdin JSON): { lib, now, iob: [numbers], cob: [numbers] }
// Output: { iob: [{ served, pill }], cob: [{ served, pill }] }
//   IOB: each number is uploaded as an OpenAPS device IOB timestamped `now`; iob.calcTotal builds the property
//   exactly as the server does (3-decimal rounding, display) and `served` is the iob value it would serve.
//   COB: the pill depends only on the served cob value, which is passed as the property.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";

const input = JSON.parse(readFileSync(0, "utf8"));
const require = createRequire(path.join(input.lib, "plugins", "iob.js"));
const ctx = {
  moment: require("moment-timezone"), settings: {}, language: { translate: (text) => text },
  levels: require(path.join(input.lib, "levels.js")),
};
const iob = require(path.join(input.lib, "plugins", "iob.js"))(ctx);
const cob = require(path.join(input.lib, "plugins", "cob.js"))(ctx);
const sandbox = require(path.join(input.lib, "sandbox.js"));
const now = Date.parse(input.now);

function pill(plugin, name, prop) {
  const sbx = sandbox();
  sbx.properties = { [name]: prop };
  let shown;
  sbx.pluginBase = { updatePillText(_plugin, options) { shown = options.value; } };
  plugin.updateVisualisation(sbx);
  return shown ?? null;
}

const out = {
  iob: (input.iob ?? []).map((value) => {
    const status = { device: "openaps://parity", mills: now, created_at: new Date(now).toISOString(),
      openaps: { iob: { iob: value, timestamp: new Date(now).toISOString() } } };
    const prop = iob.calcTotal([], [status], undefined, now);
    if (prop.source !== "OpenAPS") throw new Error(`iob.calcTotal did not use the device IOB ${value}`);
    return { served: prop.iob, pill: pill(iob, "iob", prop) };
  }),
  cob: (input.cob ?? []).map((value) => ({ served: value, pill: pill(cob, "cob", { cob: value, source: "OpenAPS" }) })),
};
process.stdout.write(JSON.stringify(out));
