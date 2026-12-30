// Run only on a new, local CLI kernel, before launching the desktop shell.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { realpath } from "node:fs/promises";
import { tmpdir } from "node:os";
import { Source, hash } from "../plugin/src/source.ts";
import {
  inspectAreas,
  freezeAreas,
  areaDigest,
} from "../plugin/src/snapshots.ts";
const [workspace, port, book, doc, table] = process.argv.slice(2);
assert(workspace && port && book && doc && table);
assert(
  (await realpath(workspace)).startsWith((await realpath(tmpdir())) + "/"),
);
assert(/^\d{4,5}$/.test(port) && port !== "6806");
const pid = execFileSync(
  "lsof",
  ["-n", "-t", "-iTCP:" + port, "-sTCP:LISTEN"],
  { encoding: "utf8" },
).trim();
assert(/^\d+$/.test(pid));
const processArgs = execFileSync("ps", ["-p", pid, "-o", "command="], {
  encoding: "utf8",
});
assert(
  processArgs.includes("--workspace=" + workspace + " ") &&
    processArgs.includes("--fixed-port=false") &&
    processArgs.includes("--home-dir=" + workspace.slice(0, -5) + "home"),
);
const origin = "http://127.0.0.1:" + port;
const nativeFetch = globalThis.fetch;
globalThis.fetch = (url, options) => {
  assert(url.startsWith("/api/"));
  return nativeFetch(origin + url, options);
};
const source = new Source(new AbortController().signal);
const post = async (path, params = {}) => {
  const r = await source.request(path, params);
  const response = await r.json();
  assert.equal(response.code, 0, path);
  return response.data;
};
const version = await post("system/version");
assert(
  (await source.books()).some(
    (b) => b.id === book && b.name === "灯台合成测试",
  ),
);
const root = (await source.tree(book)).find((s) => s.id === doc);
assert.equal(root?.title, "灯台指南");
const nid = () =>
  new Date()
    .toISOString()
    .replace(/[^0-9]/g, "")
    .slice(0, 14) +
  "-" +
  crypto.randomUUID().slice(0, 7);
const id = nid();
const created = await post("filetree/createDocByParent", {
  notebook: book,
  id,
  parentID: doc,
  expectedParentRevision: root.revision,
  title: { format: "plain", text: "仅临时验收的移动样本" },
  markdown: "单次创建甲",
});
assert.equal(created.document.parentID, doc);
assert.equal(created.id, id);
await post("sqlite/flushTransaction");
const first = (await source.tree(book)).find((n) => n.id === id);
assert.equal(first.revision, created.document.revision);
const before = (await source.collect(first, new Set([doc, id]))).page;
assert.equal(before.Parent, doc);
await post("block/appendBlock", {
  parentID: id,
  dataType: "markdown",
  data: "保存后乙",
});
await post("sqlite/flushTransaction");
const edited = (
  await source.collect(
    (await source.tree(book)).find((n) => n.id === id),
    new Set([doc, id]),
  )
).page;
assert.notEqual(before.Stamp, edited.Stamp);
assert(edited.Markdown.includes("保存后乙"));
await post("filetree/moveDocsByID", { fromIDs: [id], toID: book });
await post("sqlite/flushTransaction");
const moved = (await source.tree(book)).find((n) => n.id === id);
assert.notEqual(moved.revision, first.revision);
assert.deepEqual(moved.ancestors, [book]);
// Only this run's positively created and re-identified disposable note is removed.
assert.equal(moved.title, "仅临时验收的移动样本");
assert.equal(await post("filetree/removeDocByID", { id }), null);
await post("sqlite/flushTransaction");
const missing = await post("filetree/getDocPaths", {
  notebook: book,
  ids: [id],
});
assert.deepEqual(missing.missingIDs, [id]);
const unknown = await post("filetree/getDocPaths", {
  notebook: book,
  ids: [nid()],
});
assert.equal(unknown.missingIDs.length, 1);
console.log(
  "PASS",
  version,
  "creation receipt, independent save, move proof, deletion receipt; missingIDs also returned for never-created ID",
);
const raw = await source.raw(table);
const areas = await inspectAreas(source, table, raw);
assert.equal(areas.length, 1);
const a = areas[0];
assert.equal(a.kind, "table");
assert(a.cells?.some((c) => c.value === "日出"));
assert(!a.cells.some((c) => c.value === "灯台指南"));
const selected = new Set(
  a.cells.filter((c) => c.value === "日出").map((c) => c.id),
);
const preferences = new Map([
  [a.key, { digest: await areaDigest(a), checked: selected, alternative: "" }],
]);
const frozen = await freezeAreas(source, table, raw, preferences);
assert.deepEqual(frozen.tables[0].Rows, [["日出"]]);
assert(!JSON.stringify(frozen).includes("不对外"));
assert(!JSON.stringify(frozen).includes("赤霞"));
console.log(
  "PASS",
  version,
  "AV carrier, independent cell only, bound row and unselected cells excluded",
);
const big = (
  await post("notebook/createNotebook", { name: "深树分页" + nid() })
).notebook.id;
for (let j = 0; j < 30; j++) {
  const books = await source.books();
  if (
    books.find((b) => b.id === big)?.documentCapabilities?.indexState ===
    "ready"
  )
    break;
  await new Promise((r) => setTimeout(r, 100));
}
let previous = null;
const entries = [];
const epoch = nid().slice(0, 15);
for (let j = 0; j < 501; j++) {
  const newId = epoch + String(j + 1).padStart(7, "0");
  const info = await post("filetree/createDocByParent", {
    notebook: big,
    id: newId,
    parentID: j > 495 ? previous : null,
    title: { format: "plain", text: "合成稿件" + j },
    markdown: "分页样本" + j,
  });
  entries.push(newId);
  previous = info.id;
}
await post("sqlite/flushTransaction");
const list = await source.tree(big);
assert.equal(list.length, 501);
assert.equal(new Set(list.map((d) => d.id)).size, 501);
assert.equal(list[500].id, entries[500]);
const focused = await source.tree(big, entries[500]);
assert.equal(focused.length, 6);
assert.deepEqual(
  focused.map((d) => d.id),
  entries.slice(495),
);
assert.deepEqual(list.find((d) => d.id === entries[500]).ancestors, [
  big,
  ...entries.slice(495, 500),
]);
const page = (
  await source.collect(
    list.find((d) => d.id === entries[500]),
    new Set([entries[500]]),
  )
).page;
assert.equal(page.Parent, "");
assert(!JSON.stringify(page).includes("合成稿件495"));
const repeated = await source.tree(big);
assert.equal(
  await hash(JSON.stringify(repeated)),
  await hash(JSON.stringify(list)),
);
console.log(
  "PASS",
  version,
  "501 documents, six SQL pages, level-six last page, focused ancestry and repeat traversal, private parent excluded",
);
