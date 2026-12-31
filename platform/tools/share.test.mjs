import { test } from "node:test";
import assert from "node:assert/strict";
import { choices, collectOne, verifiedCommit } from "../plugin/src/share.ts";

const doc = {
  id: "this",
  ancestors: ["box", "parent"],
  title: "同名稿",
  box: "box",
  revision: "a",
};
const grant = { Rights: ["view", "preview", "create"] };
const existing = {
  ID: "old",
  Name: "独立分享",
  Kind: "share",
  Status: "live",
  Pages: [{ Source: doc.id, Title: doc.title, Version: 1 }],
  Grant: { Rights: ["view", "preview", "update"] },
};
test("existing links win over creation and ambiguity never chooses a new destination", () => {
  const s = { New: grant, Dest: [existing] };
  assert.equal(choices(s, doc).initial, "old");
  assert.equal(
    choices({ ...s, Dest: [existing, { ...existing, ID: "second" }] }, doc)
      .initial,
    "",
  );
  assert.equal(
    choices({ ...s, Dest: [{ ...existing, Grant: { Rights: ["view"] } }] }, doc)
      .initial,
    "",
  );
  assert.equal(
    choices({ ...s, Dest: [{ ...existing, Status: "expired" }] }, doc).initial,
    "",
  );
  assert.equal(
    choices({ ...s, Dest: [], CreatedShares: { this: { Target: "old" } } }, doc)
      .initial,
    "",
  );
  assert.equal(
    choices({ ...s, Dest: [], New: { ...grant, Members: ["parent"] } }, doc)
      .sorted.length,
    0,
  );
  assert.equal(
    choices({ ...s, Dest: [], New: { ...grant, Roots: ["parent"] } }, doc)
      .initial,
    "new",
  );
});
test("only the exact root and its ancestors are checked, stale documents or targets cannot commit", async () => {
  const rows = [];
  const source = {
    books: async () => [{ id: "box" }],
    locate: async () => ({ box: "box", root_id: doc.id }),
    tree: async (box, root, all) => {
      assert.equal(all, false);
      assert.equal(root, doc.id);
      return [doc];
    },
    attrs: async (id) => {
      rows.push(id);
      return {};
    },
    raw: async () => "标题",
    collect: async () => ({
      page: { ReviewStamp: "checked", Markdown: "正文" },
    }),
  };
  const client = {
    snapshot: async () => ({ New: grant, Dest: [existing] }),
    call: async () => assert.fail("stale commit"),
  };
  const d = choices(await client.snapshot(), doc).sorted[0];
  await collectOne(source, doc, d);
  assert.deepEqual(rows, ["parent", "this"]);
  await assert.rejects(
    () => verifiedCommit(client, source, doc, d, {}, "checked", () => false),
    /切换/,
  );
  await assert.rejects(
    () => verifiedCommit(client, source, doc, d, {}, "changed", () => true),
    /变化/,
  );
  await assert.rejects(
    () =>
      verifiedCommit(
        { ...client, snapshot: async () => ({ New: grant, Dest: [] }) },
        source,
        doc,
        d,
        {},
        "checked",
        () => true,
      ),
    /变化/,
  );
  await assert.rejects(
    () =>
      collectOne(
        {
          ...source,
          attrs: async (id) => ({
            "custom-private": id === "parent" ? "1" : "",
          }),
        },
        doc,
        d,
      ),
    /私密/,
  );
});
