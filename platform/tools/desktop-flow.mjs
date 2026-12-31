import assert from "node:assert/strict";
import { setTimeout as delay } from "node:timers/promises";
import { screenshot } from "./runtime.mjs";

export async function scenarios({
  p,
  api,
  Actor,
  pass,
  book,
  doc,
  box,
  tap,
  table,
  protocol,
}) {
  const kernel = async (route, body = {}) =>
    p.evaluate(
      async ({ route, body }) => {
        const r = await fetch("/api/" + route, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const data = await r.json();
        if (data.code !== 0)
          throw Error("synthetic kernel " + route + " failed");
        return data.data;
      },
      { route, body },
    );
  const version = await kernel("system/version");
  const get = async () => api({ Action: "snapshot" });
  const site = async (id) => (await get()).Dest.find((d) => d.ID === id);
  const grant = async (Target) =>
    api({
      Action: "grant",
      Actor,
      Target,
      Grant: {
        Rights: ["view", "preview", "publish", "update", "sync", "withdraw"],
      },
      Reauth: pass,
    });
  const make = async (Name) => {
    const Target = (await api({ Action: "site", Kind: "wiki", Name })).Target;
    await api({
      Action: "activate",
      Target,
      Revision: (await site(Target)).Revision,
    });
    await grant(Target);
    return Target;
  };
  const first = await make("新稿甲站"),
    second = await make("新稿乙站");
  for (const Class of ["path", "private", "restriction"])
    await api({
      Action: "observeRule",
      Observer: { Root: book, Device: Actor, Class },
      Reauth: pass,
    });
  async function select(id, kind, labels) {
    await tap("批量发布");
    if (!(await box.locator(".lamp-change-source").evaluate((el) => el.open)))
      await box.getByText("切换来源", { exact: true }).click();
    await box.locator("select").first().selectOption(book);
    await box.getByLabel("当前文档 ID").fill(id);
    await box.locator("select").nth(1).selectOption(kind);
    for (const name of labels)
      await box.getByText("知识库 · " + name, { exact: false }).click();
    await tap("检查变化与范围");
    await box
      .locator("[role=status]")
      .filter({ hasText: "可选" })
      .waitFor({ timeout: 30000 });
  }
  const check = async () => {
    if (!(await box.count()))
      await p
        .locator("[data-topbar-entry='plugin:siyuan-lantern:lantern']")
        .first()
        .click();
    await tap("任务与同步");
    await box.getByText("同步管理", { exact: true }).click();
    await tap("完整核对已发布来源");
    await box
      .locator("[role=status]")
      .filter({ hasText: "核对完成" })
      .waitFor({ timeout: 25000 });
    console.log("check:", await box.locator("[role=status]").innerText());
  };
  await select(doc, "tree", ["新稿甲站", "新稿乙站"]);
  const sibling = box.locator(".lamp-source-line").nth(1);
  const currentID = await sibling.getAttribute("data-source");
  assert(currentID && currentID !== doc);
  await sibling.locator("input[type=number]").fill("173");
  await tap("生成各处读者预览");
  await box
    .locator("[role=status]")
    .filter({ hasText: "逐处核对后" })
    .waitFor({ timeout: 20000 });
  assert.equal(
    await box.getByText("确认发布到此处", { exact: true }).count(),
    2,
  );
  for (let j = 0; j < 2; j++) {
    await box.getByText("确认发布到此处", { exact: true }).first().click();
    await box
      .getByText("复制链接", { exact: true })
      .nth(j)
      .waitFor({ timeout: 25000 });
  }
  for (const target of [first, second]) {
    const snapshot = await site(target);
    assert(snapshot.Pages.some((a) => a.Source === doc));
    assert(snapshot.Scopes[doc].Kind === "tree");
    assert.equal(snapshot.Pages.find((p) => p.Source === currentID).Order, 172);
    await api({
      Action: "sync",
      Target: target,
      Root: doc,
      Mode: "all",
      Owner: Actor,
      Revision: snapshot.Revision,
    });
  }
  await check();
  await tap("任务与同步");
  const firstPanel = box
    .locator("section")
    .filter({ hasText: "新稿甲站" })
    .filter({ has: box.page().getByText("新建同步稿", { exact: true }) })
    .last();
  await firstPanel.getByText("新建同步稿", { exact: true }).click();
  const title = "已核同步稿" + Date.now();
  await firstPanel.getByLabel("新文档标题").fill(title);
  await firstPanel.locator(".lamp-dynamic input[type=checkbox]").check();
  await firstPanel.getByText("在思源创建并打开", { exact: true }).click();
  await box.waitFor({ state: "hidden", timeout: 12000 });
  const lookup = async () => {
    await kernel("sqlite/flushTransaction");
    const docs = await kernel("query/sql", {
      stmt:
        "SELECT id,content FROM blocks WHERE type='d' AND box='" +
        book +
        "' ORDER BY id LIMIT 500",
      mode: "readonly",
    });
    return docs.find((row) => row.content === title)?.id;
  };
  const created = await lookup();
  assert.match(created, /^\d{14}-[a-z0-9]{7}$/);
  await kernel("block/appendBlock", {
    dataType: "markdown",
    data: "新生山海合成标记",
    parentID: created,
  });
  const unknownTitle = "普通新增" + Date.now();
  const unknown = await kernel("filetree/createDocWithMd", {
    notebook: book,
    path: "/灯台指南/" + unknownTitle,
    markdown: "首次扫描不发布",
  });
  const outside = await kernel("filetree/createDocWithMd", {
    notebook: book,
    path: "/外部移入" + Date.now(),
    markdown: "移入不发布",
  });
  await kernel("filetree/moveDocsByID", { fromIDs: [outside], toID: doc });
  await kernel("sqlite/flushTransaction");
  await check();
  const began = Date.now();
  assert(!(await site(first)).Pages.some((a) => a.Source === created));
  console.log(
    "PASS",
    version,
    "two tree destinations, approved root, positive receipt pending stability",
  );
  if (table) {
    await select(table, "doc", ["新稿甲站"]);
    const region = box
      .locator(".lamp-dynamic")
      .filter({ hasText: "数据库表格" })
      .first();
    await region.locator("summary").click();
    assert(!(await region.innerText()).includes("灯台指南"));
    await region.getByText("主键 · 日出", { exact: true }).click();
    await region.getByText("说明 · 赤霞", { exact: true }).click();
    await tap("生成各处读者预览");
    const frame = box.locator("iframe").first().contentFrame();
    await frame.getByText("赤霞", { exact: true }).waitFor();
    assert(!(await frame.locator("body").innerText()).includes("不对外"));
    await screenshot(p, "table-" + protocol + "-" + version);
    const carrier = (await kernel("block/getChildBlocks", { id: table })).find(
      (a) => a.type === "av",
    );
    const avID = carrier.markdown.match(/data-av-id="([\da-z-]+)"/)[1];
    const data = await kernel("av/renderAttributeView", {
      id: avID,
      blockID: carrier.id,
      page: 1,
      pageSize: 50,
      createIfNotExist: false,
      deferHTTPTemplates: true,
    });
    const keyID = data.view.columns.find((c) => c.name === "说明").id,
      itemID = data.view.rows.find((r) =>
        r.cells.some((c) => c.value?.block?.content === "日出"),
      ).id;
    const write = (content) =>
      kernel("av/setAttributeViewBlockAttr", {
        avID,
        keyID,
        itemID,
        value: { type: "text", text: { content } },
      });
    try {
      await write("单元格变化");
      await tap("确认发布到此处");
      await box
        .locator("[role=status]")
        .filter({ hasText: "单元格发生变化" })
        .waitFor();
      assert(!(await site(first)).Pages.some((a) => a.Source === table));
    } finally {
      await write("赤霞");
    }
    await select(table, "doc", ["新稿甲站"]);
    const group = box.locator(".lamp-dynamic").first();
    await group.locator("summary").click();
    await group.getByText("主键 · 日出", { exact: true }).click();
    await group.getByText("说明 · 赤霞", { exact: true }).click();
    await tap("生成各处读者预览");
    await tap("确认发布到此处");
    await box.getByText("复制链接", { exact: true }).waitFor();
    const live = (await site(first)).Pages.find((a) => a.Source === table);
    const page = await (await fetch(live.URL)).text();
    assert(
      page.includes("赤霞") &&
        page.includes("日出") &&
        page.includes("发布时内容") &&
        !page.includes("不对外") &&
        !page.includes("单元格变化") &&
        !page.includes(avID),
    );
    console.log(
      "PASS selected cells, changed cell invalidates confirmation, protected fields excluded",
    );
  }
  await delay(Math.max(0, 62000 - (Date.now() - began)));
  await check();
  const live = (await site(first)).Pages.find((a) => a.Source === created);
  assert(live, "receipt-backed member failed to publish");
  assert.equal(live.Version, 1);
  assert(live.Order > 172);
  assert.equal(
    (await site(first)).Pages.find((p) => p.Source === currentID).Order,
    172,
  );
  assert((await (await fetch(live.URL)).text()).includes("新生山海合成标记"));
  for (const target of [first, second]) {
    const pages = (await site(target)).Pages;
    assert(!pages.some((a) => [unknown, outside].includes(a.Source)));
    if (target === second) assert(!pages.some((a) => a.Source === created));
  }
  await kernel("filetree/moveDocsByID", { fromIDs: [created], toID: book });
  await kernel("sqlite/flushTransaction");
  await check();
  assert.equal((await fetch(live.URL)).status, 404);
  console.log(
    "PASS scoped automatic addition, sibling excluded, moved-in and unproven not added, moved-out closed",
  );
  // Only remove a fresh disposable fixture; this is not a plugin operation.
  const marker = "仅删除本轮临时稿" + Date.now();
  const disposable = await kernel("filetree/createDocWithMd", {
    notebook: book,
    path: "/" + marker,
    markdown: "待核实的离线副本",
  });
  await kernel("sqlite/flushTransaction");
  const identity = (
    await kernel("filetree/getDocPaths", { notebook: book, ids: [disposable] })
  ).documents[0];
  assert(
    identity.id === disposable &&
      identity.title.text === marker &&
      identity.parentID === null,
  );
  await select(disposable, "doc", ["新稿甲站"]);
  await tap("生成各处读者预览");
  await tap("确认发布到此处");
  await box.getByText("复制链接", { exact: true }).waitFor();
  const old = (await site(first)).Pages.find(
    (a) => a.Source === disposable,
  ).URL;
  assert.equal((await fetch(old)).status, 200);
  await kernel("filetree/removeDocByID", { id: disposable });
  await kernel("sqlite/flushTransaction");
  await check();
  assert.equal((await fetch(old)).status, 200);
  const report = (await get()).Devices.find((d) => d.ID === Actor).LastCheck;
  assert(
    report.Issues.some(
      (i) => i.Source === disposable && i.Reason === "missing",
    ),
  );
  await api({
    Action: "withdraw",
    Mode: "syncOnly",
    Source: disposable,
    Terminate: true,
    Reauth: pass,
  });
  assert.equal((await fetch(old)).status, 404);
  console.log(
    "PASS same-kernel deletion without an earlier live anchor stays pending; explicit author action withdraws old link",
  );
  await tap("任务与同步");
  await box
    .locator("summary")
    .filter({ hasText: "新增或移入待确认" })
    .first()
    .click({ timeout: 18000 });
  const next = box
    .locator(".lamp-pending .lamp-waiting")
    .filter({ hasText: "新稿甲站" })
    .filter({ hasText: unknownTitle });
  await next.getByRole("button", { name: "核对这一篇" }).click();
  await box
    .locator("[role=status]")
    .filter({ hasText: "可选" })
    .waitFor({ timeout: 30000 });
  assert.equal(
    await box.locator(".lamp-source-line > .lamp-check input:checked").count(),
    1,
  );
  await tap("生成各处读者预览");
  await tap("确认发布到此处");
  await box.getByText("复制链接", { exact: true }).waitFor({ timeout: 20000 });
  assert((await site(first)).Pages.some((a) => a.Source === unknown));
  assert(!(await site(second)).Pages.some((a) => a.Source === unknown));
  console.log(
    "PASS explicit sibling order kept, new entry appended, pending page reviewed singly on one site",
  );
}
