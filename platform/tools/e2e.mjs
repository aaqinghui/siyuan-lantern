import assert from "node:assert/strict";
import { chromium, webkit, firefox } from "playwright";
import { Client, uid } from "../plugin/src/client.ts";
import { hash } from "../plugin/src/source.ts";
import { lostReply } from "./network.mjs";
import { server, screenshot } from "./runtime.mjs";
const stop = new AbortController();
const { base, proof, close } = await server();
const pass = uid(),
  password = uid();
const browsers = [];
const synthetic = (src, markdown) => ({
  Source: src,
  Title: src === "guide" ? "安装指南" : "配置手册",
  Order: src === "guide" ? 0 : 1,
  Alias: src,
  Markdown: markdown,
  Summary: "合成样本 · 公开摘要",
  Ancestors: ["book"],
  Files: [],
  Refs: [],
  Blocks: [],
  Tags: [],
  Cover: "",
  Parent: "",
  Stamp: uid(),
});
const errors = [];
const ui = async (engine, width, height, dark = false) => {
  const b = await engine.launch(
    engine === firefox && process.env.LANTERN_FIREFOX
      ? {
          executablePath: process.env.LANTERN_FIREFOX,
          ...(process.env.LANTERN_FIREFOX_HOME
            ? {
                env: {
                  ...process.env,
                  HOME: process.env.LANTERN_FIREFOX_HOME,
                  CFFIXED_USER_HOME: process.env.LANTERN_FIREFOX_HOME,
                },
              }
            : {}),
        }
      : {},
  );
  browsers.push(b);
  const ctx = await b.newContext({
    viewport: { width, height },
    colorScheme: dark ? "dark" : "light",
    acceptDownloads: true,
    locale: "zh-CN",
  });
  if (engine === chromium)
    await ctx.grantPermissions(["clipboard-read", "clipboard-write"], {
      origin: base,
    });
  const p = await ctx.newPage();
  p.setDefaultTimeout(6000);
  p.on("pageerror", (e) => errors.push(e.name));
  return p;
};
const openNav = async (p) => {
  const show = p.getByRole("button", { name: "展开导航", exact: true });
  if (await show.isVisible()) await show.click();
};
const click = async (p, text) => {
  if (
    [
      "概览",
      "站点",
      "独立分享",
      "发布记录",
      "同步与设备",
      "平台设置",
      "维护",
      "退出登录",
    ].includes(text)
  )
    await openNav(p);
  await p.getByRole("button", { name: text, exact: true }).first().click();
};
const overflow = async (p) =>
  assert.ok(
    await p.evaluate(
      () =>
        document.documentElement.scrollWidth <=
        document.documentElement.clientWidth + 1,
    ),
    "horizontal overflow",
  );
async function api(p, body) {
  const r = await p.evaluate(
    async (body) => {
      const res = await fetch("/api/v1/admin/action", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Lantern": "1" },
        body: JSON.stringify(body),
      });
      return { ok: res.ok, value: await res.json() };
    },
    { ID: uid(), ...body },
  );
  if (!r.ok) throw Error("HTTP " + body.Action + " " + r.value.Error);
  return r.value;
}
try {
  const p = await ui(chromium, 1400, 960);
  await p.goto(base + "admin/");
  await p.locator("input[type=password]").waitFor();
  assert.equal(await p.getByRole("alert").count(), 0);
  await screenshot(p, "desktop-login");
  await click(p, "首次认领");
  await p.locator("input[type=password]").fill(proof);
  await click(p, "核验部署资格");
  await p.getByLabel("平台名称").fill("山海笔记");
  await click(p, "保存进度");
  await p.getByText("已保存未生效的设置", { exact: false }).waitFor();
  await p.reload();
  await click(p, "首次认领");
  await p.locator("input[type=password]").fill(proof);
  await click(p, "核验部署资格");
  assert.equal(await p.getByLabel("平台名称").inputValue(), "山海笔记");
  await p.locator("input[type=password]").last().fill(pass);
  await click(p, "确认认领");
  await p.getByText("单独保存恢复证明").waitFor();
  const recovery = await p.locator(".warning code").innerText();
  await click(p, "已安全保存");
  const blank = await api(p, { Action: "snapshot" });
  assert.equal(blank.Dest.length, 0);
  await overflow(p);
  await screenshot(p, "desktop-overview");
  const c = new Client(base, stop.signal);
  const pair = await c.pair("隔离桌面");
  await click(p, "刷新状态");
  await click(p, "同步与设备");
  await p.getByLabel("配对码").fill(pair.Code);
  await click(p, "批准配对");
  await p.locator("dialog[open] input").fill(pass);
  await click(p, "确认执行");
  await click(p, "配置授权");
  for (const text of ["查看", "审阅预览", "新建分享"])
    await p.getByLabel(text, { exact: true }).check();
  await click(p, "保存授权");
  await p.locator("dialog[open] input").fill(pass);
  await click(p, "确认执行");
  await p.waitForFunction(
    () =>
      !document.querySelector("dialog[open]") &&
      !document.body.innerText.includes("正在处理，请等待核实"),
  );
  assert.ok((await c.snapshot()).New.Rights.includes("create"));
  const a = synthetic(
    "guide",
    "# 开始阅读\n\n青禾 Mixed42\n\n- [x] 准备工具\n- [ ] 安装\n\n| 参数 | 说明 |\n|---|---|\n|安装|完成|\n\n~~~js\nconst value = 42\n~~~\n\n[[file:0]]\n\n[[file:1]]\n\n[[ref:0]]",
  );
  const extra = synthetic("config", "## 浏览配置\n\n暮雪");
  extra.Parent = "guide";
  extra.Ancestors.push("guide");
  a.Refs = [{ Source: "secret" }];
  a.Cover = "0";
  for (const [Name, content] of [
    ["说明.txt", Buffer.from("附件 · 合成样本")],
    [
      "示意.png",
      Buffer.from(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
        "base64",
      ),
    ],
  ]) {
    a.Files.push({
      Name,
      Size: content.length,
      Hash: await hash(content),
      content,
    });
  }
  a.Files.reverse();
  const make = async (intent, pages = [a, extra]) => {
    const staged = await c.stage(
      { Target: "new", Root: "book", Kind: "book", ...intent },
      pages,
    );
    assert(staged.Pages[0].Preview.includes("未公开引用"));
    const out = await c.call({
      Action: "commit",
      ID: staged.ID,
      Confirm: staged.Confirm,
    });
    assert(out.Available);
    return out;
  };
  const pub = await make({ Single: true, Duration: 604800000 }, [a]);
  assert.equal(pub.Deadline - pub.Effective, 604800000);
  const share = await make({ Password: password, Duration: 86400000 }),
    secondPassword = uid(),
    second = await make({ Password: secondPassword });
  const recovered = await lostReply(c, base, synthetic("receipt", "断点恢复"));
  const admin = await api(p, { Action: "snapshot" });
  assert.equal(admin.Dest.filter((d) => d.Kind !== "share").length, 0);
  assert.equal((await c.snapshot()).Dest.length, 0);
  if (process.env.LANTERN_TEST_FIREFOX === "yes") {
    const fox = await ui(firefox, 420, 860);
    await fox.goto(base + "admin/");
    await fox.getByLabel("登录口令").fill(pass);
    await click(fox, "登录");
    await fox.getByText("待处理", { exact: true }).first().waitFor();
    await overflow(fox);
    await click(fox, "独立分享");
    await overflow(fox);
    await screenshot(fox, "firefox-admin");
    await fox.goto(share.URL);
    await fox.getByLabel("访问密码").fill(password);
    await fox.keyboard.press("Enter");
    await fox.getByRole("search").waitFor();
    await fox.getByLabel("搜索", { exact: true }).fill("青禾");
    await fox.keyboard.press("Enter");
    await fox.getByText("1 篇结果").waitFor();
    await fox.locator(".row h2 a").first().click();
    await fox.getByText("未公开引用").waitFor();
    await overflow(fox);
    await screenshot(fox, "firefox-reader");
    console.log(
      "PASS Firefox narrow admin, password, Chinese search and reading",
    );
  }
  const reader = await ui(chromium, 390, 844);
  await reader.goto(share.URL);
  assert.equal(await reader.locator("h1").innerText(), "验证访问密码");
  await reader.locator("input[type=password]").focus();
  await reader.keyboard.type("wrong");
  await reader.keyboard.press("Enter");
  await reader.getByText("密码未通过", { exact: false }).waitFor();
  await reader.keyboard.type(password);
  await reader.keyboard.press("Enter");
  await reader.getByRole("search").waitFor();
  await overflow(reader);
  await reader
    .getByRole("searchbox")
    .or(reader.getByLabel("搜索", { exact: true }))
    .first()
    .focus();
  await reader.keyboard.insertText("青禾");
  await reader.keyboard.press("Enter");
  await reader.getByText("1 篇结果").waitFor();
  await reader.locator(".row h2 a").first().focus();
  await reader.keyboard.press("Enter");
  await reader.getByText("未公开引用").waitFor();
  await overflow(reader);
  const url = reader.url(),
    asset = await reader.locator(".zoom").first().getAttribute("href");
  assert.equal(
    (
      await reader.request.get(asset, { headers: { Range: "bytes=1-3" } })
    ).status(),
    206,
  );
  await reader.locator("#nav > summary").focus();
  await reader.keyboard.press("Enter");
  await reader.locator("#nav a").first().waitFor();
  await reader.locator(".outline a").first().focus();
  await reader.keyboard.press("Enter");
  await reader.bringToFront();
  await reader.locator(".copycode").focus();
  await reader.keyboard.press("Enter");
  await reader.locator("#notice").filter({ hasText: "已复制" }).waitFor();
  assert(
    (await reader.evaluate(() => navigator.clipboard.readText())).includes(
      "const value = 42",
    ),
  );
  await reader.locator(".zoom").focus();
  await reader.keyboard.press("Enter");
  await reader.locator("dialog[open]").waitFor();
  await reader.keyboard.press("Escape");
  assert(
    await reader.locator(".zoom").evaluate((n) => n === document.activeElement),
  );
  await reader.locator("dialog[open]").waitFor({ state: "hidden" });
  const download = reader.waitForEvent("download", { timeout: 12000 });
  await reader.locator(".download").last().focus();
  assert(
    await reader
      .locator(".download")
      .last()
      .evaluate((a) => a === document.activeElement),
  );
  await reader.keyboard.press("Enter");
  await download;
  await reader.evaluate(() => (document.documentElement.style.zoom = "2"));
  await overflow(reader);
  await reader.evaluate(() => (document.documentElement.style.zoom = "1"));
  await reader
    .locator("#notice")
    .filter({ hasText: "已复制" })
    .waitFor({ state: "hidden" });
  await screenshot(reader, "mobile-article");
  const lengthy = await reader.goto(
    share.URL + "search?q=" + encodeURIComponent("查".repeat(81)),
  );
  assert.equal(lengthy?.status(), 422);
  await reader.getByText("本次查找未完成", { exact: true }).waitFor();
  await overflow(reader);
  await screenshot(reader, "mobile-search-error");
  await reader.getByLabel("关键词", { exact: true }).fill("青禾");
  await reader.keyboard.press("Enter");
  await reader.getByText("1 篇结果").waitFor();
  console.log(
    "PASS oversized query explains the limit, accessible retry returns the authorized result",
  );
  await reader.goto(second.URL);
  assert.equal(await reader.locator("h1").innerText(), "验证访问密码");
  await reader.goto(url);
  await reader.setViewportSize({ width: 1360, height: 1024 });
  await click(reader, "切换明暗");
  await overflow(reader);
  await screenshot(reader, "desktop-article");
  // A second anonymous browser walks the complete path with Tab/Enter at 200%.
  const zoomed = await ui(chromium, 780, 1100);
  await zoomed.addInitScript(() =>
    document.addEventListener(
      "DOMContentLoaded",
      () => (document.documentElement.style.zoom = "2"),
    ),
  );
  const tabTo = async (selector) => {
    for (let i = 0; i < 55; i++) {
      if (
        await zoomed.evaluate(
          (sel) => document.activeElement?.matches(sel),
          selector,
        )
      )
        return;
      await zoomed.keyboard.press("Tab");
    }
    throw Error("keyboard unreachable: " + selector);
  };
  await zoomed.goto(share.URL);
  await tabTo("input[type=password]");
  await zoomed.keyboard.type("wrong");
  await zoomed.keyboard.press("Enter");
  await zoomed.getByText("密码未通过", { exact: false }).waitFor();
  await tabTo("input[type=password]");
  await zoomed.keyboard.type(password);
  await zoomed.keyboard.press("Enter");
  await zoomed.getByRole("search").waitFor();
  await tabTo("[name=q]");
  await zoomed.keyboard.insertText("青禾");
  await zoomed.keyboard.press("Enter");
  await zoomed.getByText("1 篇结果").waitFor();
  await tabTo(".row h2 a");
  await zoomed.keyboard.press("Enter");
  await zoomed.getByText("未公开引用").waitFor();
  await tabTo("#nav > summary");
  await zoomed.keyboard.press("Enter");
  await zoomed.locator("#nav a").first().waitFor();
  await tabTo(".outline a");
  const position = await zoomed.evaluate(() => ({
    y: scrollY,
    x: scrollX,
    hash: location.hash,
  }));
  await zoomed.keyboard.press("Enter");
  await zoomed.waitForFunction(() => location.hash.startsWith("#h-"));
  await tabTo(".copycode");
  await zoomed.keyboard.press("Enter");
  await zoomed.locator("#notice").filter({ hasText: "已复制" }).waitFor();
  await tabTo(".zoom");
  await zoomed.keyboard.press("Enter");
  await zoomed.locator("dialog[open]").waitFor();
  await zoomed.keyboard.press("Escape");
  assert(
    await zoomed.locator(".zoom").evaluate((n) => n === document.activeElement),
  );
  await tabTo(".download");
  const saved = zoomed.waitForEvent("download");
  await zoomed.keyboard.press("Enter");
  await saved;
  await overflow(zoomed);
  await screenshot(zoomed, "reader-200");
  await tabTo("#return-point");
  await zoomed.keyboard.press("Enter");
  await zoomed.waitForFunction(
    (pos) =>
      document.activeElement === document.querySelector(".outline a") &&
      Math.abs(scrollY - pos.y) <= 2 &&
      Math.abs(scrollX - pos.x) <= 2 &&
      location.hash === pos.hash,
    position,
  );
  console.log(
    "PASS 200% keyboard jump, attachment and return to the exact outline link, hash and both scroll coordinates",
  );
  assert(
    await zoomed.evaluate(() => document.documentElement.style.zoom === "2"),
  );
  const mobile = await ui(webkit, 390, 844, true);
  await mobile.goto(base + "admin/");
  await mobile.getByLabel("登录口令").fill(pass);
  await click(mobile, "登录");
  await mobile.getByText("待处理", { exact: true }).first().waitFor();
  await click(mobile, "独立分享");
  await overflow(mobile);
  await screenshot(mobile, "mobile-shares");
  await click(mobile, "站点");
  await click(mobile, "＋ 新建站点");
  await mobile.getByLabel("站名", { exact: true }).fill("山海手册");
  await click(mobile, "保存草拟站点");
  await click(mobile, "确认执行");
  await click(mobile, "核对并启用");
  await click(mobile, "启用空站");
  await click(mobile, "确认执行");
  await mobile.getByText("停用站点", { exact: true }).waitFor();
  await overflow(mobile);
  await mobile.locator(".flash").waitFor({ state: "hidden" });
  await screenshot(mobile, "mobile-site");
  // All administrative writes below use WebKit at phone width. Use separate
  // objects so this sequence cannot accidentally change the A28 multi-member case.
  const mobileSnapshot = () => api(mobile, { Action: "snapshot" });
  async function mobileConfirm(reauth = false, refresh = true) {
    const dialog = mobile.locator("dialog[open]");
    if (reauth) await dialog.locator("input").fill(pass);
    const event = mobile.waitForResponse(
      (res) => {
        if (!res.url().endsWith("/api/v1/admin/action")) return false;
        return (
          res.request().postDataJSON().Action ===
          (refresh ? "snapshot" : "drill")
        );
      },
      { timeout: 12000 },
    );
    await click(mobile, "确认执行");
    assert((await event).ok());
    await mobile.waitForFunction(
      () =>
        !document.querySelector("dialog[open]") &&
        !document.body.innerText.includes("正在处理，请等待核实"),
    );
    assert.equal(await mobile.locator("[role=alert]").count(), 0);
    await overflow(mobile);
  }
  const side = (await mobileSnapshot()).Dest.find((a) => a.Name === "山海手册");
  assert.equal((await reader.request.get(side.URL)).status(), 200);
  await click(mobile, "停用站点");
  await mobileConfirm();
  assert.equal((await reader.request.get(side.URL)).status(), 404);
  assert.equal((await reader.request.get(pub.URL)).status(), 200);
  await reader.goto(second.URL);
  await reader.getByLabel("访问密码").fill(secondPassword);
  await reader.keyboard.press("Enter");
  await reader.getByRole("search").waitFor();
  const previous = await reader.request.get(second.URL);
  assert.equal(previous.status(), 200);
  await click(mobile, "独立分享");
  const b = (await mobileSnapshot()).Dest.find((a) => a.URL === second.URL);
  await mobile.locator("button.card#entry-" + b.ID).click();
  await click(mobile, "链接保护");
  await screenshot(mobile, "mobile-protection");
  const changed = uid();
  await mobile.getByLabel("新访问密码").fill(changed);
  await click(mobile, "设置密码");
  await mobileConfirm();
  assert.equal((await reader.request.get(second.URL)).status(), 401);
  await reader.goto(second.URL);
  await reader.getByLabel("访问密码").fill(secondPassword);
  await reader.keyboard.press("Enter");
  await reader.getByText("密码未通过", { exact: false }).waitFor();
  await reader.getByLabel("访问密码").fill(changed);
  await reader.keyboard.press("Enter");
  await reader.getByRole("search").waitFor();
  assert.equal((await reader.request.get(share.URL)).status(), 200);
  const deadline = await mobile.evaluate(() => {
    const t = new Date(Date.now() + 3600000);
    return new Date(t.getTime() - t.getTimezoneOffset() * 60000)
      .toISOString()
      .slice(0, 16);
  });
  await mobile.getByLabel("截止时间", { exact: true }).fill(deadline);
  await click(mobile, "确认改期");
  await mobileConfirm();
  const shortened = (await mobileSnapshot()).Dest.find((a) => a.ID === b.ID);
  assert(
    shortened.Deadline > Date.now() &&
      shortened.Deadline <= Date.now() + 3600000,
  );
  assert.equal((await reader.request.get(second.URL)).status(), 401);
  assert.equal((await reader.request.get(share.URL)).status(), 200);
  console.log(
    "PASS mobile stop, password change, previous password rejected, shorter date, unrelated collection still open",
  );
  const trial = new Client(base, stop.signal);
  const otherPair = await trial.pair("备用合成设备");
  await Promise.all([
    mobile.waitForResponse((r) => r.url().endsWith("/api/v1/admin/action")),
    click(mobile, "刷新状态"),
  ]);
  await click(mobile, "同步与设备");
  const rowDevice = mobile
    .locator(".item")
    .filter({ hasText: "备用合成设备" })
    .first();
  await rowDevice.getByLabel("配对码").fill(otherPair.Code);
  await rowDevice.getByRole("button", { name: "批准配对" }).click();
  await mobileConfirm(true);
  await trial.snapshot();
  await rowDevice.getByRole("button", { name: "撤销设备" }).click();
  await mobileConfirm(true);
  await assert.rejects(trial.snapshot());
  await c.snapshot();
  console.log("PASS mobile pair and revoke, only that device loses contact");
  for (const [Kind, Name] of [
    ["blog", "山海札记"],
    ["manual", "旅行手册"],
    ["wiki", "地理知识库"],
  ]) {
    const Target = (
      await api(p, {
        Action: "site",
        Kind,
        Name,
        Intro: "沿山脊前行，在雨停前抵达营地。",
        Policy: {
          Discover: "on",
          Index: "off",
          Feed: Kind === "blog" ? "on" : "off",
        },
      })
    ).Target;
    const get = async () =>
      (await api(p, { Action: "snapshot" })).Dest.find((d) => d.ID === Target);
    await api(p, {
      Action: "activate",
      Target,
      Revision: (await get()).Revision,
    });
    await api(p, {
      Action: "grant",
      Actor: pair.Device,
      Target,
      Grant: { Rights: ["view", "preview", "publish", "update", "sync"] },
      Reauth: pass,
    });
    const parent = synthetic("ridge", "## 行前清单\n\n带上地图和水。");
    parent.Title = "沿山脊向北";
    parent.Tags = ["出行", "山野"];
    const child = synthetic("camp", "## 营地\n\n雨停后继续出发。");
    child.Title = "第一个营地";
    child.Parent = "ridge";
    child.Ancestors.push("ridge");
    const proposal = await c.stage({ Target, Kind: "book", Root: "book" }, [
      parent,
      child,
    ]);
    await c.call({
      Action: "commit",
      ID: proposal.ID,
      Confirm: proposal.Confirm,
    });
    const d = await get();
    await reader.goto(d.URL);
    await overflow(reader);
    await reader.getByText("沿山脊向北").first().waitFor();
    await screenshot(reader, "desktop-" + Kind);
    if (Kind === "manual") {
      await reader.goto(d.URL + "search?q=" + encodeURIComponent("地图"));
      await reader.getByText("1 篇结果").waitFor();
      const hit = reader
        .locator(".section-hit")
        .filter({ hasText: "行前清单" });
      await hit.waitFor();
      await screenshot(reader, "manual-section-hit");
      await hit.click();
      await reader.waitForFunction(
        () =>
          /^#h-[0-9a-f]{14}$/.test(location.hash) &&
          document
            .getElementById(location.hash.slice(1))
            ?.textContent?.includes("行前清单"),
      );
      console.log("PASS manual body keyword opens the matching section anchor");
    }
    await reader.setViewportSize({ width: 375, height: 760 });
    await reader.goto(d.Pages.find((x) => x.Source === "ridge").URL);
    await overflow(reader);
    await screenshot(reader, "mobile-" + Kind);
    await reader.setViewportSize({ width: 1360, height: 1024 });
    if (Kind === "blog") {
      assert.equal((await reader.request.get(d.URL + "feed")).status(), 200);
    }
  }
  const wikiForScope = (await mobileSnapshot()).Dest.find(
    (d) => d.Name === "地理知识库",
  );
  const createCollection = async (follow, single = false) => {
    const source = synthetic("separate", "原始独立成员");
    source.Title = "保留在原集合";
    const input = await c.stage(
      {
        Target: "new",
        Root: source.Source,
        Kind: single ? "doc" : "tree",
        Single: single,
        Follow: follow,
      },
      [source],
    );
    const created = await c.call({
      Action: "commit",
      ID: input.ID,
      Confirm: input.Confirm,
    });
    await api(mobile, {
      Action: "grant",
      Actor: pair.Device,
      Target: created.Target,
      Grant: { Rights: ["view", "preview", "publish", "update", "sync"] },
      Reauth: pass,
    });
    return created.Target;
  };
  const followingCollection = await createCollection(true);
  const fixedCollection = await createCollection(false);
  const followingSingle = await createCollection(true, true);
  const inspectScope = async (target, tab) => {
    await Promise.all([
      mobile.waitForResponse(
        (r) =>
          r.url().endsWith("/api/v1/admin/action") &&
          r.request().postDataJSON().Action === "snapshot",
      ),
      click(mobile, "刷新状态"),
    ]);
    await click(mobile, tab);
    await mobile.locator("button.card#entry-" + target).click();
    await click(mobile, "来源与同步");
    await mobile.getByText("已送达的来源", { exact: true }).waitFor();
  };
  for (const [target, tab] of [
    [wikiForScope.ID, "站点"],
    [followingCollection, "独立分享"],
    [fixedCollection, "独立分享"],
  ]) {
    const root = "expandroot";
    const parent = synthetic(root, "确认扩围前只有这一篇");
    parent.Title = "手动范围";
    const staged = await c.stage({ Target: target, Root: root, Kind: "doc" }, [
      parent,
    ]);
    const issued = await c.call({
      Action: "commit",
      ID: staged.ID,
      Confirm: staged.Confirm,
    });
    const currentScope = async () =>
      (await mobileSnapshot()).Dest.find((d) => d.ID === issued.Target);
    const before = await currentScope();
    assert.equal(before.Scopes[root].Kind, "doc");
    if (tab === "独立分享") {
      assert.equal(before.Single, false);
      assert.equal(before.Follow, target === followingCollection);
      assert.equal(before.Pages.length, 2);
      assert.equal(before.Scopes.separate.Kind, "tree");
    }
    await inspectScope(issued.Target, tab);
    if (target === fixedCollection) {
      assert.equal(
        await mobile.getByRole("button", { name: "扩展为同根子树" }).count(),
        0,
      );
      continue;
    }
    const area = mobile.locator(".item").filter({ hasText: root });
    const expand = area.getByRole("button", { name: "扩展为同根子树" });
    await expand.click();
    await mobile
      .locator("dialog[open]")
      .getByText("重建基准", { exact: false })
      .waitFor();
    await click(mobile, "取消");
    assert.equal((await currentScope()).Scopes[root].Kind, "doc");
    await expand.click();
    await mobileConfirm();
    const after = await currentScope();
    assert.equal(after.Scopes[root].Kind, "tree");
    assert.equal(after.Scopes[root].Mode, "manual");
    assert.equal(after.Scopes[root].Epoch, before.Scopes[root].Epoch + 1);
    assert.equal(after.Pages.length, before.Pages.length);
    assert.equal(
      after.Pages.find((a) => a.Source === root).URL,
      before.Pages.find((a) => a.Source === root).URL,
    );
    const dismiss = mobile.locator('.flash button[aria-label="关闭消息"]');
    if (await dismiss.isVisible()) await dismiss.click();
    await area.getByLabel("更新方式").selectOption("all");
    await area
      .getByText("普通新增、移入和恢复仍须审阅", { exact: false })
      .waitFor();
    await overflow(mobile);
    await screenshot(
      mobile,
      target === followingCollection
        ? "review-expand-share"
        : "review-expand-wiki",
    );
    console.log(
      "PASS narrow WebKit",
      tab,
      "converted only the selected root; retained identity, manual until approval",
    );
    if (target === followingCollection) {
      await area.getByLabel("负责人").selectOption(pair.Device);
      await area.getByRole("button", { name: "更新同步设置" }).click();
      await mobileConfirm();
      const saved = await currentScope();
      assert.equal(saved.Scopes[root].Mode, "all");
      assert.equal(saved.Scopes[root].Owner, pair.Device);
      assert.equal(saved.Scopes[root].Epoch, after.Scopes[root].Epoch + 1);
      assert.deepEqual(Object.keys(saved.Scopes[root].Baseline), [root]);
      assert.deepEqual(saved.Scopes.separate, after.Scopes.separate);
      await inspectScope(target, tab);
      assert.equal(await area.getByLabel("更新方式").inputValue(), "all");
      assert.equal(await area.getByLabel("负责人").inputValue(), pair.Device);
      if (await dismiss.isVisible()) await dismiss.click();
      await screenshot(mobile, "selection-follow-saved");
      console.log(
        "PASS expanded following collection: saved all mode, reloaded owner and baseline for the new scope; original tree unchanged",
      );
    }
  }
  await inspectScope(followingSingle, "独立分享");
  assert.equal(
    await mobile.getByRole("button", { name: "扩展为同根子树" }).count(),
    0,
  );
  console.log(
    "PASS following collection starts as a real tree, adds one separate document scope and expands only it; fixed and Single links have no expansion control",
  );
  await click(mobile, "维护");
  await click(mobile, "立即备份");
  await mobileConfirm(true);
  await mobile.getByLabel("演练范围").selectOption(side.ID);
  await click(mobile, "只读演练");
  await mobileConfirm(true, false);
  await mobile.getByText("演练差异", { exact: false }).first().waitFor();
  await mobile.getByText("备份中为空站", { exact: false }).first().waitFor();
  await mobile
    .getByText("只读演练完成，在线内容与授权未改变。", { exact: true })
    .waitFor();
  assert(
    await mobile
      .locator("h3[tabindex='-1']")
      .evaluate((h) => document.activeElement === h),
  );
  await screenshot(mobile, "mobile-drill");
  await click(mobile, "概览");
  await click(mobile, "维护");
  await mobile.getByText("演练差异", { exact: false }).first().waitFor();
  assert.equal(await mobile.getByLabel("演练范围").inputValue(), side.ID);
  console.log(
    "PASS returning to maintenance rechecks the same completed drill and site scope",
  );
  await click(mobile, "复核并实际恢复");
  await mobileConfirm(true);
  await mobile.getByText("恢复前安全点", { exact: false }).first().waitFor();
  const afterRestore = await mobileSnapshot();
  assert(afterRestore.Maintenance.Points.length >= 2);
  assert.equal(
    afterRestore.Dest.find((d) => d.ID === side.ID).Status,
    "stopped",
  );
  assert.equal((await reader.request.get(pub.URL)).status(), 200);
  assert.equal((await reader.request.get(share.URL)).status(), 200);
  console.log(
    "PASS mobile full backup, drill, pre-restore point and single-site recovery; unrelated sessions retained",
  );
  const source = synthetic("ridge", "独立固定保留");
  const keep = await c.stage(
    { Target: "new", Root: "book", Kind: "book", Single: true },
    [source],
  );
  const active = await c.call({
    Action: "commit",
    ID: keep.ID,
    Confirm: keep.Confirm,
  });
  const wiki = (await api(p, { Action: "snapshot" })).Dest.find(
    (d) => d.Kind === "wiki" && d.Pages.length,
  );
  const oldArticle = wiki.Pages.find((a) => a.Source === "ridge").URL;
  await c.post("action", {
    Action: "reportCheck",
    Issues: [{ Target: wiki.ID, Source: "ridge", Reason: "missing" }],
  });
  await Promise.all([
    mobile.waitForResponse((r) => r.url().endsWith("/api/v1/admin/action")),
    click(mobile, "刷新状态"),
  ]);
  await click(mobile, "发布记录");
  await mobile.getByText("无法读取不代表删除", { exact: false }).waitFor();
  assert.equal((await reader.request.get(oldArticle)).status(), 200);
  await screenshot(mobile, "mobile-uncertain");
  const ridge = mobile
    .locator(".item")
    .filter({ has: mobile.getByText("ridge", { exact: true }) })
    .first();
  await ridge.getByRole("button", { name: "仅撤同步副本" }).click();
  await mobile.locator("dialog[open] input").fill(pass);
  await click(mobile, "确认执行");
  await mobile.getByText("固定快照仍按原保护开放", { exact: false }).waitFor();
  assert.equal((await reader.request.get(oldArticle)).status(), 404);
  assert.equal((await reader.request.get(active.URL)).status(), 200);
  assert.equal((await reader.request.get(recovered.URL)).status(), 200);
  await mobile.locator('.flash button[aria-label="关闭消息"]').click();
  console.log(
    "PASS unconfirmed absence stays readable, mobile sync-only removal leaves fixed article available",
  );
  await click(mobile, "发布记录");
  await mobile.getByRole("button", { name: "撤回全部去向" }).first().waitFor();
  const row = mobile
    .locator(".item")
    .filter({ has: mobile.getByText("guide", { exact: true }) })
    .first();
  await row.getByRole("button", { name: "撤回全部去向" }).click();
  await mobile.locator("dialog[open] input").fill(pass);
  await click(mobile, "确认执行");
  await mobile.getByText("仅移除该篇", { exact: false }).first().waitFor();
  assert.equal((await reader.request.get(url)).status(), 404);
  assert.equal((await reader.request.get(asset)).status(), 404);
  await reader.goto(share.URL);
  assert((await reader.locator("body").innerText()).includes("配置手册"));
  assert.equal((await reader.request.get(pub.URL)).status(), 404);
  // Keep one existing reader and one fresh browser context. The author
  // withdraws this synthetic source exactly once through the narrow Web UI.
  const opened = await reader.context().browser().newContext();
  const fresh = await reader.context().browser().newContext();
  const notices = mobile.locator('.flash button[aria-label="关闭消息"]');
  if (await notices.isVisible()) await notices.click();
  const sharedA = {
    ...synthetic("sixalpha", "仅此青莲章节 [[file:0]] [[file:1]]"),
    Title: "青莲旧标题",
    Summary: "青莲旧摘要",
    Cover: "0",
    Files: a.Files,
    Order: 0,
  };
  const sharedB = {
    ...synthetic("sixbeta", "独立苍松章节 [[file:0]]"),
    Title: "苍松保留标题",
    Summary: "苍松保留摘要",
    Files: [a.Files[1]],
    Order: 1,
  };
  const sharedC = {
    ...synthetic("sixgamma", "引文保留 [[ref:0]]"),
    Title: "引文",
    Refs: [{ Source: "sixalpha" }],
    Order: 2,
  };
  const authLink = async (context, item) => {
    const r = await context.request.post(item.url, {
      form: { password: item.pw },
      headers: { Origin: new URL(base).origin },
      maxRedirects: 0,
    });
    assert.equal(r.status(), 303);
  };
  const readAs = async (context, u, status, method = "GET", part = false) => {
    const response = await context.request.fetch(u, {
      method,
      headers: part ? { Range: "bytes=0-1", "If-None-Match": "*" } : {},
      maxRedirects: 0,
    });
    assert.equal(response.status(), status);
    assert.match(response.headers()["cache-control"] || "", /no-store/);
    if (part && status !== 206)
      assert(
        !response.headers()["content-range"] &&
          !response.headers()["content-disposition"],
      );
    return response.text();
  };
  const authorView = async (target, src, want, marker = "") => {
    const res = await mobile.request.post(base + "api/v1/admin/action", {
      data: { Action: "preview", Target: target, Source: src },
      headers: { Origin: new URL(base).origin, "X-Lantern": "1" },
    });
    assert.equal(res.status(), want);
    const text = await res.text();
    assert(text.includes(marker));
    if (want === 404) assert(!text.includes("青莲"));
  };
  const links = [];
  for (const follow of [false, true])
    for (const shape of ["single", "one", "many"]) {
      const pw = uid(),
        docs = shape === "many" ? [sharedA, sharedB, sharedC] : [sharedA];
      const staged = await c.stage(
        {
          Target: "new",
          Kind: "book",
          Root: "book",
          Follow: follow,
          Single: shape === "single",
          Password: pw,
          Duration: 7200000,
        },
        docs,
      );
      const out = await c.call({
        Action: "commit",
        ID: staged.ID,
        Confirm: staged.Confirm,
      });
      const dest = (await mobileSnapshot()).Dest.find(
        (d) => d.ID === out.Target,
      );
      const path = (src) => dest.Pages.find((a) => a.Source === src)?.URL;
      const item = {
        target: out.Target,
        url: out.URL,
        pw,
        shape,
        follow,
        deadline: dest.Deadline,
        A: path("sixalpha"),
        B: path("sixbeta"),
        C: path("sixgamma"),
      };
      await authLink(opened, item);
      const article = await readAs(opened, item.A, 200);
      assert(article.includes("仅此青莲章节"));
      await authorView(item.target, "sixalpha", 200, "仅此青莲章节");
      const search = item.url + "search?q=" + encodeURIComponent("青莲");
      item.search = search;
      const text =
        shape === "single"
          ? article
          : article + (await readAs(opened, search, 200));
      item.files = [
        ...new Set(
          [
            ...text.matchAll(
              /(?:href|src)="([^"]+\/file\/(?:view|thumb|download)\/[^"]+)"/g,
            ),
          ].map((m) => m[1]),
        ),
      ];
      assert(
        item.files.some((s) => s.includes("/view/")) &&
          item.files.some((s) => s.includes("/download/")),
      );
      if (shape !== "single")
        assert(item.files.some((s) => s.includes("/thumb/")));
      for (const file of item.files)
        await readAs(opened, file, 206, "HEAD", true);
      links.push(item);
    }
  await Promise.all([
    mobile.waitForResponse(
      (r) =>
        r.url().endsWith("/api/v1/admin/action") &&
        r.request().postDataJSON().Action === "snapshot",
    ),
    click(mobile, "刷新状态"),
  ]);
  await click(mobile, "发布记录");
  const sixRow = mobile
    .locator(".item")
    .filter({ has: mobile.getByText("sixalpha", { exact: true }) })
    .first();
  await sixRow.getByRole("button", { name: "撤回全部去向" }).click();
  await mobile
    .locator("dialog[open]")
    .getByText("撤回来源 sixalpha", { exact: false })
    .waitFor();
  await overflow(mobile);
  await mobileConfirm(true);
  const afterSix = (await mobileSnapshot()).Dest;
  for (const item of links) {
    const many = item.shape === "many",
      dest = afterSix.find((d) => d.ID === item.target);
    await authorView(item.target, "sixalpha", 404);
    if (many) {
      assert(
        dest.URL === item.url &&
          dest.Deadline === item.deadline &&
          dest.Follow === item.follow &&
          dest.Protected &&
          dest.Pages.length === 2,
      );
      await authorView(item.target, "sixbeta", 200, "独立苍松章节");
      await authorView(item.target, "sixgamma", 200, "未公开引用");
      assert(!(await readAs(fresh, item.url, 401)).includes("苍松"));
      await authLink(fresh, item);
    }
    for (const visitor of [opened, fresh]) {
      const home = await readAs(visitor, item.url, many ? 200 : 404);
      assert(!home.includes("青莲"));
      const result = await readAs(visitor, item.search, many ? 200 : 404);
      if (many)
        assert(
          result.includes("0 篇结果") &&
            !result.includes("青莲旧标题") &&
            !result.includes("青莲旧摘要"),
        );
      else assert(!result.includes("青莲旧标题"));
      await readAs(visitor, item.A, 404);
      for (const file of item.files) {
        await readAs(visitor, file, 404, "HEAD", true);
        await readAs(visitor, file, 404, "GET", true);
      }
      if (many) {
        assert((await readAs(visitor, item.B, 200)).includes("独立苍松章节"));
        const reference = await readAs(visitor, item.C, 200);
        assert(reference.includes("未公开引用") && !reference.includes("青莲"));
      }
    }
  }
  await opened.close();
  await fresh.close();
  console.log(
    "PASS one narrow WebKit withdrawal across six protected links, old and new browser sessions, real author preview, deep links, search, image files, HEAD and Range",
  );
  await click(p, "刷新状态");
  await click(p, "发布记录");
  const diagnostic = p
    .locator("details")
    .filter({ hasText: "预览脱敏诊断" })
    .last();
  await diagnostic.locator("summary").click();
  const report = JSON.parse(await diagnostic.locator("pre").innerText());
  assert(report.length > 0);
  const checked = JSON.stringify(report);
  for (const marker of [
    pass,
    password,
    pair.Device,
    share.URL,
    base,
    "公开摘要",
    "说明.txt",
    "青禾",
    "暮雪",
    "guide",
    "ridge",
    "示意.png",
  ])
    assert(!checked.includes(marker));
  await p.bringToFront();
  await diagnostic.getByText("复制诊断", { exact: true }).click();
  await p.getByText("已复制，不含访问密码", { exact: true }).first().waitFor();
  assert.equal(await p.evaluate(() => navigator.clipboard.readText()), checked);
  const reportDownload = p.waitForEvent("download");
  await diagnostic.getByText("下载诊断", { exact: true }).click();
  const savedReport = await reportDownload;
  assert.equal(savedReport.suggestedFilename(), "lantern-diagnostic.json");
  const chunks = [];
  for await (const chunk of await savedReport.createReadStream())
    chunks.push(chunk);
  assert.deepEqual(JSON.parse(Buffer.concat(chunks).toString("utf8")), report);
  console.log(
    "PASS diagnostic preview, clipboard and downloaded JSON agree and exclude original identities and synthetic content",
  );
  await mobile.context().setOffline(true);
  await click(mobile, "刷新状态");
  await mobile.getByText("无法刷新状态", { exact: false }).waitFor();
  assert.equal(await mobile.locator(".app").count(), 1);
  assert.equal(await mobile.getByLabel("登录口令", { exact: true }).count(), 0);
  await mobile.context().setOffline(false);
  await mobile.reload();
  await mobile.getByLabel("刷新状态").waitFor();
  await openNav(mobile);
  await mobile.getByRole("button", { name: "退出登录" }).waitFor();
  console.log(
    "PASS offline refresh retains the session, shows error and recovers without prompting for credentials",
  );
  await click(mobile, "退出登录");
  await click(mobile, "找回管理权");
  await mobile.getByLabel("一次性恢复证明").fill(recovery);
  await mobile.getByLabel("新登录口令", { exact: false }).fill(uid());
  await click(mobile, "确认找回并暂停设备");
  await mobile.getByText("单独保存恢复证明").waitFor();
  await assert.rejects(api(p, { Action: "snapshot" }));
  await assert.rejects(c.snapshot());
  assert.deepEqual(errors, []);
  console.log(
    "PASS claim/resume, grant, independent shares, visitor keyboard, mobile stop-loss, recovery",
    browsers.map((b) => b.version()),
  );
} finally {
  stop.abort();
  for (const b of browsers) await b.close();
  await close();
}
