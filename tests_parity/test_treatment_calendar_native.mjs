// Native 15.0.6 treatment observations. Runtime conversion and time arithmetic
// are taken from the installed stock sources, with no copy of their calculations.
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import vm from "node:vm";

const { lib, rows } = JSON.parse(fs.readFileSync(0, "utf8"));
const require = createRequire(path.join(lib, "data", "ddata.js"));
const ddata = require("./ddata.js")();
const lodash = require("lodash");
const times = require("../times.js");
const filename = path.join(lib, "profilefunctions.js");
const code = fs.readFileSync(filename, "utf8");
const start = code.indexOf("profile.updateTreatments = function");
const stop = code.indexOf("profile.activeProfileToTime = function", start);
if (start < 0 || stop < 0) throw Error("Missing stock profile.updateTreatments");
const profile = {};
vm.runInNewContext(code.slice(start, stop), {
  profile,
  _: lodash,
  times,
  cache: { clear() {} },
}, { filename });

const observed = ddata.processRawDataForRuntime(rows).map((row) => {
  // Each row is observed independently. updateTreatments dedupes by time,
  // which would otherwise hide the different wire cases at the same instant.
  const generalEnd = Object.hasOwn(row, "endmills");
  profile.updateTreatments([], [row], []);
  return { uid: row._id, mills: row.mills, temp_basal_end: row.endmills, general_end: generalEnd };
});
process.stdout.write(JSON.stringify(observed));
