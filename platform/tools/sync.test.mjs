import assert from "node:assert/strict";
import { test } from "node:test";
import { Sync, Client, checkContract } from "../plugin/src/client.ts";
import { createForScope } from "../plugin/src/new-document.ts";

test("a missing document root does not reset another authorized scope", async () => {
  const sites = ["bad", "good"].map((name) => ({
    ID: name,
    Name: name,
    Kind: "wiki",
    Status: "live",
    Pages: [{ Source: name, Root: name, Approved: true, Stamp: "old" }],
    Grant: { Rights: ["publish"] },
    Scopes: {
      [name]: {
        Kind: "doc",
        Root: name,
        Mode: "members",
        Epoch: 1,
        Owner: "device",
      },
    },
  }));
  let stamp = "old",
    reads = 0,
    stages = 0,
    commits = 0,
    summary;
  const client = {
    device: "device",
    signal: new AbortController().signal,
    reconcile: async () => ({ Dest: sites, Orders: {}, Facts: {} }),
    post: async (path, r) => {
      summary = r.Issues;
    },
    stage: async () => {
      stages++;
      return { ID: "operation", Confirm: "synthetic" };
    },
    call: async (r) => {
      assert.equal(r.Action, "commit");
      commits++;
    },
  };
  const source = {
    locate: async (src) => {
      if (src === "bad") throw Error("missing");
      return { box: "book" };
    },
    tree: async () => {
      reads++;
      return [{ id: "good", ancestors: ["book"], box: "book" }];
    },
    attrs: async () => ({}),
    raw: async () => "current",
    collect: async () => ({
      page: { Stamp: stamp, Markdown: "content", Files: [] },
      risky: false,
    }),
  };
  const sync = new Sync(client, source);
  await Promise.all([sync.run(), sync.run()]);
  assert.equal(reads, 1);
  stamp = "updated";
  await sync.run();
  assert.equal(stages, 1);
  const pending = sync.queue.values().next().value;
  pending.at -= 61000;
  await sync.run();
  assert.equal(commits, 1);
  assert.deepEqual(summary, [
    { Target: "bad", Source: "bad", Reason: "missing" },
  ]);
});
test("only one explicit create, a lost creation result cannot mint an observation", async () => {
  const scope = {
    Root: "book",
    Epoch: 1,
    Kind: "book",
    Owner: "d",
    Mode: "all",
  };
  const site = { ID: "site", Status: "live", Scopes: { book: scope } };
  let count = 0,
    observations = 0;
  const sync = {
    baseline: new Map([["site/book/1", new Map()]]),
    run: async () => {},
    client: {
      device: "d",
      signal: new AbortController().signal,
      snapshot: async () => ({ Dest: [site] }),
      post: async () => ({ Permit: "synthetic" }),
    },
    source: {
      tree: async () => [],
      api: async (path, request) => {
        if (path === "filetree/resolveDocPath")
          return {
            status: "resolved",
            start: { notebook: "book", id: null, revision: "first" },
          };
        if (path === "filetree/createDocByParent") {
          assert.equal(request.expectedParentRevision, "first");
          count++;
          throw Error("no reply");
        }
        return { documents: [] };
      },
    },
    report: async () => {
      observations++;
    },
  };
  await assert.rejects(
    createForScope(sync, site, scope, "合成稿", () => "20261230161111-abcdefg"),
    /结果待核实/,
  );
  assert.equal(count, 1);
  assert.equal(observations, 0);
});
test("a denied read-only query never blocks reconnection as an unknown write", async () => {
  const c = new Client("http://127.0.0.1:8844/", new AbortController().signal);
  c.post = async () => {
    throw Object.assign(Error("denied"), { known: true });
  };
  await assert.rejects(c.call({ Action: "query", ID: "unavailable" }));
  assert.equal(c.uncertain.size, 0);
});

test("stop before sending when protocol, format, source rules or a required capability differs", async () => {
  const matrix = {
    Major: 1,
    Minor: 4,
    Content: 1,
    Rules: 3,
    Capabilities: [
      "birth",
      "cells",
      "checks",
      "preview",
      "edits",
      "delete-witness",
      "diff",
      "guardrefs",
      "selection",
    ],
  };
  checkContract(matrix);
  checkContract({
    ...matrix,
    Minor: 4,
    Capabilities: [...matrix.Capabilities, "extra"],
  });
  for (const other of [
    undefined,
    {},
    { Major: 2 },
    { Minor: 0 },
    { Minor: 2 },
    { Minor: 3 },
    { Rules: 1 },
    { Content: 2 },
    { Capabilities: ["preview"] },
  ]) {
    if (other && Object.keys(other).length)
      assert.throws(() => checkContract({ ...matrix, ...other }), /不兼容/);
    else assert.throws(() => checkContract(other), /不兼容/);
  }
  const c = new Client("http://127.0.0.1:8844/", new AbortController().signal);
  const actions = [];
  c.post = async (_, r) => {
    actions.push(r.Action);
    return { ...matrix, Content: 2 };
  };
  await assert.rejects(() => c.pair("合成设备"), /不兼容/);
  assert.deepEqual(actions, ["capabilities"]);
  assert.equal(c.device, "");
});

test("manual and paused checks compare each grant without staging or transmitting filenames and body", async () => {
  const { hash } = await import("../plugin/src/source.ts");
  const file = { Name: "保留图.png", Hash: await hash("first") };
  const member = {
    Source: "chapter",
    Root: "chapter",
    Title: "原题",
    Stamp: "before",
    Approved: true,
    SourceTitleMark: await hash("原题"),
    BodyMark: await hash("旧内容"),
    ApprovedFiles: [file],
    Ancestors: ["book"],
  };
  const destinations = ["manual", "paused", "fixed"].map((ID) => ({
    ID,
    Kind: ID === "fixed" ? "share" : "wiki",
    Follow: false,
    Status: "live",
    Grant: { Rights: ["view", "preview", "publish", "update"] },
    Pages: [{ ...member }],
    Scopes: {
      chapter: {
        Root: "chapter",
        Kind: "doc",
        Owner: ID === "paused" ? "device" : "",
        Mode: "manual",
        Epoch: ID === "paused" ? 3 : 1,
      },
    },
  }));
  destinations[1].Pages[0].SourceTitleMark = await hash("新题");
  let reports = [];
  const c = {
    device: "device",
    signal: new AbortController().signal,
    reconcile: async () => ({
      Dest: destinations,
      Facts: {},
      Observers: [],
      Orders: {},
    }),
    post: async (path, r) => {
      assert.equal(r.Action, "reportCheck");
      reports.push(r.Issues);
    },
    stage: () => {
      throw Error("unexpected stage");
    },
    call: () => {
      throw Error("unexpected write");
    },
  };
  const page = {
    Stamp: "after",
    SourceTitleMark: await hash("新题"),
    Title: "新题",
    Markdown: "新正文",
    Ancestors: ["book"],
    Files: [{ ...file, Hash: await hash("second") }],
  };
  const source = {
    locate: async () => ({ box: "book" }),
    tree: async () => [
      { id: "chapter", title: "新题", box: "book", ancestors: ["book"] },
    ],
    attrs: async () => ({}),
    raw: async () => "新正文",
    collect: async () => ({ page, risky: false }),
  };
  const sync = new Sync(c, source);
  for (let i = 0; i < 2; i++) {
    await sync.run();
    assert.equal(sync.queue.size, 0);
    assert.equal(sync.comparisons.length, 3);
    for (const row of sync.comparisons) {
      const text = row.details.join(" ");
      assert.equal(text.includes("标题变化"), row.target !== "paused");
      assert.match(text, /正文有变化/);
      assert.match(text, /同名换件.*保留图/);
    }
  }
  assert.deepEqual(reports[0], reports[1]);
  assert(
    reports[0].every(
      (r) => r.Reason === "asset" && Object.keys(r).length === 3,
    ),
  );
  assert(!JSON.stringify(reports).includes("保留图"));
  for (const d of destinations)
    Object.assign(d.Pages[0], {
      Stamp: page.Stamp,
      BodyMark: await hash(page.Markdown),
      SourceTitleMark: page.SourceTitleMark,
      ApprovedFiles: page.Files,
    });
  await sync.run();
  assert.equal(sync.comparisons.length, 0);
  assert.equal(sync.issues.length, 0);
});

test("all 201 ordinary arrivals are reviewable and are never read or staged as births", async () => {
  const children = Array.from({ length: 201 }, (_, i) => ({
    id: "item" + i,
    title: "第" + (i + 1) + "篇",
    box: "book",
    ancestors: ["book"],
  }));
  let staged = 0,
    reads = 0;
  const sync = new Sync(
    {
      device: "device",
      signal: new AbortController().signal,
      reconcile: async () => ({
        Dest: [
          {
            ID: "wiki",
            Kind: "wiki",
            Status: "live",
            Grant: { Rights: ["publish", "preview"] },
            Scopes: {
              book: {
                Kind: "book",
                Mode: "all",
                Epoch: 1,
                Owner: "device",
                Root: "book",
              },
            },
            Pages: [],
          },
        ],
        Facts: {},
        Observers: [],
        Orders: {},
      }),
      post: async () => {},
      stage: async () => {
        staged++;
      },
    },
    {
      tree: async () => children,
      raw: async () => {
        reads++;
        return "unexpected";
      },
    },
  );
  await sync.run();
  await sync.run();
  assert.equal(sync.pending.length, 201);
  assert.equal(sync.pending[200].source.title, "第201篇");
  assert.match(sync.pending[200].reason, /未取得本处新建回执/);
  assert.equal(staged, 0);
  assert.equal(reads, 0);
});

test("resaving at 50 seconds cancels the first operation, even when only the save proof changes", async () => {
  let tick = 10000;
  const original = Date.now;
  const scopes = {
    root: {
      Root: "root",
      Kind: "doc",
      Mode: "members",
      Owner: "device",
      Epoch: 1,
    },
  };
  const records = [],
    reports = [];
  let page = { Stamp: "A", ReviewStamp: "one", Markdown: "甲", Files: [] };
  const sync = new Sync(
    {
      device: "device",
      signal: new AbortController().signal,
      reconcile: async () => ({
        Dest: [
          {
            ID: "site",
            Kind: "wiki",
            Status: "live",
            Scopes: scopes,
            Pages: [
              { Source: "root", Root: "root", Stamp: "A", Approved: true },
            ],
          },
        ],
        Facts: {},
        Orders: {},
      }),
      post: async (_, r) => reports.push(r),
      stage: async () => {
        const ID = "op" + records.length;
        records.push("stage " + ID);
        return { ID, Confirm: "synthetic" };
      },
      call: async (r) => {
        records.push(r.Action + " " + r.ID);
      },
    },
    {
      tree: async () => [
        { id: "root", title: "稿件", box: "book", ancestors: ["book"] },
      ],
      locate: async () => ({ box: "book" }),
      attrs: async () => ({}),
      raw: async () => page.Markdown,
      collect: async () => ({ page, risky: false }),
    },
  );
  try {
    Date.now = () => tick;
    await sync.run();
    page = { ...page, Stamp: "B", ReviewStamp: "two", Markdown: "乙" };
    await sync.run();
    tick += 50000;
    page = { ...page, ReviewStamp: "three" };
    await sync.run();
    tick += 10000;
    await sync.run();
    assert.deepEqual(records, ["stage op0", "cancel op0", "stage op2"]);
    tick += 49999;
    await sync.run();
    assert.equal(records.length, 3);
    tick += 1;
    await sync.run();
    assert.equal(records.at(-1), "commit op2");
    assert.equal(sync.queue.size, 0);
  } finally {
    Date.now = original;
  }
});
