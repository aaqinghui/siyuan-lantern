// Only run in a new disposable CLI kernel with its configuration under the
// same temporary root. The generated IDs are fixture handles, not secrets.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { realpath } from "node:fs/promises";
import { tmpdir } from "node:os";
import { setTimeout as delay } from "node:timers/promises";
const [workspace, port] = process.argv.slice(2);
assert(
  workspace?.endsWith("/space") && /^\d{4,5}$/.test(port) && port !== "6806",
);
assert(
  (await realpath(workspace)).startsWith((await realpath(tmpdir())) + "/"),
);
const pid = execFileSync(
  "lsof",
  ["-n", "-t", "-iTCP:" + port, "-sTCP:LISTEN"],
  { encoding: "utf8" },
).trim();
assert(/^\d+$/.test(pid));
const args = execFileSync("ps", ["-p", pid, "-o", "command="], {
  encoding: "utf8",
});
assert(
  args.includes("--workspace=" + workspace + " ") &&
    args.includes("--fixed-port=false") &&
    args.includes("--home-dir=" + workspace.slice(0, -5) + "home "),
);
async function api(route, body = {}) {
  const r = await fetch("http://127.0.0.1:" + port + "/api/" + route, {
    method: "POST",
    redirect: "error",
    body: JSON.stringify(body),
    headers: { "Content-Type": "application/json" },
  });
  assert.equal(r.status, 200);
  const data = await r.json();
  assert.equal(data.code, 0, route);
  return data.data;
}
const books = await api("notebook/lsNotebooks");
assert(
  !books.notebooks.some((b) => b.name === "灯台合成测试"),
  "use a fresh fixture root",
);
const book = (await api("notebook/createNotebook", { name: "灯台合成测试" }))
  .notebook.id;
const nid = () =>
  new Date()
    .toISOString()
    .replace(/[^0-9]/g, "")
    .slice(0, 14) +
  "-" +
  crypto.randomUUID().slice(0, 7);
for (let i = 0; i < 30; i++) {
  await delay(100);
  const row = (await api("notebook/lsNotebooks")).notebooks.find(
    (r) => r.id === book,
  );
  if (row?.documentCapabilities?.indexState === "ready") break;
}
const doc = await api("filetree/createDocWithMd", {
  notebook: book,
  path: "/灯台指南",
  markdown: "## 初始标题\n\n合成正文青禾\n\n- [x] 预备\n- [ ] 安装",
});
await api("filetree/createDocByParent", {
  notebook: book,
  parentID: doc,
  id: nid(),
  title: { format: "plain", text: "下一级" },
  markdown: "合成子页",
});
const avID = nid();
await api("av/renderAttributeView", {
  id: avID,
  createIfNotExist: true,
  deferHTTPTemplates: true,
});
const avdoc = await api("filetree/createDocWithMd", {
  notebook: book,
  path: "/合成表格",
  markdown:
    '## 记录\n\n<div data-type="NodeAttributeView" data-av-id="' +
    avID +
    '" data-av-type="table"></div>\n\n目标',
});
await api("sqlite/flushTransaction");
const blockID = (await api("block/getChildBlocks", { id: avdoc })).find(
  (c) => c.type === "av",
).id;
const keyID = nid();
await api("av/addAttributeViewKey", {
  avID,
  keyID,
  keyName: "说明",
  keyType: "text",
  keyIcon: "",
  previousKeyID: "",
});
await api("av/addAttributeViewBlocks", {
  avID,
  blockID,
  viewID: "",
  groupID: "",
  previousID: "",
  srcs: [
    { id: "", isDetached: true, content: "日出" },
    { id: "", isDetached: true, content: "不对外" },
    { id: doc, isDetached: false },
  ],
  ignoreDefaultFill: true,
});
const data = await api("av/renderAttributeView", {
  id: avID,
  blockID,
  page: 1,
  pageSize: 50,
  createIfNotExist: false,
  deferHTTPTemplates: true,
});
const itemID = data.view.rows.find((r) =>
  r.cells.some((c) => c.value?.block?.content === "日出"),
).id;
await api("av/setAttributeViewBlockAttr", {
  avID,
  keyID,
  itemID,
  value: { type: "text", text: { content: "赤霞" } },
});
console.log(book, doc, avdoc);
