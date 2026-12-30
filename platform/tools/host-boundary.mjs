import assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";
const json = (f) => JSON.parse(readFileSync(f, "utf8"));
const lock = json("package-lock.json");
assert(
  !lock.packages["node_modules/siyuan"] && !existsSync("node_modules/siyuan"),
  "SDK no longer belongs to the build. Use npm ci.",
);
assert(!Object.keys(lock.packages).some((p) => p.includes("@dop251/")));
const text = readFileSync("plugin/src/host.d.ts", "utf8");
assert(text.includes('declare module "siyuan"'));
for (const symbol of [
  "Plugin",
  "Dialog",
  "openTab",
  "getActiveEditor",
  "saveData",
  "removeTopBar",
])
  assert(text.includes(symbol));
assert(!text.includes("import("));
assert(!json("package.json").dependencies.siyuan);
console.log(
  "Local declaration boundary checked. No Petal dependency. Runtime external is checked separately in the ZIP.",
);
