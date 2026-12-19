// Query bounds from the real 15.0.6 loader. The backend stub records the
// query and delivers no rows; the Python test sends those bounds to stock.
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import vm from "node:vm";

const { lib, end, instants } = JSON.parse(fs.readFileSync(0, "utf8"));
if (instants) {
  process.stdout.write(JSON.stringify(instants.map((instant) => new Date(instant).toISOString())));
} else {
  const filename = path.join(lib, "data", "dataloader.js");
  const create = createRequire(filename);
  const code = fs.readFileSync(filename, "utf8");
  const start = code.indexOf("function loadTreatments(");
  const stop = code.indexOf("\nfunction ", start + 1);
  if (start < 0 || stop < 0) throw Error("Missing stock loadTreatments");
  const load = vm.runInNewContext(code.slice(start, stop) + "\nloadTreatments", {
    constants: create("../constants"),
  }, { filename });
  load({ page: { frame: true }, lastUpdated: new Date(end).getTime() }, {
    cache: { isEmpty() { return false; } },
    treatments: {
      list(query, callback) {
        process.stdout.write(JSON.stringify(query.find.created_at));
        callback(null, null);
      },
    },
  }, () => {});
}
