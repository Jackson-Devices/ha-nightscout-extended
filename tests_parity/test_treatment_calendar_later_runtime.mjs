// Offline oracle for the later Nightscout runtime cited in the PR review.
// This snapshot is separate from the installed stock 15.0.6 test oracle.
import { createHash } from "node:crypto";
import fs from "node:fs";
import vm from "node:vm";

const fixture = new URL("./fixtures/treatment-runtime-c6a0d8e/", import.meta.url);

function verifiedSource(name, expectedDigest) {
  const data = fs.readFileSync(new URL(name, fixture));
  const digest = createHash("sha256").update(data).digest("hex");
  if (digest !== expectedDigest) throw Error(`Fixture bytes differ from pinned source: ${name}`);
  return data.toString("utf8");
}

const timesSource = verifiedSource("times.js", "db8b277889a623df9ab24e05fd70cddb3800b03d61b9287785978d1db83a34da");
const runtimeSource = verifiedSource("ddata-process.js", "41dd1449e89f841725d98e299eba4ce2dffda8f4afad1a92f4e826aa7d4b4f33");
const module = { exports: {} };
vm.runInNewContext(timesSource, { module }, { filename: "times.js" });
const ddata = {};
vm.runInNewContext(runtimeSource, { ddata, times: module.exports }, { filename: "ddata-process.js" });

const rows = JSON.parse(fs.readFileSync(0, "utf8"));
const observed = ddata.processRawDataForRuntime(rows).map((item, index) => ({
  uid: item._id,
  mills: item.mills,
  endmills: item.endmills ?? null,
  synthesizedMinutes: Object.hasOwn(rows[index], "duration") ? null : item.duration ?? null,
}));
process.stdout.write(JSON.stringify(observed));
