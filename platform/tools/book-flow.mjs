// Called only after desktop.mjs verifies an isolated, synthetic workspace.
import assert from "node:assert/strict";
import { setTimeout as delay } from "node:timers/promises";
import { screenshot } from "./runtime.mjs";

export async function bookFlow({ p, api, Actor, pass, box, tap }) {
  const kernel = async (route, body = {}) =>
    p.evaluate(
      async ({ route, body }) => {
        const response = await fetch("/api/" + route, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const result = await response.json();
        if (result.code !== 0) throw Error("fixture method " + route);
        return result.data;
      },
      { route, body },
    );
  const book = (
    await kernel("notebook/createNotebook", {
      name: "整本合成验证" + Date.now(),
    })
  ).notebook.id;
  assert.match(book, /^\d{14}-[a-z0-9]{7}$/);
  const root = async () => {
    const pos = await kernel("filetree/resolveDocPath", {
      notebook: book,
      start: { kind: "root" },
      segments: [],
    });
    assert(
      pos.status === "resolved" &&
        pos.start.id === null &&
        pos.start.notebook === book &&
        pos.start.revision,
    );
    return pos.start.revision;
  };
  for (let i = 0; i < 60; i++) {
    try {
      await root();
      break;
    } catch {
      await delay(150);
    }
  }
  const make = async (title, markdown, parentID = null) => {
    const id = await p.evaluate(() => window.Lute.NewNodeID());
    const revision = parentID
      ? (
          await kernel("filetree/getDocPaths", {
            notebook: book,
            ids: [parentID],
          })
        ).documents[0].revision
      : await root();
    const result = await kernel("filetree/createDocByParent", {
      id,
      notebook: book,
      parentID,
      expectedParentRevision: revision,
      title: { format: "plain", text: title },
      withMath: true,
      markdown,
    });
    assert(
      result.id === id &&
        result.document.notebook === book &&
        result.document.parentID === parentID,
    );
    return id;
  };
  const top = await make("公开入口", "## 选择路径\n\n合成公开父页");
  const child = await make("子页", "独立子文", top);
  const formula = await make(
    "计算与流程",
    "可读说明\n\n$$\nx^2 + y^2\n$$\n\n~~~mermaid\nflowchart LR\n甲 --> 乙\n~~~\n\n{{select '仅本机的查询字样'}}\n\n{{select * from blocks where id='" +
      top +
      "'}}",
  );
  const draft = await make("整树草稿", "草稿标记不上线");
  await make("子级草稿", "子级标记不上线", draft);
  await kernel("attr/setBlockAttrs", {
    id: draft,
    attrs: { "custom-draft": "1" },
  });
  await kernel("sqlite/flushTransaction");
  const order = await kernel("filetree/setSort", {
    docSorts: [
      { id: top, sort: 40 },
      { id: formula, sort: -2 },
    ],
  });
  assert(order.docIDs.includes(top) && order.docIDs.includes(formula));
  await kernel("sqlite/flushTransaction");
  const sorted = await kernel("query/sql", {
    stmt:
      "SELECT id,sort FROM blocks WHERE type='d' AND box='" +
      book +
      "' ORDER BY id LIMIT 100",
    mode: "readonly",
  });
  console.log(
    "Real custom setSort visible in SQL sort",
    sorted.find((r) => r.id === top)?.sort === 40 &&
      sorted.find((r) => r.id === formula)?.sort === -2,
  );
  const Target = (
    await api({ Action: "site", Name: "整本核对", Kind: "manual" })
  ).Target;
  const site = async () =>
    (await api({ Action: "snapshot" })).Dest.find((d) => d.ID === Target);
  await api({ Action: "activate", Target, Revision: (await site()).Revision });
  await api({
    Action: "grant",
    Target,
    Actor,
    Reauth: pass,
    Grant: { Rights: ["view", "preview", "publish", "update", "sync"] },
  });
  for (const Class of ["path", "restriction", "private"])
    await api({
      Action: "observeRule",
      Observer: { Root: book, Device: Actor, Class },
      Reauth: pass,
    });
  await tap("批量发布");
  if (!(await box.locator(".lamp-change-source").evaluate((el) => el.open)))
    await box.getByText("切换来源", { exact: true }).click();
  await box.locator("select").first().selectOption(book);
  await box.locator("select").nth(1).selectOption("book");
  await box.getByText("手册 · 整本核对", { exact: false }).click();
  await tap("检查变化与范围");
  await box
    .getByText("可选 3 篇，已排除或待核 2 篇。", { exact: true })
    .waitFor({ timeout: 20000 });
  const region = box
    .locator(".lamp-source-line")
    .filter({ hasText: "计算与流程" });
  for (const name of ["公式", "图表"]) {
    const area = region
      .locator("details")
      .filter({
        has: box
          .page()
          .locator("summary")
          .filter({ hasText: name + " ·" }),
      })
      .first();
    await area.locator("summary").click();
    await area.getByText("采用这段说明", { exact: true }).click();
  }
  const embed = region
    .locator("details")
    .filter({ hasText: "设为必要依赖" })
    .first();
  await embed.locator("summary").click();
  await embed.getByLabel("设为必要依赖", { exact: false }).check();
  await box.getByLabel("同级序号 · 公开入口", { exact: true }).fill("2");
  await box.getByLabel("同级序号 · 计算与流程", { exact: true }).fill("1");
  await tap("生成各处读者预览");
  await box.getByText("确认发布到此处", { exact: true }).waitFor();
  await box.getByText("嵌入查询已省略", { exact: false }).first().waitFor();
  const frameContents = [];
  for (const frame of await box.locator("iframe").all())
    frameContents.push(await frame.contentFrame().locator("body").innerText());
  const combined = frameContents.join(" ");
  assert(
    combined.includes("x²") &&
      combined.includes("甲 → 乙") &&
      combined.includes("已省略嵌入查询") &&
      !combined.includes("仅本机的查询字样") &&
      !combined.includes("子级标记不上线"),
  );
  await screenshot(p, "desktop-book-alternatives");
  await tap("确认发布到此处");
  await box.getByText("复制链接", { exact: true }).waitFor();
  const initial = await site();
  assert.equal(initial.Pages.length, 3);
  assert.equal(initial.Pages.find((a) => a.Source === child).Parent, top);
  assert.equal(initial.Pages.find((a) => a.Source === formula).Order, 0);
  const read = await (
    await fetch(initial.Pages.find((a) => a.Source === formula).URL)
  ).text();
  assert(
    read.includes("x²") &&
      read.includes("甲 → 乙") &&
      read.includes("已省略嵌入查询") &&
      !read.includes("仅本机的查询字样"),
  );
  const sent = initial.Pages.find((a) => a.Source === formula);
  assert(sent.Refs.some((r) => r.Source === top && r.Required));
  assert(
    read.includes("公开入口") &&
      !read.includes(top) &&
      !read.includes("select * from blocks"),
  );
  console.log(
    "PASS whole notebook, manual order, inherited draft, formula, diagram and omitted query shown in preview and published article",
  );
  console.log(
    "PASS explicit required single-target query shown as approved local reference without ID or query text",
  );
  if (process.env.LANTERN_TEST_ALTERNATIVES_ONLY === "yes") return;
  await api({
    Action: "sync",
    Target,
    Root: book,
    Owner: Actor,
    Mode: "all",
    Revision: initial.Revision,
  });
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
      .waitFor({ timeout: 24000 });
  };
  await check();
  await tap("任务与同步");
  const panel = box
    .locator("section")
    .filter({ hasText: "整本核对" })
    .filter({ has: box.page().getByText("新建同步稿", { exact: true }) })
    .last();
  await panel.getByText("新建同步稿", { exact: true }).click();
  const title = "公开新稿" + Date.now();
  await panel.getByLabel("新文档标题").fill(title);
  await panel.locator(".lamp-dynamic input[type=checkbox]").check();
  await panel.getByText("在思源创建并打开", { exact: true }).click();
  await box.waitFor({ state: "hidden", timeout: 15000 });
  await kernel("sqlite/flushTransaction");
  const receipt = (
    await kernel("filetree/resolveDocPath", {
      notebook: book,
      start: { kind: "root" },
      segments: [title],
    })
  ).resolved;
  assert(receipt?.id && receipt.parentID === null && receipt.notebook === book);
  await check();
  assert(!(await site()).Pages.some((a) => a.Source === receipt.id));
  await tap("任务与同步");
  const waiting = box.locator(".lamp-pending");
  await waiting.locator("summary").click();
  const blank = waiting.locator(".lamp-waiting").filter({ hasText: title });
  await blank.getByText("空白文档未发布", { exact: false }).waitFor();
  await blank.getByRole("button", { name: "核对这一篇" }).waitFor();
  console.log(
    "PASS empty draft stays locatable with its own reason and review control",
  );
  await p.keyboard.press("Escape");
  await box.waitFor({ state: "hidden" });
  const saved = Date.now();
  console.log(
    "RECEIPT checked, empty not published, panel closed, first save started",
    new Date(saved).toISOString(),
  );
  await kernel("block/appendBlock", {
    parentID: receipt.id,
    dataType: "markdown",
    data: "公开新稿正文",
  });
  await kernel("sqlite/flushTransaction");
  const lookup = async () =>
    (await site()).Pages.find((a) => a.Source === receipt.id);
  assert(!(await lookup()));
  await delay(Math.max(0, 50000 - (Date.now() - saved)));
  const lastSave = Date.now();
  assert(lastSave - saved >= 49980 && lastSave - saved < 52000);
  console.log(
    "RESAVE started",
    new Date(lastSave).toISOString(),
    "ms from first save",
    lastSave - saved,
  );
  await kernel("block/appendBlock", {
    parentID: receipt.id,
    dataType: "markdown",
    data: "最终修订",
  });
  await kernel("sqlite/flushTransaction");
  const flushed = Date.now();
  console.log("RESAVE flushed", new Date(flushed).toISOString());
  for (const offset of [12000, 40000, 59000, 59800]) {
    await delay(Math.max(0, lastSave + offset - Date.now()));
    assert(
      !(await lookup()),
      "a page appeared before the final 60-second boundary",
    );
    assert.equal(await box.count(), 0);
    console.log(
      "NOT LIVE",
      new Date().toISOString(),
      "ms from resave",
      Date.now() - lastSave,
    );
  }
  let fresh;
  while (Date.now() - lastSave < 102000) {
    fresh = await lookup();
    if (fresh) break;
    await delay(750);
  }
  assert(fresh && fresh.Version === 1 && fresh.Order > 1);
  assert(
    fresh.Updated - lastSave >= 60000,
    "server effective time precedes stability boundary",
  );
  assert(fresh.First === fresh.Updated, "unexpected previous version");
  const snapshot = await api({ Action: "snapshot" });
  const records = snapshot.Events.filter(
    (x) =>
      x.Action === "publish" && x.Source === receipt.id && x.Target === Target,
  );
  assert.equal(records.length, 1);
  assert.equal(await box.count(), 0);
  console.log(
    "EFFECTIVE",
    new Date(fresh.Updated).toISOString(),
    "ms from resave",
    fresh.Updated - lastSave,
    "ms from flush",
    fresh.Updated - flushed,
    "publish events",
    records.length,
    "version",
    fresh.Version,
  );
  const article = await (await fetch(fresh.URL)).text();
  assert(
    article.includes("公开新稿正文") &&
      article.includes("最终修订") &&
      !article.includes("草稿标记不上线"),
  );
  await delay(1300);
  assert.equal((await lookup()).Version, 1);
  assert.equal(
    (await api({ Action: "snapshot" })).Events.filter(
      (x) =>
        x.Action === "publish" &&
        x.Source === receipt.id &&
        x.Target === Target,
    ).length,
    1,
  );
  console.log(
    "PASS verified creation receipt and panel closed, second save at 50s, only final text published once after stability; observed",
    new Date().toISOString(),
  );
}
