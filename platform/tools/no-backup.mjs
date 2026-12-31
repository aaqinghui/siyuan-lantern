// A disposable installation with no backup mount, key or recovery points.
import assert from "node:assert/strict";
import { chromium } from "playwright";
import { uid } from "../plugin/src/client.ts";
import { server } from "./runtime.mjs";

const { base, proof, close } = await server({ noBackup: true });
let browser;
try {
  browser = await chromium.launch();
  const p = await browser.newPage({ locale: "zh-CN" });
  p.setDefaultTimeout(6000);
  const errors = [];
  p.on("pageerror", (e) => errors.push(e.name));
  const click = (name) =>
    p.getByRole("button", { name, exact: true }).first().click();
  const action = (body) =>
    p.evaluate(
      async (body) => {
        const res = await fetch("/api/v1/admin/action", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Lantern": "1" },
          body: JSON.stringify(body),
        });
        return { status: res.status, value: await res.json() };
      },
      { ID: uid(), ...body },
    );
  await p.goto(base + "admin/");
  await click("首次认领");
  await p.locator("input[type=password]").fill(proof);
  await click("核验部署资格");
  await p.getByText("磁盘损坏无法恢复数据", { exact: false }).waitFor();
  await p.getByLabel("平台名称").fill("临时合成资料");
  await p.locator("input[type=password]").last().fill(uid());
  await click("确认认领");
  await click("已安全保存");
  await p.getByText("无备份模式。", { exact: false }).waitFor();
  const initial = await action({ Action: "snapshot" });
  assert.equal(initial.status, 200);
  const { Maintenance, Settings } = initial.value;
  assert.deepEqual(Object.keys(Maintenance).sort(), ["Free", "Mode"]);
  assert.equal(Maintenance.Mode, "disabled");
  assert.equal(Settings.AutoBackup, false);
  assert.equal(Settings.Keep, 0);
  await click("平台设置");
  assert.equal(await p.getByText(/保留备份份数|每天自动备份/).count(), 0);
  await click("维护");
  await p.getByText("此实例不生成备份", { exact: false }).waitFor();
  assert.equal(await p.getByText(/立即备份|只读演练|实际恢复/).count(), 0);
  for (const Action of ["backup", "restore", "drill", "maintenanceStatus"]) {
    for (const args of [
      {},
      { Authorize: true },
      { Mode: "background", ID: "mjob-" + uid() },
    ]) {
      const answer = await action({ Action, ...args });
      assert.equal(answer.status, 404, Action);
    }
  }
  await click("发布记录");
  await p.getByText("预览脱敏诊断").click();
  const report = JSON.parse(await p.locator("details pre").innerText());
  assert.equal(report.BackupMode, "disabled");
  assert.equal(report.Warning, "磁盘损坏无法恢复数据");
  assert.ok(Array.isArray(report.Events));
  assert.deepEqual(errors, []);
  console.log(
    "Chromium: first claim, disabled settings, maintenance, 12 forbidden actions and redacted diagnostics passed",
  );
} finally {
  await browser?.close();
  await close();
}
