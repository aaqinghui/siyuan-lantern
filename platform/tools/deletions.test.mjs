import { test } from "node:test";
import assert from "node:assert/strict";
import { deletionIndex, deletionReceipt } from "../plugin/src/deletions.ts";
import { Source } from "../plugin/src/source.ts";
const key = (n) => "20261230112346-" + String(n).padStart(7, "0");
test("focused six-level selection in a book of 10001+ needs only the validated ancestor IDs", async () => {
  const box = key(0),
    ids = Array.from({ length: 6 }, (_, i) => key(i + 1)),
    paths = new Map();
  const rows = ids.map((id, i) => {
    const part = ids.slice(0, i + 1);
    const path = "/" + part.join("/") + ".sy";
    paths.set(id, {
      id,
      notebook: box,
      revision: "confirmed",
      path,
      segments: part.map((id) => ({ id })),
      title: { text: "文章" + i },
    });
    return { id, box, sort: i, path, updated: "one", created: "one" };
  });
  const source = new Source(new AbortController().signal);
  const visited = [];
  source.api = async (path, r) => {
    assert.equal(path, "filetree/getDocPaths");
    assert.equal(r.notebook, box);
    visited.push(r.ids.length);
    return { documents: r.ids.map((id) => paths.get(id)), missingIDs: [] };
  };
  source.sql = async (sql) => {
    if (!sql.includes("id IN (")) return [{ total: 10001 }];
    assert(!sql.includes(" OR "));
    assert(ids.every((id) => sql.includes(id)));
    return sql.includes("count(*)") ? [{ total: rows.length }] : rows;
  };
  const list = await source.tree(box, ids.at(-1));
  assert.deepEqual(
    list.map((x) => x.id),
    ids,
  );
  assert.deepEqual(visited, [1, 6]);
  assert.equal(list.at(-1).ancestors.length, 6);
});
test("historical deletion requires an observed live identity, a new exact non-link record and a ready index", async () => {
  const dir = "2026-12-30-142257-delete",
    box = key(0),
    id = key(2),
    parent = key(1);
  const anchor = {
    doc: { id, box, revision: "r1", ancestors: [box, parent] },
    rule: "root",
    order: 2,
    epoch: 1,
    buckets: new Set(),
  };
  const rules = [
    { ID: "root", Root: box, Class: "path", Epoch: 1, Device: "owner" },
  ];
  const f = {
    Rule: "root",
    Device: "owner",
    Kind: "clear",
    Path: [box, parent],
    Order: 2,
    Epoch: 1,
  };
  const folders = new Map([
    ["/", ["data", "history"]],
    ["/history", [dir]],
    ["/history/" + dir, [box]],
    ["/history/" + dir + "/" + box, [parent]],
    ["/history/" + dir + "/" + box + "/" + parent, [id + ".sy"]],
  ]);
  let linked = false,
    ready = true,
    found = false;
  const src = {
    books: async () => [{ id: box }],
    sql: async () => (found ? [{ id }] : []),
    api: async (path, args) => {
      if (path === "file/readDir")
        return folders.get(args.path).map((name) => ({
          name,
          isSymlink: linked && name === parent,
          isDir: !name.endsWith(".sy"),
        }));
      if (path === "notebook/getNotebookConf")
        return {
          box,
          documentCapabilities: { indexState: ready ? "ready" : "indexing" },
        };
      if (path === "filetree/getDocPaths")
        return { missingIDs: [id], documents: [] };
      throw Error("Unexpected API");
    },
  };
  const current = await deletionIndex(src);
  const receipt = (fact = f, who = "owner") =>
    deletionReceipt(src, anchor, current, fact, who, rules);
  assert.match(await receipt(), /^[a-f0-9]{64}$/);
  assert(!(await receipt({ ...f, Epoch: 3 })));
  assert(!(await receipt({ ...f, Order: 4 })));
  assert(!(await receipt(f, "other")));
  assert(!(await receipt({ ...f, Path: [box] })));
  found = true;
  assert(!(await receipt()));
  found = false;
  ready = false;
  assert(!(await receipt()));
  ready = true;
  linked = true;
  assert(!(await receipt()));
  linked = false;
  anchor.buckets.add(dir);
  assert(!(await receipt()));
  anchor.buckets.clear();
  folders.set("/history/" + dir + "/" + box + "/" + parent, []);
  assert(!(await receipt()));
});

test("a different device or a fresh connection cannot turn absence into deletion", async () => {
  const { Sync } = await import("../plugin/src/client.ts");
  const root = key(1),
    box = key(0);
  let identity = "first",
    visible = true,
    observations = 0,
    reports = [];
  const source = {
    api: async (path, { path: dir }) => {
      if (path !== "file/readDir") throw Error("no history body access");
      if (dir === "/")
        return ["data", "history"].map((name) => ({
          name,
          isDir: true,
          isSymlink: false,
        }));
      return [];
    },
    locate: async () => {
      if (!visible) throw Error("not present");
      return { box };
    },
    tree: async () => [
      { id: root, box, ancestors: [box], title: "合成", revision: "r1" },
    ],
    attrs: async () => ({}),
    raw: async () => "文字",
    collect: async () => ({
      page: {
        Title: "合成",
        Markdown: "文字",
        Stamp: "v1",
        Files: [],
        Ancestors: [box],
      },
      risky: false,
    }),
  };
  const client = {
    get device() {
      return identity;
    },
    signal: new AbortController().signal,
    reconcile: async () => ({
      Orders: {},
      Facts: {
        [root + "/path"]: {
          Rule: "path",
          Kind: "clear",
          Device: "first",
          Path: [box],
          Order: 1,
          Epoch: 1,
          Proof: await (
            await import("../plugin/src/source.ts")
          ).hash(JSON.stringify([box])),
        },
      },
      Observers: [
        { Class: "path", Root: box, Device: identity, ID: "path", Epoch: 1 },
      ],
      Dest: [
        {
          Status: "live",
          Kind: "wiki",
          ID: "site",
          Pages: [
            {
              Root: root,
              Source: root,
              Title: "合成",
              Stamp: "v1",
              Approved: true,
            },
          ],
          Scopes: {
            [root]: { Root: root, Kind: "doc", Mode: "manual", Epoch: 1 },
          },
        },
      ],
    }),
    post: async (_, r) => {
      if (r.Action === "reportCheck") reports = r.Issues;
      else observations++;
    },
  };
  const sync = new Sync(client, source);
  await sync.run();
  visible = false;
  identity = "other";
  await sync.run();
  await sync.run();
  assert.equal(observations, 0);
  assert.equal(sync.closed, 0);
  assert.equal(reports[0].Reason, "missing");
  identity = "first";
  sync.reset();
  await sync.run();
  assert.equal(observations, 0);
  assert.equal(sync.closed, 0);
  assert.equal(reports[0].Reason, "missing");
});
