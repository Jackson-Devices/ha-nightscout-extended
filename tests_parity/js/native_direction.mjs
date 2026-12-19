// Execute the running pinned stock image's actual direction plugin, not a reimplementation.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";

const { lib, direction } = JSON.parse(readFileSync(0, "utf8"));
const require = createRequire(import.meta.url);
const plugin = require(path.join(lib, "plugins", "direction.js"))();
process.stdout.write(JSON.stringify(plugin.info({ direction })));
