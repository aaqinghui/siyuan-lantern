// Use ONLY in an explicitly disposable host. Require its exact local front end and synthetic fixture.
import assert from "node:assert/strict";
import { chromium } from "playwright";
import { server, screenshot } from "./runtime.mjs";
import { execFileSync } from "node:child_process";
import { realpath, readFile } from "node:fs/promises";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
const [workspace, port, debug, book, doc] = process.argv.slice(2);
const legacy = process.env.LANTERN_TEST_LEGACY === "0.5.3";
if (legacy) assert(process.env.LANTERN_TEST_PREBUILT_SHA256);
assert(workspace && port && debug && book && doc);
assert(
  (await realpath(workspace)).startsWith((await realpath(tmpdir())) + "/"),
);
for (const address of [port, debug]) {
  assert(/^\d{4,5}$/.test(address) && address !== "6806");
  const pids = execFileSync(
    "lsof",
    ["-n", "-t", "-iTCP:" + address, "-sTCP:LISTEN"],
    { encoding: "utf8" },
  ).trim();
  for (const pid of pids.split(/\s+/)) {
    assert(/^\d+$/.test(pid));
    const args = execFileSync("ps", ["-p", pid, "-o", "command="], {
      encoding: "utf8",
    });
    assert(
      args.includes("--workspace " + workspace) ||
        args.includes("--workspace=" + workspace),
    );
  }
}
const host = await chromium.connectOverCDP("http://127.0.0.1:" + debug);
const p = host
  .contexts()[0]
  .pages()
  .find(
    (x) =>
      x.url().split("?")[0] ===
      "https://127.0.0.1:" + port + "/stage/build/app/",
  );
assert(p);
assert(
  await p.evaluate(
    async ({ book, doc }) => {
      const post = async (route, body) => {
        const r = await fetch("/api/" + route, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
          redirect: "error",
        });
        const v = await r.json();
        return v.code === 0 ? v.data : null;
      };
      const books = await post("notebook/lsNotebooks", {});
      if (
        !books?.notebooks?.some(
          (b) => b.id === book && b.name === "灯台合成测试" && !b.closed,
        )
      )
        return false;
      const d = await post("filetree/getDocPaths", {
        notebook: book,
        ids: [doc],
      });
      return d?.documents?.some(
        (row) =>
          row.id === doc &&
          row.notebook === book &&
          row.title?.text === "灯台指南",
      );
    },
    { book, doc },
  ),
  "the exact isolated synthetic book and document are required",
);
if (process.env.LANTERN_FINAL_ZIP_SHA256) {
  const digest = createHash("sha256")
    .update(await readFile("package.zip"))
    .digest("hex");
  assert.equal(digest, process.env.LANTERN_FINAL_ZIP_SHA256);
  console.log(
    "ZIP SHA-256",
    digest,
    "verified before desktop flow",
    new Date().toISOString(),
  );
}
const running = await server(),
  admin = await chromium.launch(
    process.env.LANTERN_CHROMIUM
      ? { executablePath: process.env.LANTERN_CHROMIUM }
      : {},
  );
const { base, proof } = running;
const pass = crypto.randomUUID();
const messages = [];
p.on("response", (r) => {
  if (r.url().startsWith(base) && r.status() >= 400)
    messages.push("HTTP " + r.status());
});
p.on("requestfailed", (r) => {
  if (r.url().startsWith(base)) messages.push(r.failure().errorText);
});
p.on("console", (m) => {
  if (m.text().includes("CORS")) messages.push("CORS");
});
p.setDefaultTimeout(6000);
try {
  const t = await admin.newPage();
  await t.goto(base + "admin/");
  const api = async (body, identity = false) => {
    const out = await t.evaluate(
      async ({ body, identity }) => {
        const r = await fetch(
          "/api/v1/" + (identity ? "identity" : "admin/action"),
          {
            method: "POST",
            headers: { "X-Lantern": "1", "Content-Type": "application/json" },
            body: JSON.stringify(body),
          },
        );
        return r.json();
      },
      {
        body: identity ? body : { ID: crypto.randomUUID(), ...body },
        identity,
      },
    );
    if (out.Error) throw Error(out.Error);
    return out;
  };
  await api(
    {
      Action: "claim",
      Proof: proof,
      Name: "隔离平台",
      Password: pass,
      Zone: "Asia/Shanghai",
    },
    true,
  );
  const tapButton = (obj, name) =>
    obj.getByRole("button", { name, exact: true }).first().click();
  const shot = async (name) => {
    await p.waitForTimeout(180);
    await p.locator(".b3-dialog__container:has(.lantern-panel)").screenshot({
      path: "test-results/" + name + ".png",
      scale: "css",
      animations: "disabled",
    });
  };
  const box = p.locator(".lantern-panel"),
    tap = (name) => tapButton(box, name);
  if (!(await box.count())) {
    if (
      !(await p.locator('.file-tree__row[data-node-id="' + doc + '"]').count())
    )
      await p.getByText("灯台合成测试", { exact: true }).first().click();
    await p
      .locator('.file-tree__row[data-node-id="' + doc + '"]')
      .first()
      .click();
    await p.waitForTimeout(480);
    await p
      .locator("[data-topbar-entry='plugin:siyuan-lantern:lantern']")
      .first()
      .click();
  }
  const context = await admin.newContext({
    viewport: { width: 1200, height: 820 },
    locale: "zh-CN",
  });
  const t2 = await context.newPage();
  t2.setDefaultTimeout(6500);
  await t2.goto(base + "admin/#devices");
  await t2.getByLabel("登录口令", { exact: true }).waitFor();
  await screenshot(t2, "web-login");
  await t2.getByLabel("登录口令", { exact: true }).fill(pass);
  if (!legacy) await t2.getByLabel("信任此浏览器 30 天").check();
  await tapButton(t2, "登录");
  if (legacy) {
    await t2
      .getByRole("button", { name: "同步与设备", exact: true })
      .first()
      .click();
  }
  await t2.getByText("连接思源", { exact: true }).first().waitFor();
  await tap("连接平台");
  if (await box.getByText("更换平台或重新配对", { exact: true }).isVisible())
    await box.getByText("更换平台或重新配对", { exact: true }).click();

  await box.locator("input[type=url]").fill(base);
  await box
    .getByRole("button", { name: /申请配对/ })
    .first()
    .click();
  await box.getByText("检查授权", { exact: true }).waitFor();
  const code = (await box.locator("strong").first().innerText())
    .split(" ")
    .at(-1);
  const Actor = (await api({ Action: "snapshot" })).Devices[0].ID;
  await tapButton(t2, "刷新状态");
  await t2.getByLabel("配对码").first().waitFor();
  await screenshot(t2, "web-authorize");
  const confirm = async () => {
    const dialog = t2.locator("dialog[open]");
    await dialog.locator("input").fill(pass);
    await tapButton(dialog, "确认执行");
    await dialog.waitFor({ state: "hidden" });
    await t2
      .locator(".workspace[inert],main[inert]")
      .waitFor({ state: "detached" });
  };
  await t2.setViewportSize({ width: 375, height: 820 });
  await t2.emulateMedia({ colorScheme: "dark" });
  assert(
    await t2.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth + 1,
    ),
  );
  await screenshot(t2, "web-authorize-narrow-dark");
  await t2.setViewportSize({ width: 1200, height: 820 });
  await t2.emulateMedia({ colorScheme: "light" });
  await t2.getByLabel("配对码").first().fill(code);
  await tapButton(t2, legacy ? "批准配对" : "仅配对，暂不授权");
  await confirm();
  await tap("检查授权");
  await box.getByText("还没有可用的发布去向", { exact: true }).waitFor();
  await shot("plugin-empty");
  if (legacy) {
    await tapButton(t2, "配置授权");
    for (const name of ["查看", "审阅预览", "新建分享"])
      await t2.getByLabel(name, { exact: true }).check();
    await t2.getByLabel("限制可选来源根 ID", { exact: false }).fill(doc);
    await tapButton(t2, "保存授权");
  } else await tapButton(t2, "仅授权配对时的文档");
  await confirm();
  await tap("刷新授权");
  await box.getByText("预览分享", { exact: true }).waitFor();
  assert.equal(
    await box.getByLabel("有效期", { exact: false }).first().inputValue(),
    "168",
  );
  await shot("plugin-first");
  const session = await p.context().newCDPSession(p);
  await session.send("Emulation.setDeviceMetricsOverride", {
    width: 385,
    height: 760,
    deviceScaleFactor: 1,
    mobile: false,
  });
  const tint = await p.addStyleTag({
    content:
      ".b3-dialog__container:has(.lantern-panel){--b3-theme-background:#22272a;--b3-theme-on-background:#e9ebec;--b3-theme-on-surface:#c4cacc;--b3-border-color:#50585d;--b3-theme-primary:#83c5b5;--b3-theme-on-primary:#102f28;--b3-theme-surface:#292f32;color-scheme:dark}",
  });
  try {
    await shot("plugin-narrow-dark");
    assert(
      await box.evaluate(
        (b) =>
          b.scrollWidth <= b.clientWidth + 1 &&
          b.getBoundingClientRect().width <= innerWidth,
      ),
    );
  } finally {
    await tint.evaluate((e) => e.remove());
    await session.send("Emulation.clearDeviceMetricsOverride");
    await session.detach();
  }

  assert.equal((await api({ Action: "snapshot" })).Dest.length, 0);
  await tap("预览分享");
  await box.getByText("创建分享链接", { exact: true }).waitFor();
  assert.equal(await box.locator(".lamp-heading h2").innerText(), "灯台指南");
  await shot("plugin-review");
  const before = await api({ Action: "snapshot" });
  assert.equal(before.Dest.length, 0);
  let commits = 0;
  await p.route(base + "api/v1/device/action", async (route) => {
    const req = route.request();
    if (
      req.method() === "POST" &&
      req.postDataJSON().Action === "commit" &&
      ++commits === 1
    ) {
      const r = await route.fetch();
      assert.equal(r.status(), 200);
      await route.abort("failed");
      return;
    }
    return route.continue();
  });
  await box.getByRole("button", { name: "创建分享链接" }).evaluate((b) => {
    b.click();
    b.click();
  });
  await box.getByText("核实发布结果", { exact: true }).waitFor();
  await tap("核实发布结果");
  await box.getByText("复制链接", { exact: true }).waitFor();
  assert.equal(commits, 1);
  await shot("plugin-success");
  const s = await api({ Action: "snapshot" });
  assert.equal(s.Dest.length, 1);
  assert(s.Dest[0].Single && !s.Dest[0].Follow);
  assert.deepEqual(
    s.Dest[0].Pages.map((x) => x.Source),
    [doc],
  );
  const r = await fetch(s.Dest[0].URL);
  const html = await r.text();
  assert.equal(r.status, 200);
  assert(
    html.includes("合成正文青禾") &&
      !html.includes("合成子页") &&
      !html.includes(doc) &&
      !html.includes(book),
  );
  // Capture only the write on this disposable page. Never read or change the system clipboard.
  await p.evaluate(() => {
    Object.defineProperty(navigator.clipboard, "writeText", {
      configurable: true,
      value: async (text) => {
        window.__fixtureURL = text;
      },
    });
  });
  let copied;
  try {
    await tap("复制链接");
    await box.getByText("已复制链接，不含密码。", { exact: true }).waitFor();
    copied = await p.evaluate(() => window.__fixtureURL);
  } finally {
    await p.evaluate(() => {
      delete navigator.clipboard.writeText;
      delete window.__fixtureURL;
    });
  }
  assert.equal(copied, s.Dest[0].URL);
  const visitor = await admin.newPage();
  await visitor.goto(copied);
  assert.equal(await visitor.locator("h1").first().innerText(), "灯台指南");
  await visitor.getByText("合成正文青禾", { exact: false }).first().waitFor();
  await screenshot(visitor, "reader-open");
  await tap("返回原稿");
  await box.getByText("已有分享 · 更新需原链接授权").waitFor();
  assert.equal(
    await box.locator(".lamp-compose select").first().inputValue(),
    "",
  );
  console.log(
    "PASS empty → precise authorization → single public preview → lost commit reply → original result, one link, synthetic child absent",
  );
  const share = s.Dest[0];
  await api({
    Action: "grant",
    Actor,
    Target: share.ID,
    Grant: { Rights: ["view", "preview", "update"] },
    Reauth: pass,
  });
  const change = "更新后的合成正文 " + crypto.randomUUID().slice(0, 5);
  await p.evaluate(
    async ({ doc, change }) => {
      for (const [path, body] of [
        [
          "block/appendBlock",
          { parentID: doc, dataType: "markdown", data: change },
        ],
        ["sqlite/flushTransaction", {}],
      ]) {
        const reply = await fetch("/api/" + path, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if ((await reply.json()).code !== 0)
          throw Error("fixture change failed");
      }
    },
    { doc, change },
  );
  await p.waitForTimeout(700);
  await tap("刷新授权");
  await box.getByText("更新原链接", { exact: true }).waitFor();
  await shot("plugin-update");
  await tap("更新原链接");
  await box.getByText("复制链接", { exact: true }).waitFor();
  const latest = await api({ Action: "snapshot" });
  assert.equal(latest.Dest.length, 1);
  assert.equal(latest.Dest[0].URL, share.URL);
  assert.equal(latest.Dest[0].Pages[0].Version, 2);
  assert((await (await fetch(share.URL)).text()).includes(change));
  console.log(
    "PASS one-step update reused original link and increased existing version",
  );
  await tap("任务与同步");
  await box.getByText("待处理与发布记录", { exact: true }).waitFor();
  await p.waitForTimeout(450);
  await shot("plugin-tasks");
  await tap("批量发布");
  await box.getByText("批量与多处发布", { exact: true }).waitFor();
  await shot("plugin-batch");
  if (!legacy) {
    await tap("连接平台");
    await shot("plugin-connected");
    if (await box.getByText("更换平台或重新配对", { exact: true }).isVisible())
      await box.getByText("更换平台或重新配对", { exact: true }).click();
    await box
      .getByRole("button", { name: "重新申请配对", exact: true })
      .click();
    await box.getByText("检查授权", { exact: true }).waitFor();
    const code2 = (await box.locator("strong").first().innerText())
      .split(" ")
      .at(-1);
    await tapButton(t2, "刷新状态");
    await t2.getByLabel("配对码").first().fill(code2);
    await tapButton(t2, "批准配对并仅授权本文");
    await confirm();
    await tap("检查授权");
    await box.getByText("预览分享", { exact: true }).waitFor();
    const snapshot = await api({ Action: "snapshot" });
    assert.deepEqual(snapshot.Devices[0].Grants.new.Members, [doc]);
    assert.equal(snapshot.Dest.length, 1);
    console.log(
      "PASS single reauthentication paired and granted only the requested document without publishing",
    );
    const authorCommit = async () => {
      const pending = (await api({ Action: "snapshot" })).Operations.find(
        (o) => o.State === "review" && o.Actor === snapshot.Devices[0].ID,
      );
      assert(pending, "candidate must remain available to reviewer");
      const staged = await api({
        Action: "query",
        ID: pending.ID,
        Actor: pending.Actor,
      });
      assert.equal(staged.Pages.length, 1);
      assert.equal(staged.Pages[0].Source, doc);
      return api({
        Action: "commit",
        ID: pending.ID,
        Actor: pending.Actor,
        Confirm: staged.Confirm,
      });
    };
    await tap("预览分享");
    await box.getByText("创建分享链接", { exact: true }).waitFor();
    const approved = await authorCommit();
    assert(approved.Available);
    await tap("返回修改");
    await box.getByText("复制链接", { exact: true }).waitFor();
    assert.equal(
      await box.getByLabel("分享链接", { exact: true }).inputValue(),
      approved.URL,
    );
    assert.equal(await box.getByText("已取消，本次未发布。").count(), 0);
    await shot("plugin-already-approved");
    console.log(
      "PASS remote approval before local back shows real result and original address",
    );
    await api({
      Action: "withdraw",
      Source: doc,
      Terminate: true,
      Reauth: pass,
    });
    await tap("返回原稿");
    await box.getByText("预览分享", { exact: true }).waitFor();
    await tap("预览分享");
    await box.getByText("需要作者复核", { exact: true }).waitFor();
    assert(
      (
        await box
          .getByText("打开发布记录", { exact: true })
          .getAttribute("href")
      ).endsWith("admin/#review"),
    );
    await shot("plugin-author-review");
    const rereviewed = await authorCommit();
    assert(rereviewed.Available);
    await tap("核实复核结果");
    await box.getByText("复制链接", { exact: true }).waitFor();
    assert.equal(
      await box.getByLabel("分享链接", { exact: true }).inputValue(),
      rereviewed.URL,
    );
    console.log(
      "PASS full withdrawal leaves a new reviewable candidate, author approval and device lookup agree",
    );
    await p.keyboard.press("Escape");
    await box.waitFor({ state: "detached" });
    await p.getByText("合成表格", { exact: true }).first().click();
    await p.waitForTimeout(450);
    await p
      .locator("[data-topbar-entry='plugin:siyuan-lantern:lantern']")
      .first()
      .click();
    await box.getByText("申请授权这篇文档", { exact: true }).waitFor();
    await tap("申请授权这篇文档");
    await box.getByText("去后台授权", { exact: true }).waitFor();
    const deviceAfter = (await api({ Action: "snapshot" })).Devices[0];
    assert.equal(deviceAfter.Requested, process.argv[7]);
    assert.deepEqual(deviceAfter.Grants.new.Members, [doc]);
    await tapButton(t2, "刷新状态");
    await tapButton(t2, "仅授权本次申请的文档");
    const prompt = await t2.locator("dialog[open]").innerText();
    assert(prompt.includes(deviceAfter.Requested) && !prompt.includes(doc));
    await confirm();
    const switched = (await api({ Action: "snapshot" })).Devices[0];
    assert.deepEqual(switched.Grants.new.Members, [deviceAfter.Requested]);
    assert.deepEqual(switched.Grants.new.Roots || [], []);
    await tap("刷新授权");
    await box.getByText("预览分享", { exact: true }).waitFor();
    assert.equal((await api({ Action: "snapshot" })).Dest.length, 3);
    console.log(
      "PASS A → B explicit request changed no grant until authorized; only B, never A, descendants or an automatic send",
    );
    await p.keyboard.press("Escape");
    await box.waitFor({ state: "detached" });
  }
  if (!legacy) {
    await t2.context().setOffline(true);
    await tapButton(t2, "刷新状态");
    await t2.getByText("无法刷新状态", { exact: false }).first().waitFor();
    assert.equal(await t2.locator(".app").count(), 1);
    await t2.reload().catch(() => {});
    await t2.context().setOffline(false);
    await t2.goto(base + "admin/");
    await t2.getByRole("button", { name: "刷新状态", exact: true }).waitFor();
  }
  await t2.reload();
  await t2.getByRole("button", { name: "刷新状态", exact: true }).waitFor();
  const reopened = await t2.context().newPage();
  await reopened.goto(base + "admin/");
  await reopened
    .getByRole("button", { name: "刷新状态", exact: true })
    .waitFor();
  await tapButton(reopened, "退出登录");
  await reopened.getByLabel("登录口令", { exact: true }).waitFor();
  await t2.reload();
  await t2.getByLabel("登录口令", { exact: true }).waitFor();
  console.log(
    legacy
      ? "PASS 0.5.3 login, reload and logout"
      : "PASS trusted login, refresh, same context new tab, logout revocation",
  );
} catch (err) {
  console.log(
    "Host status:",
    (
      await p
        .locator(".lantern-panel [role=status]")
        .textContent()
        .catch(() => "")
    )?.slice(0, 120),
    messages,
  );
  console.log(
    "Stage:",
    String(err.message).split("\n").slice(0, 2).join(" "),
    err.stack
      ?.split("\n")
      .filter(
        (x) =>
          x.includes("share-current") ||
          x.includes("journey") ||
          x.includes("selection-flow"),
      )
      .map((x) => x.split("/").at(-1)),
  );
  process.exitCode = 1;
} finally {
  await admin.close();
  await running.close();
  await host.close();
}
