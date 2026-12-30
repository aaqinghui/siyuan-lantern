// Exercise the actual six-file archive with only local host doubles.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { getEventListeners } from "node:events";
import { createHash } from "node:crypto";
import { runInNewContext } from "node:vm";
import { unzipSync, strFromU8 } from "fflate";
const raw = await readFile("package.zip");
const parts = unzipSync(new Uint8Array(raw));
const manifest = JSON.parse(strFromU8(parts["plugin.json"]));
const buttons = new Map(),
  events = new Map(),
  window = new EventTarget();
const commands = [];
class Plugin {
  eventBus = {
    on(name, fn) {
      assert(!events.has(name));
      events.set(name, fn);
    },
    off(name, fn) {
      assert.equal(events.get(name), fn);
      events.delete(name);
    },
  };
  addCommand(command) {
    commands.push(command.langKey);
  }
  addTopBar(button) {
    assert(!buttons.has(button.id));
    buttons.set(button.id, button);
  }
  removeTopBar(id) {
    assert(buttons.delete(id));
  }
  async loadData(name) {
    assert.equal(name, "preferences.json");
    return {};
  }
}
const module = { exports: {} };
const imported = [];
runInNewContext(
  strFromU8(parts["index.js"]),
  {
    module,
    window,
    AbortController,
    clearInterval,
    clearTimeout,
    TextEncoder,
    TextDecoder,
    URL,
    require(name) {
      assert.equal(name, "siyuan");
      imported.push(name);
      return { Plugin };
    },
  },
  { timeout: 3000, codeGeneration: { strings: false, wasm: false } },
);
const sequence = [buttons.size];
for (let n = 0; n < 2; n++) {
  const plugin = new module.exports();
  await plugin.onload();
  plugin.onLayoutReady();
  assert.equal(events.size, 8);
  assert.equal(getEventListeners(window, "offline").length, 1);
  assert.equal(buttons.get("lantern").icon, "iconUpload");
  sequence.push(buttons.size);
  plugin.onunload();
  assert.equal(events.size, 0);
  assert.equal(getEventListeners(window, "offline").length, 0);
  sequence.push(buttons.size);
}
assert.deepEqual(sequence, [0, 1, 0, 1, 0]);
assert.deepEqual(commands, ["publish", "publish"]);
assert.deepEqual(imported, ["siyuan"]);
console.log(
  "Archive host-double smoke",
  manifest.name,
  manifest.version,
  manifest.author,
  sequence.join("/"),
  createHash("sha256").update(raw).digest("hex"),
);
