// Nightscout's own direction pill (lib/plugins/direction.js updateVisualisation) for served direction properties.
// Input (stdin JSON): { lib, cases: [{ prop, lastMgdl }] }  ->  [{ hidden, text }]
// `prop` is /api/v2/properties direction exactly as served (or null); `lastMgdl` is the newest SGV's mg/dL.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";

const input = JSON.parse(readFileSync(0, "utf8"));
const require = createRequire(path.join(input.lib, "plugins", "direction.js"));
const direction = require(path.join(input.lib, "plugins", "direction.js"))();

// 14.x passes the label as HTML (directHTML, '&#xfe0e;'); 15.0.9 as text (directText, '︎'). The page shows
// the same characters either way; numeric character references are the only markup these labels contain.
const decode = (html) => html.replace(/&#x([0-9a-f]+);/gi, (_, hex) => String.fromCodePoint(parseInt(hex, 16)))
  .replace(/&#([0-9]+);/g, (_, dec) => String.fromCodePoint(parseInt(dec, 10)));

const out = input.cases.map(({ prop, lastMgdl }) => {
  let pill;
  direction.updateVisualisation({
    properties: { direction: prop == null ? prop : structuredClone(prop) },
    lastSGVMgdl: () => lastMgdl,
    pluginBase: { updatePillText(_plugin, options) { pill = options; } },
  });
  if (!pill) throw new Error("direction.updateVisualisation did not update its pill");
  if (pill.hide) return { hidden: true, text: "" };
  const label = pill.label ?? "";
  return { hidden: false, text: pill.directHTML ? decode(label) : label };
});
process.stdout.write(JSON.stringify(out));
