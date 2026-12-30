// Only against an isolated host containing the synthetic fixture from seed-fixture.mjs.
// Never accept a remote endpoint, an unverified package, or an existing installation.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { chromium } from "playwright";

const [root, version, port, debug, book, expected] = process.argv.slice(2);
assert(process.env.LANTERN_DISPOSABLE_HOST === "yes");
assert(
  root &&
    fs.realpathSync(root) === root &&
    /^\/(?:private\/)?tmp\/(?:lantern-r3-ui-[A-Za-z0-9]+|review\/sessions)\/3\.(?:9\.1|8\.12)$/.test(
      root,
    ),
);
assert(
  ["3.8.12", "3.9.1"].includes(version) && path.basename(root) === version,
);
assert(
  port !== debug &&
    [port, debug].every((k) => /^\d{4,5}$/.test(k) && k !== "6806"),
);
assert(/^\d{14}-[a-z0-9]{7}$/.test(book));
for (const n of [port, debug]) {
  const ids = execFileSync("lsof", ["-n", "-t", "-iTCP:" + n, "-sTCP:LISTEN"], {
    encoding: "utf8",
  })
    .trim()
    .split(/\s+/);
  for (const id of ids) {
    assert(/^\d+$/.test(id));
    const cmd = execFileSync("ps", ["-p", id, "-o", "command="], {
      encoding: "utf8",
    });
    assert(
      cmd.includes("--workspace " + root + "/space") ||
        cmd.includes("--workspace=" + root + "/space"),
    );
  }
}
const blob = fs.readFileSync("package.zip");
const digest = createHash("sha256").update(blob).digest("hex");
assert.equal(digest, expected);
const browser = await chromium.connectOverCDP("http://127.0.0.1:" + debug);
const p = browser
  .contexts()
  .flatMap((c) => c.pages())
  .find(
    (p) =>
      p.url().split("?")[0] ===
      "https://127.0.0.1:" + port + "/stage/build/app/",
  );
assert(p);
const events = [];
p.setDefaultTimeout(8000);
try {
  const checkHost = async () =>
    assert(
      await p.evaluate(
        async ({ version, book }) => {
          const post = async (name) =>
            (
              await (
                await fetch("/api/" + name, {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: "{}",
                  redirect: "error",
                })
              ).json()
            ).data;
          return (
            (await post("system/version")) === version &&
            (await post("notebook/lsNotebooks")).notebooks.some(
              (b) => b.id === book && b.name === "灯台合成测试" && !b.closed,
            )
          );
        },
        { version, book },
      ),
    );
  await checkHost();
  const entry = p.locator(
    '[data-topbar-entry="plugin:siyuan-lantern:lantern"]',
  );
  const toggle = p.locator('[data-type="plugin-enable"]:visible');
  async function observe(action, expected, checked) {
    await entry
      .first()
      .waitFor({ state: expected ? "attached" : "detached", timeout: 12000 });
    await p.waitForTimeout(320);
    const n = await entry.count();
    assert.equal(n, expected);
    if (checked !== null) {
      assert.equal(await toggle.count(), 1);
      assert.equal(await toggle.isChecked(), checked);
    }
    events.push({
      action,
      entryCount: n,
      checked,
      time: new Date().toISOString(),
    });
  }
  await observe("before-install", 0, null);
  await p.keyboard.press("Escape");
  await p.locator("#barMainMenu").click();
  await p.getByText("设置", { exact: true }).first().click();
  await p.locator("[data-name=bazaar]").first().click();
  await p.waitForTimeout(600);
  const trust = p.getByRole("button", { name: "信任", exact: true });
  if (await trust.isVisible()) await trust.click();
  await p.getByText("已下载", { exact: true }).first().click();
  await p
    .locator('input[type=file][accept*="zip"]')
    .setInputFiles({
      name: "package.zip",
      mimeType: "application/zip",
      buffer: blob,
    });
  await p.getByRole("button", { name: "确定", exact: true }).last().click();
  await toggle.first().waitFor();
  assert.equal(await toggle.count(), 1);
  assert(
    await toggle.evaluate((el) =>
      el.parentElement.parentElement.innerText.includes("灯台发布"),
    ),
  );
  // SiYuan inserts the switch before completing automatic enablement.
  await p.waitForTimeout(1200);
  if (!(await toggle.isChecked())) await toggle.click();
  await observe("installed-enabled", 1, true);
  await toggle.click();
  await observe("disabled", 0, false);
  await toggle.click();
  await observe("re-enabled", 1, true);
  await p.keyboard.press("Escape");
  await p.reload({ waitUntil: "domcontentloaded" });
  await observe("reloaded", 1, null);
  await checkHost();
  console.log(
    JSON.stringify({
      os: process.platform,
      arch: process.arch,
      version,
      sha256: digest,
      bytes: blob.length,
      selector: "plugin:siyuan-lantern:lantern",
      events,
    }),
  );
} finally {
  await browser.close();
}
