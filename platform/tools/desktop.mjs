// Use ONLY in an explicitly disposable host. Require its exact local front end and synthetic fixture.
import assert from "node:assert/strict";
import { chromium } from "playwright";
import { server, screenshot } from "./runtime.mjs";
import { execFileSync } from "node:child_process";
import { realpath, readFile } from "node:fs/promises";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
const [workspace, port, debug, book, doc, table] = process.argv.slice(2);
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
  const box = p.locator(".lantern-panel"),
    tap = async (text) => {
      await box.getByRole("button", { name: text, exact: true }).click();
      if (text === "完整核对已发布来源")
        await box
          .getByRole("dialog")
          .getByRole("button", { name: "确认执行" })
          .click();
    };
  if (!(await box.count()))
    await p
      .locator("[data-topbar-entry='plugin:siyuan-lantern:lantern']")
      .first()
      .click();
  await tap("连接平台");
  if (await box.getByText("更换平台或重新配对").isVisible())
    await box.getByText("更换平台或重新配对").click();
  await box.locator("input[type=url]").fill(base);
  await box.getByRole("button", { name: /申请配对/ }).click();
  await box.getByText("检查授权", { exact: true }).waitFor();
  const code = (await box.locator("strong").first().innerText())
    .split(" ")
    .at(-1);
  const Actor = (await api({ Action: "snapshot" })).Devices[0].ID;
  await api({
    Action: "device",
    Actor,
    Mode: "active",
    Code: code,
    Reauth: pass,
  });
  await api({
    Action: "grant",
    Actor,
    Target: "new",
    Grant: { Rights: ["view", "preview", "create"], Roots: [book] },
    Reauth: pass,
  });
  await tap("检查授权");
  await p
    .locator(".lantern-panel[aria-busy=true]")
    .waitFor({ state: "detached" });
  await box.getByRole("button", { name: "批量发布" }).click();
  if (!(await box.locator(".lamp-change-source").evaluate((el) => el.open)))
    await box.getByText("切换来源", { exact: true }).click();
  await box.locator("select").first().selectOption(book);
  await box.getByLabel("当前文档 ID").fill(doc);
  await box.locator("select").nth(1).selectOption("doc");
  await box.locator(".lamp-check").first().click();
  await tap("检查变化与范围");
  await box.getByText("灯台指南", { exact: false }).first().waitFor();
  await tap("生成各处读者预览");
  await box.getByText("确认发布到此处", { exact: true }).waitFor();
  await box.locator("iframe").first().scrollIntoViewIfNeeded();
  await box
    .locator("iframe")
    .first()
    .contentFrame()
    .getByText("合成正文青禾", { exact: false })
    .waitFor();
  await screenshot(p, "desktop-plugin-" + process.platform + "-" + port);
  await tap("确认发布到此处");
  await box.getByText("复制链接", { exact: true }).waitFor();
  const s = await api({ Action: "snapshot" });
  assert.equal(s.Dest.length, 1);
  assert(s.Dest[0].Single);
  const r = await fetch(s.Dest[0].URL);
  const html = await r.text();
  assert.equal(r.status, 200);
  assert(html.includes("合成正文青禾"));
  assert(!html.includes(doc));
  assert(!html.includes(book));
  if (process.env.LANTERN_TEST_SELECTION === "yes") {
    const { selectionFlow } = await import("./selection-flow.mjs");
    await selectionFlow({ p, api, Actor, pass, book, table, box, tap });
  }
  if (process.env.LANTERN_TEST_REVIEW === "yes") {
    const { review } = await import("./desktop-review.mjs");
    await review({ p, api, Actor, pass, book, box, tap });
  }
  if (process.env.LANTERN_TEST_BOOK === "yes") {
    const { bookFlow } = await import("./book-flow.mjs");
    await bookFlow({ p, api, Actor, pass, box, tap });
    if (process.env.LANTERN_FINAL_ZIP_SHA256)
      assert.equal(
        createHash("sha256")
          .update(await readFile("package.zip"))
          .digest("hex"),
        process.env.LANTERN_FINAL_ZIP_SHA256,
      );
  }
  if (process.env.LANTERN_TEST_JOURNEY === "yes") {
    const { journey } = await import("./journey.mjs");
    await journey({ p, api, Actor, pass, book, doc, box, tap, base });
  }
  if (process.env.LANTERN_TEST_FLOW === "yes") {
    const { scenarios } = await import("./desktop-flow.mjs");
    await scenarios({
      p,
      api,
      Actor,
      pass,
      book,
      doc,
      box,
      tap,
      table,
      protocol: process.platform,
    });
  }
  if (process.env.LANTERN_TEST_SYNC === "yes") {
    const kernel = async (route, body) =>
      p.evaluate(
        async ({ route, body }) => {
          const res = await fetch("/api/" + route, {
            method: "POST",
            body: JSON.stringify(body),
          });
          const resp = await res.json();
          if (resp.code !== 0) throw Error("kernel " + route);
          return resp.data;
        },
        { route, body },
      );
    const synthetic = await kernel("filetree/createDocWithMd", {
      notebook: book,
      path: "/同步验证" + Date.now(),
      markdown: "合成甲稿",
    });
    assert.match(synthetic, /^\d{14}-[a-z0-9]{7}$/);
    await kernel("sqlite/flushTransaction", {});
    const target = (await api({ Action: "site", Kind: "wiki", Name: "同步站" }))
      .Target;
    const snapshot = async () =>
      (await api({ Action: "snapshot" })).Dest.find((a) => a.ID === target);
    await api({
      Action: "activate",
      Target: target,
      Revision: (await snapshot()).Revision,
    });
    await api({
      Action: "grant",
      Actor,
      Target: target,
      Grant: { Rights: ["view", "preview", "publish", "sync", "update"] },
      Reauth: pass,
    });
    if (process.env.LANTERN_TEST_FLOW !== "yes")
      for (const Class of ["path", "private", "restriction"])
        await api({
          Action: "observeRule",
          Observer: { Root: book, Device: Actor, Class },
          Reauth: pass,
        });
    await tap("批量发布");
    if (!(await box.locator(".lamp-change-source").evaluate((el) => el.open)))
      await box.getByText("切换来源", { exact: true }).click();
    await box.locator("select").first().selectOption(book);
    await box.getByLabel("当前文档 ID").fill(synthetic);
    await box.getByText("知识库 · 同步站", { exact: false }).click();
    await tap("检查变化与范围");
    await tap("生成各处读者预览");
    await tap("确认发布到此处");
    await box.getByText("复制链接", { exact: true }).waitFor();
    const a = await snapshot(),
      link = a.Pages[0].URL;
    assert.equal(a.Pages[0].Version, 1);
    await api({
      Action: "sync",
      Target: target,
      Root: synthetic,
      Owner: Actor,
      Mode: "members",
      Revision: a.Revision,
    });
    const scan = async () => {
      await tap("任务与同步");
      await box.getByText("同步管理", { exact: true }).click();
      await tap("完整核对已发布来源");
      await box
        .locator("[role=status]")
        .filter({ hasText: /核对完成/ })
        .waitFor();
      console.log(await box.locator("[role=status]").innerText());
    };
    const delay = (ms) => new Promise((r) => setTimeout(r, ms));
    await scan();
    const append = async (text) => {
      await kernel("block/appendBlock", {
        dataType: "markdown",
        data: text,
        parentID: synthetic,
      });
      await kernel("sqlite/flushTransaction", {});
    };
    await append("稳定前乙稿");
    await scan();
    const started = Date.now();
    await delay(50000);
    await append("最终丙稿");
    await scan();
    await delay(12000);
    assert.equal((await snapshot()).Pages[0].Version, 1);
    await delay(50500);
    await scan();
    const final = await snapshot();
    assert.equal(final.Pages[0].Version, 2);
    const pub = await fetch(link);
    assert((await pub.text()).includes("最终丙稿"));
    await api({
      Action: "sync",
      Target: target,
      Root: synthetic,
      Mode: "manual",
      Owner: Actor,
      Revision: final.Revision,
    });
    await kernel("attr/setBlockAttrs", {
      id: synthetic,
      attrs: { "custom-draft": "1" },
    });
    await scan();
    assert.equal((await fetch(link)).status, 404);
    assert.equal((await fetch(s.Dest[0].URL)).status, 200);
    console.log(
      "PASS saved edit at 50s, no early commit, stable update once, paused draft closes, elapsed",
      Date.now() - started,
    );
  }
  await p.keyboard.press("Escape");
  console.log(
    "PASS SiYuan desktop pairing, notebook, document, reader preview, publish and new anonymous visit",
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
          x.includes("desktop") ||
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
