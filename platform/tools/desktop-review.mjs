// Called only after desktop.mjs proves the disposable, unsynchronized host.
import assert from "node:assert/strict";
import { screenshot } from "./runtime.mjs";
import { setTimeout as delay } from "node:timers/promises";

export async function review({ p, api, Actor, pass, book, box, tap }) {
  const kernel = async (route, body = {}) =>
    p.evaluate(
      async ({ route, body }) => {
        const v = await (
          await fetch("/api/" + route, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          })
        ).json();
        if (v.code !== 0) throw Error("fixture operation " + route);
        return v.data;
      },
      { route, body },
    );
  const flush = () => kernel("sqlite/flushTransaction");
  const snap = () => api({ Action: "snapshot" });
  const site = async (id) => (await snap()).Dest.find((d) => d.ID === id);
  const grant = async (Target, rights) =>
    api({
      Action: "grant",
      Actor,
      Target,
      Grant: { Rights: rights },
      Reauth: pass,
    });
  const manual = (
    await api({ Action: "site", Kind: "manual", Name: "逐篇手册" })
  ).Target;
  await api({
    Action: "activate",
    Target: manual,
    Revision: (await site(manual)).Revision,
  });
  await grant(manual, [
    "view",
    "preview",
    "publish",
    "update",
    "sync",
    "withdraw",
  ]);
  for (const Class of ["path", "private", "restriction"])
    await api({
      Action: "observeRule",
      Observer: { Class, Device: Actor, Root: book },
      Reauth: pass,
    });
  const root = "本轮复验" + Date.now();
  const create = async (name, markdown) =>
    kernel("filetree/createDocWithMd", {
      notebook: book,
      path: "/" + root + (name ? "/" + name : ""),
      markdown,
    });
  const parent = await create("", "父页公开文字");
  const target = await create("目标", "目标正文");
  const image = async (color) =>
    p.evaluate(async (color) => {
      const canvas = document.createElement("canvas");
      canvas.width = 4;
      canvas.height = 4;
      const g = canvas.getContext("2d");
      g.fillStyle = color;
      g.fillRect(0, 0, 4, 4);
      const fd = new FormData();
      fd.append("assetsDirPath", "/assets/");
      fd.append(
        "file[]",
        await new Promise((r) => canvas.toBlob(r)),
        "同名示意.png",
      );
      const v = await (
        await fetch("/api/asset/upload", { method: "POST", body: fd })
      ).json();
      if (v.code !== 0 || v.data.succFiles.length !== 1)
        throw Error("image fixture");
      return v.data.succFiles[0].path;
    }, color);
  const sourceImage = await image("#2d7b64");
  const child = await create(
    "章节",
    "章节正文甲\n\n![示意](" + sourceImage + ")",
  );
  const stable = await create("相邻", "相邻内容");
  const broken = await create("临时读失败", "读取失败保留");
  const ref = await create(
    "引用",
    "不可缺少的目标 ((" + target + ' "本机不公开的别名"))',
  );
  await flush();
  const check = async () => {
    await tap("任务与同步");
    await box.getByText("同步管理", { exact: true }).click();
    await tap("完整核对已发布来源");
    await box
      .locator("[role=status]")
      .filter({ hasText: "核对完成" })
      .waitFor({ timeout: 20000 });
  };
  const choose = async (id, kind, where = "逐篇手册", follow = false) => {
    await tap("批量发布");
    if (!(await box.locator(".lamp-change-source").evaluate((el) => el.open)))
      await box.getByText("切换来源", { exact: true }).click();
    await box.locator("select").first().selectOption(book);
    await box.getByLabel("当前文档 ID").fill(id);
    await box.locator("select").nth(1).selectOption(kind);
    for (const dest of Array.isArray(where) ? where : [where])
      if (dest.startsWith("target:"))
        await box.locator('[data-destination="' + dest.slice(7) + '"]').click();
      else
        await box
          .locator("label.lamp-check")
          .filter({ hasText: dest })
          .first()
          .click();
    if (follow) await box.getByLabel("跟随来源，默认固定快照").check();
    await tap("检查变化与范围");
    await box
      .locator("[role=status]")
      .filter({ hasText: "可选" })
      .waitFor({ timeout: 20000 });
  };
  const preview = async () => {
    await tap("生成各处读者预览");
    await box
      .getByText("确认发布到此处", { exact: true })
      .waitFor({ timeout: 14000 });
  };
  const commit = async () => {
    await tap("确认发布到此处");
    await box
      .getByText("复制链接", { exact: true })
      .waitFor({ timeout: 12000 });
  };
  const quick = async (
    id,
    kind = "doc",
    where = "逐篇手册",
    follow = false,
  ) => {
    await choose(id, kind, where, follow);
    await preview();
    await commit();
  };
  const get = async (id) =>
    (await site(manual)).Pages.find((a) => a.Source === id);
  await quick(parent);
  assert.equal((await site(manual)).Scopes[parent].Kind, "doc");
  await choose(parent, "tree");
  await tap("生成各处读者预览");
  await box
    .locator("[role=status]")
    .filter({ hasText: "请核对并确认" })
    .waitFor();
  assert.equal((await site(manual)).Pages.length, 1);
  await box.getByLabel("确认将", { exact: false }).check();
  const mandatory = box
    .locator("details")
    .filter({ hasText: "设为必要依赖" })
    .first();
  await mandatory.locator("summary").click();
  await mandatory.getByLabel("设为必要依赖", { exact: false }).check();
  await box.getByLabel("同级序号 · 章节", { exact: true }).fill("8");
  await preview();
  await commit();
  const expanded = (await site(manual)).Scopes[parent];
  assert.equal(expanded.Kind, "tree");
  assert.equal(expanded.Mode, "manual");
  assert.equal(Object.keys(expanded.Baseline).length, 6);
  assert((await get(ref)).Refs.some((r) => r.Source === target && r.Required));
  console.log(
    "PASS desktop rejected silent expansion, explicit doc-to-tree baseline with six members, required reference selected in real UI",
  );
  await choose(child, "doc");
  await box.getByLabel("首篇公开标题", { exact: false }).fill("固定章节");
  await box.getByLabel("首篇公开摘要", { exact: false }).fill("章节摘要");
  await box.getByLabel("公开标签", { exact: false }).fill("行旅 地图");
  await box.getByLabel("选择首篇第一张图片作封面").check();
  await preview();
  await commit();
  const before = await get(child);
  assert(before.Parent === parent && before.Order === 7);
  await choose(child, "doc");
  await preview();
  assert((await box.innerText()).includes("无变化"));
  assert((await box.innerText()).includes("章节摘要"));
  await commit();
  const same = await get(child);
  assert.equal(same.Version, before.Version);
  assert.equal(same.URL, before.URL);
  assert.equal(same.Parent, parent);
  assert.equal(same.Order, 7);
  const picture = (await kernel("block/getChildBlocks", { id: child })).find(
    (b) => b.markdown.includes("assets/"),
  );
  assert(picture);
  await kernel("block/updateBlock", {
    id: picture.id,
    dataType: "markdown",
    data: "![示意](" + (await image("#ba6124")) + ")",
  });
  await flush();
  await check();
  const manualDiff = box.locator(".lamp-differences");
  assert((await manualDiff.innerText()).includes("同名换件"));
  assert((await manualDiff.innerText()).includes("逐篇手册"));
  assert.equal((await get(child)).Version, before.Version);
  await check();
  assert((await manualDiff.innerText()).includes("同名换件"));
  assert.equal((await get(child)).Version, before.Version);
  await screenshot(p, "followup-replacement-check");
  await choose(child, "doc");
  await box.getByLabel("选择首篇第一张图片作封面").check();
  await preview();
  assert((await box.innerText()).includes("同名换件"));
  assert((await box.innerText()).includes("原附件"));
  await screenshot(p, "review-replacement");
  await commit();
  const changed = await get(child);
  assert(
    changed.Title === "固定章节" &&
      changed.Version === before.Version + 1 &&
      changed.Parent === parent &&
      changed.Order === 7 &&
      changed.URL === before.URL,
  );
  await choose(child, "doc");
  await box.getByText("明确清除首篇的已有设置", { exact: true }).click();
  for (const label of [
    "恢复随源稿标题",
    "清空原摘要",
    "清空原标签",
    "清除原封面",
  ])
    await box.getByLabel(label, { exact: true }).check();
  await preview();
  assert(!(await box.innerText()).includes("章节摘要"));
  await commit();
  assert.equal((await get(child)).Title, "章节");
  console.log(
    "PASS single-page no-op leaves version, parent, order and link unchanged; same-name image diff and explicit metadata clearing",
  );
  await quick(target, "doc", "新建独立分享");
  const fixed = (await snap()).Dest.find(
    (d) => d.Kind === "share" && d.Pages.some((a) => a.Source === target),
  );
  assert(fixed?.Single && !fixed.Follow);
  await quick(parent, "tree", "新建独立分享", true);
  const follow = (await snap()).Dest.find(
    (d) =>
      d.Kind === "share" &&
      d.Follow &&
      d.Pages.some((a) => a.Source === target),
  );
  assert(follow);
  await grant(follow.ID, [
    "view",
    "preview",
    "update",
    "publish",
    "sync",
    "remove",
    "revoke",
  ]);
  const oldRef = await get(ref);
  await choose(ref, "doc");
  const dependency = box
    .locator("details")
    .filter({ hasText: "设为必要依赖" })
    .first();
  await dependency.locator("summary").click();
  const required = dependency.getByLabel("设为必要依赖", { exact: false });
  assert(await required.isChecked());
  await required.uncheck();
  await tap("生成各处读者预览");
  await box
    .locator("[role=status]")
    .filter({ hasText: "逐处确认将必要依赖" })
    .waitFor();
  await dependency
    .getByLabel("将必要依赖降为普通引用", { exact: false })
    .check();
  await preview();
  await box.getByText("已确认降为普通引用", { exact: false }).waitFor();
  await tap("取消此处候选");
  await box.getByText("已取消", { exact: true }).waitFor();
  await choose(ref, "doc");
  await preview();
  assert((await box.innerText()).includes("无变化"));
  assert((await box.innerText()).includes("必要依赖，目标失权后暂关本页"));
  await commit();
  assert.equal((await get(ref)).Version, oldRef.Version);
  await kernel("block/appendBlock", {
    parentID: ref,
    dataType: "markdown",
    data: "仅改正文后保留各处原关系",
  });
  await flush();
  await check();
  const differences = box
    .locator(".lamp-differences .lamp-waiting")
    .filter({ hasText: "正文有变化" });
  assert.equal(await differences.count(), 2);
  await choose(ref, "doc", ["逐篇手册", "target:" + follow.ID]);
  await dependency.locator("summary").click();
  const rules = dependency.getByLabel("设为必要依赖", { exact: false });
  assert.equal(await rules.count(), 2);
  assert(await dependency.getByLabel(/逐篇手册.*设为必要依赖/).isChecked());
  assert(!(await dependency.getByLabel(/分享.*设为必要依赖/).isChecked()));
  await tap("生成各处读者预览");
  await box
    .locator("[role=status]")
    .filter({ hasText: "逐处核对后" })
    .waitFor({ timeout: 18000 });
  assert((await box.innerText()).includes("文档「目标」"));
  assert((await box.innerText()).includes("必要依赖，目标失权后暂关本页"));
  assert((await box.innerText()).includes("普通引用，目标关闭后仅剥离引用"));
  await screenshot(p, "followup-relations");
  for (let idx = 0; idx < 2; idx++) {
    await box.getByText("确认发布到此处", { exact: true }).first().click();
    await box
      .getByText("复制链接", { exact: true })
      .nth(idx)
      .waitFor({ timeout: 15000 });
  }
  const edited = await get(ref);
  assert(edited.Version === oldRef.Version + 1 && edited.Refs[0].Required);
  const optional = (await site(follow.ID)).Pages.find((a) => a.Source === ref);
  assert(!optional.Refs[0].Required);
  console.log(
    "PASS explicit downgrade needs a second opt-in, cancelled candidate did not weaken policy; one body edit preserved distinct required and optional references across manual and following destinations",
  );
  const old = await get(target),
    c = await get(ref),
    b = await get(broken),
    safe = await get(stable);
  await check();
  assert(
    (await (await fetch(c.URL)).text()).includes("目标") &&
      !(await (await fetch(c.URL)).text()).includes("本机不公开的别名"),
  );
  const failPattern = "**/api/block/getBlockKramdown";
  await p.route(failPattern, async (route) => {
    if (route.request().postDataJSON()?.id === broken)
      return route.abort("failed");
    return route.continue();
  });
  try {
    await check();
    assert(
      (await snap()).Devices.find(
        (dev) => dev.ID === Actor,
      ).LastCheck.Issues.some(
        (i) => i.Source === broken && i.Reason === "missing",
      ),
    );
    assert.equal((await fetch(b.URL)).status, 200);
    const current = (
      await kernel("filetree/getDocPaths", { notebook: book, ids: [target] })
    ).documents[0];
    assert(
      current.id === target &&
        current.title.text === "目标" &&
        current.parentID === parent &&
        current.notebook === book,
    );
    await kernel("filetree/removeDocByID", { id: target });
    await flush();
    await check();
    for (let j = 0; j < 3 && (await get(target)); j++) {
      await delay(1000);
      await check();
    }
    assert(!(await get(target)), "trusted deletion not observed");
    assert.equal((await fetch(old.URL)).status, 404);
    assert.equal((await fetch(c.URL)).status, 404);
    const optionalRead = await fetch(optional.URL);
    assert.equal(optionalRead.status, 200);
    const optionalBody = await optionalRead.text();
    assert(
      optionalBody.includes("仅改正文后保留各处原关系") &&
        optionalBody.includes("未公开引用"),
    );
    assert.equal((await fetch(fixed.URL)).status, 200);
    assert.equal((await fetch(b.URL)).status, 200);
    assert.equal((await get(stable)).Version, safe.Version);
    assert(!(await site(follow.ID)).Pages.some((a) => a.Source === target));
    assert.equal((await fetch(safe.URL)).status, 200);
    console.log(
      "PASS observed deletion closed site and following copy; fixed, unreadable B and unchanged C preserved, required dependency held",
    );
  } finally {
    await p.unroute(failPattern);
  }
  const para = (await kernel("block/getChildBlocks", { id: ref })).find(
    (a) => a.type === "p",
  );
  await kernel("block/updateBlock", {
    id: para.id,
    dataType: "markdown",
    data: "作者复核后的安全正文",
  });
  await flush();
  await choose(ref, "doc");
  await preview();
  const held = (await snap()).Operations.find(
    (o) =>
      o.Target === manual && o.State === "review" && o.Sources.includes(ref),
  );
  assert(held);
  const candidate = await api({ Action: "query", ID: held.ID, Actor });
  assert(candidate.Pages[0].Preview.includes("安全正文"));
  await api({
    Action: "commit",
    Actor,
    ID: held.ID,
    Confirm: candidate.Confirm,
  });
  assert.equal((await fetch(old.URL)).status, 404);
  assert((await (await fetch(c.URL)).text()).includes("安全正文"));
  console.log(
    "PASS actual replacement candidate reopens only the reapproved required dependency",
  );
  await tap("任务与同步");
  const clear = box.getByText("更新此链接并清空", { exact: true }).first();
  await clear.waitFor({ timeout: 18000 });
  await clear.click();
  const confirm = box.locator("dialog[open]");
  await confirm.getByText("更新将移除", { exact: false }).waitFor();
  assert(
    await confirm
      .getByText("取消操作")
      .evaluate((b) => b === document.activeElement),
  );
  await confirm.getByText("确认执行").click();
  await confirm.getByText("剩余 0 篇", { exact: false }).waitFor();
  await confirm.getByText("取消操作").click();
  await box.getByText("已取消清空", { exact: false }).waitFor();
  assert.equal((await fetch(follow.URL)).status, 200);
  await clear.click();
  await confirm.getByText("确认执行").click();
  await confirm.getByText("剩余 0 篇", { exact: false }).waitFor();
  await screenshot(p, "review-clear-dialog");
  await confirm.getByText("确认执行").click();
  await box
    .locator("[role=status]")
    .filter({ hasText: "核对完成" })
    .waitFor({ timeout: 15000 });
  assert.equal((await fetch(follow.URL)).status, 404);
  assert.equal((await fetch(fixed.URL)).status, 200);
  console.log(
    "PASS update-to-empty uses both removal and revocation with two explicit confirmations",
  );
  if (process.env.LANTERN_TEST_PENDING_DELETE === "yes") {
    const title = root + "无凭据";
    const missing = await kernel("filetree/createDocWithMd", {
      notebook: book,
      path: "/" + title,
      markdown: "仅在本机验证缺失待核",
    });
    await flush();
    await quick(missing);
    const previous = await get(missing);
    assert.equal((await fetch(previous.URL)).status, 200);
    await check();
    const pattern = "**/api/file/readDir";
    await p.route(pattern, (route) => route.abort("failed"));
    try {
      const idCheck = (
        await kernel("filetree/getDocPaths", { notebook: book, ids: [missing] })
      ).documents[0];
      assert(
        idCheck.id === missing &&
          idCheck.notebook === book &&
          idCheck.title.text === title,
      );
      await kernel("filetree/removeDocByID", { id: missing });
      await flush();
      await check();
      await check();
      assert.equal((await fetch(previous.URL)).status, 200);
      assert.equal((await get(missing)).Version, previous.Version);
      const issues = (await snap()).Devices.find((d) => d.ID === Actor)
        .LastCheck.Issues;
      assert(
        issues.some((i) => i.Source === missing && i.Reason === "missing"),
      );
      await tap("任务与同步");
      await box
        .getByText("线上最后一版仍可能可读", { exact: false })
        .first()
        .waitFor();
      await box
        .getByText("打开后台发布记录，核对并撤回", { exact: true })
        .first()
        .waitFor();
    } finally {
      await p.unroute(pattern);
    }
    await check();
    assert.equal((await fetch(previous.URL)).status, 200);
    await api({
      Action: "withdraw",
      Mode: "syncOnly",
      Source: missing,
      Terminate: true,
      Reauth: pass,
    });
    assert.equal((await fetch(previous.URL)).status, 404);
    console.log(
      "PASS same-kernel removal with unreadable history remains pending on repeated checks and reconnection; author sync-only action closes the old page, no remote-device claim",
    );
  }
  const pairName = root + "改序";
  const pairParent = await kernel("filetree/createDocWithMd", {
    notebook: book,
    path: "/" + pairName,
    markdown: "排序父页",
  });
  const leaf = await kernel("filetree/createDocWithMd", {
    notebook: book,
    path: "/" + pairName + "/顺序子页",
    markdown: "排序叶页",
  });
  await flush();
  await choose(pairParent, "tree");
  const seq = box.getByLabel("同级序号 · 顺序子页", { exact: true });
  assert.equal(await seq.inputValue(), "2");
  await seq.fill("8");
  await preview();
  await commit();
  const oldLeaf = await get(leaf);
  assert.equal(oldLeaf.Order, 7);
  await choose(pairParent, "tree");
  assert.equal(await seq.inputValue(), "2");
  await preview();
  await commit();
  assert.equal((await get(leaf)).Order, 7);
  await choose(pairParent, "tree");
  await seq.fill("8");
  await seq.fill("2");
  await preview();
  await commit();
  const applied = await get(leaf);
  assert.equal(applied.Order, 1);
  assert.equal(applied.Version, oldLeaf.Version + 1);
  assert.equal(applied.URL, oldLeaf.URL);
  const syncScope = async (Mode) =>
    api({
      Action: "sync",
      Root: pairParent,
      Target: manual,
      Owner: Actor,
      Mode,
      Revision: (await site(manual)).Revision,
    });
  await syncScope("members");
  await check();
  await syncScope("manual");
  assert.equal((await site(manual)).Scopes[pairParent].Mode, "manual");
  await kernel("filetree/renameDocByID", { id: leaf, title: "更名子页" });
  await flush();
  await check();
  assert((await manualDiff.innerText()).includes("标题变化"));
  assert(!(await manualDiff.innerText()).includes("正文有变化"));
  await kernel("block/appendBlock", {
    parentID: leaf,
    dataType: "markdown",
    data: "新增正文一段",
  });
  await flush();
  await check();
  await check();
  const changedText = await manualDiff.innerText();
  assert(
    changedText.includes("更名子页") && changedText.includes("正文有变化"),
  );
  assert.equal((await get(leaf)).Version, applied.Version);
  await screenshot(p, "followup-manual-diff");
  await manualDiff
    .locator(".lamp-waiting")
    .filter({ hasText: "更名子页" })
    .getByRole("button", { name: "核对本处这一篇" })
    .click();
  await preview();
  await commit();
  assert.equal((await get(leaf)).Version, applied.Version + 1);
  await check();
  assert(!(await manualDiff.innerText()).includes("更名子页"));
  console.log(
    "PASS original order 8 untouched, explicit reset to indexed 2, paused-owner title/body diff survives repeated checks and one reviewed update clears the difference",
  );
  if (process.env.LANTERN_TEST_PAGE_201 === "yes") {
    const pendingName = root + "待核";
    const pendingRoot = await kernel("filetree/createDocWithMd", {
      notebook: book,
      path: "/" + pendingName,
      markdown: "独立待核根",
    });
    await flush();
    await quick(pendingRoot, "tree");
    const epoch = await p.evaluate(() => window.Lute.NewNodeID().slice(0, 15));
    const ids = [];
    for (let j = 1; j <= 201; j++) {
      const id = epoch + String(j).padStart(7, "0");
      const item = await kernel("filetree/createDocByParent", {
        id,
        notebook: book,
        parentID: pendingRoot,
        title: { format: "plain", text: "待审第" + j + "篇" },
        markdown: "普通新增未自动公开",
      });
      assert.equal(item.id, id);
      ids.push(id);
    }
    await flush();
    await check();
    await tap("任务与同步");
    const pages = box.locator(".lamp-pending");
    await pages.locator("summary").click();
    const jump = pages.getByLabel("跳至", { exact: false });
    await jump.selectOption("8");
    const row = pages.locator(".lamp-waiting").first();
    assert((await row.innerText()).includes("201 · "));
    assert((await row.innerText()).includes("普通新增"));
    const chosen = ((await row.innerText()).match(/\d{14}-[a-z0-9]{7}/) ||
      [])[0];
    assert(ids.includes(chosen));
    await screenshot(p, "followup-pending-201");
    await row.getByRole("button", { name: "核对这一篇" }).click();
    await box.getByText("核对成员 · 1 篇", { exact: true }).waitFor();
    await preview();
    await commit();
    const delivered = (await site(manual)).Pages.filter((a) =>
      ids.includes(a.Source),
    );
    assert(
      delivered.length === 1 &&
        delivered[0].Source === chosen &&
        delivered[0].Parent === pendingRoot,
    );
    console.log(
      "PASS 201 ordinary new pages in a real notebook, page 9 lists item 201 with a reason, only that member approved and original parent retained",
    );
  }
}
