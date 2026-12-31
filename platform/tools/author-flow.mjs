// Disposable loopback server and browser profile; no credentials are read from the host.
import assert from "node:assert/strict";
import { chromium } from "playwright";
import { Client, uid } from "../plugin/src/client.ts";
import { server, screenshot } from "./runtime.mjs";
const { base, proof, close } = await server();
const browser = await chromium.launch(),
  context = await browser.newContext({
    viewport: { width: 1152, height: 840 },
  });
const page = await context.newPage();
page.setDefaultTimeout(5500);
const click = (p, name) =>
  p.getByRole("button", { name, exact: true }).first().click();
const pass = uid(),
  c = new Client(base, new AbortController().signal);
const post = async (r, identity = false) => {
  const response = await context.request.post(
    base + "api/v1/" + (identity ? "identity" : "admin/action"),
    {
      data: { ...(!identity ? { ID: uid() } : {}), ...r },
      headers: { "X-Lantern": "1", Origin: new URL(base).origin },
    },
  );
  assert.equal(response.status(), 200);
  return response.json();
};
const snap = () => post({ Action: "snapshot" });
try {
  await post(
    {
      Action: "claim",
      Proof: proof,
      Name: "本机验证",
      Zone: "Asia/Shanghai",
      Password: pass,
    },
    true,
  );
  const initial = "20261231000000-aaaaaaa",
    changed = "20261231000001-bbbbbbb";
  const pair = await c.pair("试用桌面", initial);
  const Actor = c.device;
  await post({
    Action: "device",
    Actor,
    Mode: "active",
    Code: pair.Code,
    Reauth: pass,
  });
  await page.goto(base + "admin/#devices");
  await click(page, "仅授权配对时的文档");
  assert((await page.locator("dialog[open]").innerText()).includes(initial));
  await c.call({ Action: "requestShare", Root: initial, Source: changed });
  await page.locator("dialog[open] input").fill(pass);
  await click(page, "确认执行");
  await page.getByText("基准或影响已变化", { exact: false }).waitFor();
  assert.equal((await snap()).Devices[0].Grants.new, undefined);
  await click(page, "刷新状态");
  await click(page, "仅授权本次申请的文档");
  const question = await page.locator("dialog[open]").innerText();
  assert(question.includes(changed) && !question.includes(initial));
  await page.locator("dialog[open] input").fill(pass);
  await click(page, "确认执行");
  await page.getByText("已授权单篇分享", { exact: false }).waitFor();
  assert.deepEqual((await snap()).Devices[0].Grants.new.Members, [changed]);
  console.log(
    "PASS paired without grants on A, requested B from the same device, stale approval of A refused, only B authorized",
  );
  await post({
    Action: "grant",
    Actor,
    Target: "new",
    Epoch: 1,
    Grant: { Rights: ["view", "preview", "create"] },
    Reauth: pass,
  });
  const create = async (Password) => {
    const o = await c.stage(
      {
        Target: "new",
        Root: "guide",
        Kind: "doc",
        Single: true,
        Password,
        Duration: 604800000,
      },
      [
        {
          Source: "guide",
          Title: "同名项目手册",
          Order: 0,
          Alias: "guide",
          Markdown: "测试正文",
          Ancestors: ["book"],
          Files: [],
          Refs: [],
          Blocks: [],
          Tags: [],
          Cover: "",
          Parent: "",
          Stamp: uid(),
        },
      ],
    );
    return c.call({ Action: "commit", ID: o.ID, Confirm: o.Confirm });
  };
  const pub = await create(""),
    protectedLink = await create(uid());
  await page.reload();
  await click(page, "配置授权");
  const options = page.locator("form.nested select").first();
  const suffix = (x) => x.URL.replace(/\/+$/, "").slice(-6);
  for (const [item, access] of [
    [pub, "知道链接的人可读"],
    [protectedLink, "需要密码"],
  ]) {
    const text = await options
      .locator('option[value="' + item.Target + '"]')
      .innerText();
    assert(
      text.includes("同名项目手册") &&
        text.includes(access) &&
        text.includes(suffix(item)),
    );
  }
  await options.selectOption(protectedLink.Target);
  for (const name of ["查看", "审阅预览", "更新已有副本"])
    await page.getByLabel(name, { exact: true }).check();
  await click(page, "保存授权");
  const prompt = page.locator("dialog[open]");
  const body = await prompt.innerText();
  assert(
    body.includes(suffix(protectedLink)) &&
      body.includes("同名项目手册") &&
      body.includes("需要密码") &&
      !body.includes(suffix(pub)),
  );
  await screenshot(page, "web-grant-distinction");
  const confirm = async (pw) => {
    await prompt.locator("input").fill(pw);
    await click(prompt, "确认执行");
    await prompt.waitFor({ state: "hidden" });
  };
  await confirm(pass);
  await page.locator("main[inert]").waitFor({ state: "detached" });
  const grant = (await snap()).Devices[0].Grants;
  assert(!grant[pub.Target]);
  assert.deepEqual(grant[protectedLink.Target].Rights.sort(), [
    "preview",
    "update",
    "view",
  ]);
  console.log(
    "PASS two identically titled shares with no notes: access condition and URL suffix distinguish selection and confirmation; only intended grant changed",
  );
  await click(page, "独立分享");
  const target = page.locator("#entry-" + protectedLink.Target);
  await target.waitFor();
  assert((await target.innerText()).includes(suffix(protectedLink)));
  await target.click();
  await page
    .getByText("链接尾码 " + suffix(protectedLink), { exact: true })
    .waitFor();
  await page.evaluate(() => {
    let i = 0;
    Object.defineProperty(navigator.clipboard, "writeText", {
      configurable: true,
      value: async () => {
        if (++i === 2) throw Error();
      },
    });
  });
  await click(page, "复制入口");
  await page.getByText("已复制，不含访问密码").waitFor();
  await click(page, "复制入口");
  await page.getByText("复制失败", { exact: false }).waitFor();
  assert.equal(await page.getByText("已复制，不含访问密码").count(), 0);
  console.log(
    "PASS clipboard success is replaced by failure, isolated clipboard stub",
  );
  await click(page, "同步与设备");
  await click(page, "配置授权");
  const tab = await context.newPage();
  await tab.goto(base + "admin/");
  await tab.locator(".app").waitFor();
  let writes = 0,
    probes = 0,
    drop = false;
  await page.route("**/api/v1/admin/action", async (route) => {
    const r = route.request().postDataJSON();
    if (r.Action === "grant") writes++;
    if (r.Action === "snapshot") {
      probes++;
      if (drop) return route.abort();
    }
    return route.continue();
  });
  const attempt = async (secret) => {
    await click(page, "保存授权");
    await confirm(secret);
  };
  await attempt(uid());
  await page.getByText("本次登录口令不正确", { exact: false }).waitFor();
  assert.equal(writes, 1);
  assert.equal(probes, 1);
  assert(await page.locator(".app").isVisible());
  drop = true;
  await attempt(uid());
  await page.getByText("无法确认登录状态", { exact: false }).waitFor();
  assert.equal(writes, 2);
  assert.equal(probes, 2);
  assert(await page.locator(".app").isVisible());
  drop = false;
  await click(tab, "退出登录");
  await tab.locator(".login-form").waitFor();
  await attempt(pass);
  await page.getByText("登录已失效", { exact: false }).waitFor();
  assert.equal(writes, 3);
  assert.equal(probes, 3);
  assert.equal(await page.locator(".app").count(), 0);
  assert.equal(
    await page.getByLabel("登录口令", { exact: true }).inputValue(),
    "",
  );
  assert(!(await page.locator("body").innerText()).includes("同名项目手册"));
  await screenshot(page, "web-session-expired");
  console.log(
    "PASS stale tab after logout, wrong password, dropped check; each 401 had one read-only probe, no replay or stale private title",
  );
  await page.unrouteAll();
  await page.route("**/api/v1/admin/action", (route) => route.abort(), {
    times: 1,
  });
  await page.reload();
  await page.getByText("重试连接", { exact: true }).waitFor();
  assert.equal(await page.locator(".login-form").count(), 0);
  await click(page, "重试连接");
  await page.locator(".login-form").waitFor();
  console.log(
    "PASS initial snapshot network error offers retry and does not imply logout",
  );
} finally {
  await browser.close();
  await close();
}
