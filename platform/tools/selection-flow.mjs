// The caller has already validated the exact disposable workspace, the
// synthetic fixture IDs and both loopback desktop processes.
import assert from "node:assert/strict";
import { screenshot } from "./runtime.mjs";

export async function selectionFlow({
  p,
  api,
  Actor,
  pass,
  book,
  table,
  box,
  tap,
}) {
  const kernel = (route, body = {}) =>
    p.evaluate(
      async ({ route, body }) => {
        const r = await fetch("/api/" + route, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const result = await r.json();
        if (result.code !== 0) throw Error("synthetic fixture " + route);
        return result.data;
      },
      { route, body },
    );
  const flush = () => kernel("sqlite/flushTransaction");
  const snap = () => api({ Action: "snapshot" });
  const site = async (id) => (await snap()).Dest.find((a) => a.ID === id);
  const page = async (id, src) =>
    (await site(id)).Pages.find((a) => a.Source === src);
  const init = async (Name) => {
    const target = (await api({ Action: "site", Kind: "manual", Name })).Target;
    await api({
      Action: "activate",
      Target: target,
      Revision: (await site(target)).Revision,
    });
    await api({
      Action: "grant",
      Target: target,
      Actor,
      Reauth: pass,
      Grant: { Rights: ["view", "preview", "publish", "update", "sync"] },
    });
    return target;
  };
  const first = await init("选格甲处"),
    second = await init("选格乙处");
  const choose = async (id, kind = "doc", both = true) => {
    await tap("批量发布");
    if (!(await box.locator(".lamp-change-source").evaluate((el) => el.open)))
      await box.getByText("切换来源", { exact: true }).click();
    await box.locator("select").first().selectOption(book);
    await box.getByLabel("当前文档 ID").fill(id);
    await box.locator("select").nth(1).selectOption(kind);
    for (const name of both ? ["选格甲处", "选格乙处"] : ["选格甲处"])
      await box
        .locator("label.lamp-check")
        .filter({ hasText: name })
        .first()
        .click();
    await tap("检查变化与范围");
    await box
      .locator("[role=status]")
      .filter({ hasText: "可选" })
      .waitFor({ timeout: 20000 });
  };
  const publish = async (count = 2, noop = false) => {
    await tap("生成各处读者预览");
    await box
      .locator("[role=status]")
      .filter({ hasText: "逐处核对后" })
      .waitFor({ timeout: 16000 });
    if (noop)
      assert.equal((await box.innerText()).match(/无变化/g)?.length, count);
    assert.equal(
      await box.getByText("确认发布到此处", { exact: true }).count(),
      count,
    );
    for (let j = 0; j < count; j++) {
      await box.getByText("确认发布到此处", { exact: true }).first().click();
      await box
        .getByText("复制链接", { exact: true })
        .nth(j)
        .waitFor({ timeout: 16000 });
    }
  };
  const check = async () => {
    await tap("任务与同步");
    await box.getByText("同步管理", { exact: true }).click();
    await tap("完整核对已发布来源");
    await box
      .locator("[role=status]")
      .filter({ hasText: "核对完成" })
      .waitFor({ timeout: 16000 });
    return box.locator(".lamp-differences .lamp-waiting").allInnerTexts();
  };
  const groups = async (label) => {
    const item = box
      .locator("details.lamp-dynamic")
      .filter({ hasText: label + " ·" })
      .first();
    await item.locator("summary").click();
    const group = (caption) =>
      item.locator(".lamp-destination-choice").filter({ hasText: caption });
    return [group("选格甲处"), group("选格乙处")];
  };
  await choose(table);
  const [a, b] = await groups("数据库表格");
  await a.getByText("说明 · 赤霞", { exact: true }).click();
  await b.getByText("主键 · 日出", { exact: true }).click();
  await publish();
  const read = async (target, id) =>
    (await fetch((await page(target, id)).URL)).text();
  const one = await read(first, table),
    two = await read(second, table);
  assert(
    one.includes("赤霞") && !one.includes("日出") && !one.includes("不对外"),
  );
  assert(
    two.includes("日出") && !two.includes("赤霞") && !two.includes("不对外"),
  );
  const formula = await p.evaluate(() => window.Lute.NewNodeID());
  await kernel("filetree/createDocByParent", {
    notebook: book,
    id: formula,
    parentID: null,
    title: { format: "plain", text: "核对公式" + Date.now() },
    withMath: true,
    markdown: "公式旁正文\n\n$$\nx^2 + y^2\n$$",
  });
  await flush();
  await choose(formula);
  const [fa, fb] = await groups("公式");
  await fa.getByLabel("公开说明", { exact: false }).fill("甲处平方说明");
  await fb.getByLabel("公开说明", { exact: false }).fill("乙处平方说明");
  await publish();
  assert((await read(first, formula)).includes("甲处平方说明"));
  assert((await read(second, formula)).includes("乙处平方说明"));
  assert.deepEqual(await check(), []);
  assert.deepEqual(await check(), []);
  console.log(
    "PASS two destinations with different approved cells and formula alternatives, two identical checks returned zero differences",
  );
  await choose(table);
  const [a2, b2] = await groups("数据库表格");
  assert(await a2.getByLabel("说明 · 赤霞", { exact: true }).isChecked());
  assert(!(await a2.getByLabel("主键 · 日出", { exact: true }).isChecked()));
  assert(await b2.getByLabel("主键 · 日出", { exact: true }).isChecked());
  assert(!(await b2.getByLabel("说明 · 赤霞", { exact: true }).isChecked()));
  await a2.scrollIntoViewIfNeeded();
  await screenshot(p, "selection-restored-cells");
  await publish(2, true);
  await choose(formula);
  const [fa2, fb2] = await groups("公式");
  assert.equal(
    await fa2.getByLabel("公开说明", { exact: false }).inputValue(),
    "甲处平方说明",
  );
  assert.equal(
    await fb2.getByLabel("公开说明", { exact: false }).inputValue(),
    "乙处平方说明",
  );
  await publish(2, true);
  for (const key of [first, second])
    for (const src of [table, formula])
      assert.equal((await page(key, src)).Version, 1);
  const carrier = (await kernel("block/getChildBlocks", { id: table })).find(
    (b) => b.type === "av",
  );
  const avID = carrier.markdown.match(/data-av-id="([\da-z-]+)"/)[1];
  const av = await kernel("av/renderAttributeView", {
    id: avID,
    blockID: carrier.id,
    page: 1,
    pageSize: 50,
    createIfNotExist: false,
    deferHTTPTemplates: true,
  });
  const itemID = av.view.rows.find((row) =>
    row.cells.some((c) => c.value?.block?.content === "日出"),
  ).id;
  const keyID = av.view.columns.find((col) => col.name === "说明").id;
  const changeCell = async (content) => {
    await kernel("av/setAttributeViewBlockAttr", {
      avID,
      itemID,
      keyID,
      value: { type: "text", text: { content } },
    });
    await flush();
  };
  await changeCell("核对单格修订");
  const cellChanges = await check();
  assert.equal(cellChanges.length, 1);
  assert(
    cellChanges[0].includes("选格甲处") &&
      cellChanges[0].includes("已选单元格") &&
      !cellChanges[0].includes("正文有变化"),
  );
  assert.deepEqual(await check(), cellChanges);
  await screenshot(p, "selection-single-change");
  await changeCell("赤霞");
  assert.deepEqual(await check(), []);
  for (const parentID of [table, formula])
    await kernel("block/appendBlock", {
      parentID,
      dataType: "markdown",
      data: "只追加公开正文",
    });
  await flush();
  const changes = await check();
  assert.equal(changes.length, 4);
  assert(
    changes.every(
      (row) => row.includes("正文有变化") && !row.includes("已选单元格"),
    ),
  );
  for (const src of [table, formula]) {
    await choose(src);
    await publish();
  }
  assert.deepEqual(await check(), []);
  for (const key of [first, second]) {
    for (const src of [table, formula])
      assert.equal((await page(key, src)).Version, 2);
    const body = await read(key, table),
      explanation = await read(key, formula);
    assert(
      body.includes("只追加公开正文") &&
        body.includes(key === first ? "赤霞" : "日出") &&
        !body.includes(key === first ? "日出" : "赤霞"),
    );
    assert(
      explanation.includes("只追加公开正文") &&
        explanation.includes(key === first ? "甲处平方说明" : "乙处平方说明"),
    );
  }
  console.log(
    "PASS no-op resubmissions kept v1; an approved cell changed only its own destination; body-only updates preserved both selected cells and explanations at v2",
  );
  const pattern = "**/api/av/renderAttributeView";
  await p.route(pattern, (r) => r.abort("failed"));
  try {
    const pending = await check();
    assert.equal(pending.length, 2);
    assert(
      pending.every(
        (text) => text.includes("动态内容待核") && !text.includes("正文有变化"),
      ),
    );
    await choose(table);
    await tap("生成各处读者预览");
    await box
      .locator("[role=status]")
      .filter({ hasText: "动态内容待核" })
      .waitFor();
    assert.equal(
      await box.getByText("确认发布到此处", { exact: true }).count(),
      0,
    );
    await screenshot(p, "selection-unavailable");
  } finally {
    await p.unroute(pattern);
  }
  assert.deepEqual(await check(), []);
  console.log(
    "PASS an unreadable view stayed pending for both destinations; no empty selection could replace a prior decision; recovered checks are clean",
  );
  const prefix = "/连续审阅" + Date.now();
  const make = (name, body) =>
    kernel("filetree/createDocWithMd", {
      notebook: book,
      path: prefix + (name ? "/" + name : ""),
      markdown: body,
    });
  const root = await make("", "发布父级"),
    existing = await make("已发兄弟", "保留");
  await flush();
  await choose(root, "tree", false);
  await box.getByLabel("同级序号 · 已发兄弟", { exact: true }).fill("8");
  await publish(1);
  const z = await make("逐篇甲", "新兄弟甲"),
    y = await make("逐篇乙", "新兄弟乙");
  await flush();
  for (const title of ["逐篇甲", "逐篇乙"]) {
    await check();
    await tap("任务与同步");
    const pending = box.locator(".lamp-pending");
    await pending.locator("summary").click();
    await pending
      .locator(".lamp-waiting")
      .filter({ hasText: title })
      .getByRole("button", { name: "核对这一篇" })
      .click();
    await box.getByText("核对成员 · 1 篇", { exact: true }).waitFor();
    await publish(1);
  }
  const old = await page(first, existing),
    added = await page(first, z),
    last = await page(first, y);
  assert.deepEqual([old.Order, added.Order, last.Order], [7, 8, 9]);
  assert(added.Parent === root && last.Parent === root && old.Version === 1);
  const mid = await read(first, z);
  assert(
    mid.includes('上一篇　<a href="' + old.URL + '"') &&
      mid.includes('下一篇　<a href="' + last.URL + '"'),
  );
  console.log(
    "PASS two individual approvals appended after sibling 8 as 9 and 10, with exact previous and next links",
  );
  const version = await kernel("system/version");
  // Use the actual desktop column menu, then verify the kernel's public view.
  // Only the fixture created by seed-fixture.mjs is modified.
  await p.keyboard.press("Escape");
  await box.waitFor({ state: "hidden" });
  const columnHeader = p
    .locator(".av__cell--header")
    .getByText("说明", { exact: true })
    .filter({ visible: true })
    .first();
  if (!(await columnHeader.count())) {
    const file = p
      .getByText("合成表格", { exact: true })
      .filter({ visible: true })
      .first();
    if (!(await file.count())) {
      const notebook = p
        .getByText("灯台合成测试", { exact: true })
        .filter({ visible: true })
        .first();
      await notebook
        .locator("..")
        .locator(".b3-list-item__toggle")
        .first()
        .click();
    }
    await file.dblclick();
  }
  await columnHeader.waitFor({ timeout: 14000 });
  await columnHeader.click();
  await p
    .getByText(/^(隐藏|隐藏字段)$/)
    .filter({ visible: true })
    .first()
    .click();
  let hidden = false;
  for (let j = 0; j < 30; j++) {
    const current = await kernel("av/renderAttributeView", {
      id: avID,
      blockID: carrier.id,
      page: 1,
      pageSize: 50,
      createIfNotExist: false,
      deferHTTPTemplates: true,
    });
    if (current.view.columns.find((c) => c.id === keyID)?.hidden === true) {
      hidden = true;
      break;
    }
    await p.waitForTimeout(140);
  }
  assert(hidden, "real column did not become hidden");
  await kernel("block/appendBlock", {
    parentID: table,
    dataType: "markdown",
    data: "只应送达乙处的键盘核对",
  });
  await flush();
  const priorA = await page(first, table),
    priorB = await page(second, table);
  const beforeA = await read(first, table),
    beforeB = await read(second, table);
  await p
    .locator("[data-topbar-entry='plugin:siyuan-lantern:lantern']")
    .first()
    .click();
  await box.getByRole("button", { name: "批量发布" }).waitFor();
  await choose(table);
  await box
    .locator(".lamp-dynamic")
    .filter({ hasText: "数据库表格" })
    .first()
    .locator("summary")
    .click();
  const previewButton = box.locator(".lamp-generate"),
    problem = box.locator(".lamp-recovery");
  assert.equal(await problem.count(), 1);
  assert((await problem.innerText()).includes("选格甲处"));
  const requests = [];
  const track = (r) => {
    if (!r.url().endsWith("/api/v1/device/action") || r.method() !== "POST")
      return;
    const v = r.postDataJSON();
    if (["group", "begin", "stage", "commit"].includes(v.Action))
      requests.push({
        action: v.Authorize ? "authorize-" + v.Action : v.Action,
        target: v.Intent?.Target,
      });
  };
  p.on("request", track);
  const focus = async (locator) =>
    locator.evaluate((el) => document.activeElement === el);
  const visibleWithin = async (locator) =>
    locator.evaluate((el) => {
      const frame = el.closest(".lantern-panel"),
        bounds = frame.getBoundingClientRect();
      const header = frame.querySelector("nav").getBoundingClientRect(),
        rect = el.getBoundingClientRect();
      return (
        rect.width > 0 &&
        rect.height > 0 &&
        rect.top >= Math.max(bounds.top, header.bottom) - 1 &&
        rect.bottom <= bounds.bottom + 1
      );
    });
  try {
    await box.locator(".lamp-destination-plan input").last().focus();
    await p.keyboard.press("Tab");
    assert(await focus(previewButton));
    await previewButton.evaluate((el) => el.scrollIntoView({ block: "end" }));
    const reset = problem.getByRole("checkbox");
    assert(!(await visibleWithin(reset)), "fixture is not a long form");
    await p.keyboard.press("Enter");
    const warning = problem.locator('[role="alert"]');
    await warning.waitFor();
    assert(await focus(reset));
    assert(
      (await visibleWithin(reset)) && (await visibleWithin(warning)),
      "focused error is off-screen",
    );
    assert.equal(await reset.getAttribute("aria-invalid"), "true");
    assert.equal(
      await reset.getAttribute("aria-describedby"),
      await warning.getAttribute("id"),
    );
    assert((await warning.innerText()).includes("动态内容待核"));
    assert((await warning.innerText()).includes("选格甲处"));
    assert.equal(requests.length, 0);
    assert.equal(
      await box.getByText("确认发布到此处", { exact: true }).count(),
      0,
    );
    await screenshot(p, "trial-invalid-" + process.platform + "-" + version);
    console.log(
      "PASS actual column hidden, Enter at bottom of long form focused the first invalid checkbox with a visible associated warning and zero candidates",
    );
    await p.keyboard.press("Space");
    assert(await reset.isChecked());
    await p.keyboard.press("Space");
    assert(!(await reset.isChecked()));
    await p.keyboard.press("Tab");
    const skip = problem.getByRole("button", { name: "本次跳过这个去向" });
    assert(await focus(skip));
    await p.keyboard.press("Enter");
    assert(await focus(previewButton));
    assert(!(await box.getByLabel(/本次包括.*选格甲处/).isChecked()));
    assert(await box.getByLabel(/本次包括.*选格乙处/).isChecked());
    assert(
      (await box.locator(".lamp-destination-plan").innerText()).includes(
        "本次已跳过",
      ),
    );
    assert.equal(requests.length, 0);
    await p.keyboard.press("Enter");
    const confirm = box.getByRole("button", { name: "确认发布到此处" });
    await confirm.waitFor({ timeout: 15000 });
    assert.equal(await confirm.count(), 1);
    assert.deepEqual(
      requests.map((r) => r.action),
      ["authorize-begin", "begin", "stage"],
    );
    assert.equal(requests[0].target, second);
    assert.equal(requests[1].target, second);
    assert(
      (await box.innerText()).includes("本次未送稿") &&
        (await box.innerText()).includes("选格甲处"),
    );
    const candidate = confirm.locator("xpath=ancestor::section[1]");
    assert((await candidate.innerText()).includes("选格乙处"));
    assert.equal(await read(first, table), beforeA);
    assert.equal(await read(second, table), beforeB);
    await screenshot(p, "trial-only-b-" + process.platform + "-" + version);
    for (let n = 0; n < 32 && !(await focus(confirm)); n++)
      await p.keyboard.press("Tab");
    assert(
      await focus(confirm),
      "publication confirmation not reachable by keyboard",
    );
    await p.keyboard.press("Enter");
    await box
      .getByText("复制链接", { exact: true })
      .waitFor({ timeout: 16000 });
    assert.deepEqual(
      requests.map((r) => r.action),
      ["authorize-begin", "begin", "stage", "commit"],
    );
    assert.deepEqual(await page(first, table), priorA);
    assert.equal(await read(first, table), beforeA);
    const currentB = await page(second, table);
    assert.equal(currentB.Version, priorB.Version + 1);
    assert.equal(currentB.URL, priorB.URL);
    const publicB = await read(second, table);
    assert(
      publicB.includes("只应送达乙处的键盘核对") &&
        publicB.includes("日出") &&
        !publicB.includes("赤霞"),
    );
    console.log(
      "PASS keyboard explicit destination skip: A unchanged, only B staged and confirmed once, no hidden cell or unintended publication",
      process.platform,
      version,
    );
  } finally {
    p.off("request", track);
  }
}
