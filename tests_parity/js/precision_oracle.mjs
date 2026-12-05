// Run the stock delta calculation with the exact buckets observed over HTTP.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";

const { lib, recent, previous } = JSON.parse(readFileSync(0, "utf8"));
const require = createRequire(import.meta.url);
const bgnow = require(path.join(lib, "plugins", "bgnow.js"))({
  language: { translate: (text) => text }, levels: {}, settings: {},
});
const makeSandbox = require(path.join(lib, "sandbox.js"));
const output = {};
for (const units of ["mg/dl", "mmol"]) {
  const sandbox = makeSandbox();
  sandbox.settings = { units };
  const { mgdl, display, times } = bgnow.calcDelta(recent, previous, sandbox);
  output[units] = { mgdl, display, times };
}
process.stdout.write(JSON.stringify(output));
