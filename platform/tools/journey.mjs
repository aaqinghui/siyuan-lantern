import assert from "node:assert/strict";
import { setTimeout as delay } from "node:timers/promises";
import { screenshot } from "./runtime.mjs";

// Called only after desktop.mjs verifies both local processes and the synthetic book.
export async function journey({ p, api, Actor, pass, book, box, tap, base }) {
  const kernel = async (route, body = {}) =>
    p.evaluate(
      async ([route, body]) => {
        const r = await fetch("/api/" + route, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const res = await r.json();
        if (res.code !== 0) throw Error("host operation " + route);
        return res.data;
      },
      [route, body],
    );
  const checked = (state, expected) => {
    if (!state) throw Error(expected);
  };
  const snapshot = () => api({ Action: "snapshot" });
  const dest = async (Target) =>
    (await snapshot()).Dest.find((d) => d.ID === Target);
  const modify = async (Target, Action, extra = {}) =>
    api({ Action, Target, Revision: (await dest(Target)).Revision, ...extra });
  const grant = async (Target, actor = Actor) =>
    api({
      Action: "grant",
      Actor: actor,
      Target,
      Grant: {
        Rights: ["view", "preview", "publish", "update", "sync", "withdraw"],
      },
      Reauth: pass,
    });
  const make = async (Kind, Name) => {
    const target = (await api({ Action: "site", Kind, Name })).Target;
    await modify(target, "activate");
    await grant(target);
    return target;
  };
  const read = async (url, code = 200) => {
    const r = await fetch(url, { redirect: "manual" });
    assert.equal(r.status, code);
    return r.text();
  };
  const upload = async () =>
    p.evaluate(async () => {
      const fd = new FormData();
      fd.append("assetsDirPath", "/assets/");
      const png =
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
      const bytes = Uint8Array.from(atob(png), (c) => c.charCodeAt(0));
      fd.append(
        "file[]",
        new Blob([bytes], { type: "image/png" }),
        "sample.png",
      );
      fd.append(
        "file[]",
        new Blob(["合成附件"], { type: "text/plain" }),
        "chapter.txt",
      );
      const r = await fetch("/api/asset/upload", { method: "POST", body: fd });
      const x = await r.json();
      if (x.code !== 0 || x.data?.succFiles?.length !== 2)
        throw Error("fixture upload");
      return x.data.succFiles.map((f) => f.path);
    });
  const [image, file] = await upload();
  assert(image.startsWith("assets/") && file.startsWith("assets/"));
  const unique = Date.now(),
    title = "连续指南" + unique;
  const guide = await kernel("filetree/createDocWithMd", {
    notebook: book,
    path: "/" + title,
    markdown: "合成初版\n\n![示意](" + image + ")",
  });
  const appendix = await kernel("filetree/createDocWithMd", {
    notebook: book,
    path: "/" + title + "/附录",
    markdown: "[说明](" + file + ")",
  });
  const flush = () => kernel("sqlite/flushTransaction");
  await flush();
  const paragraph = async (id) =>
    (await kernel("block/getChildBlocks", { id })).find((a) => a.type === "p")
      ?.id;
  async function change(id, text) {
    const block = await paragraph(id);
    assert(block);
    await kernel("block/updateBlock", {
      id: block,
      dataType: "markdown",
      data: text,
    });
    await flush();
  }
  const blog = await make("blog", "旅程博客"),
    wiki = await make("wiki", "旅程甲站"),
    manual = await make("manual", "旅程手册");
  for (const Class of ["path", "private", "restriction"])
    await api({
      Action: "observeRule",
      Observer: { Root: book, Device: Actor, Class },
      Reauth: pass,
    });
  const select = async (labels, kind = "doc", missing = false) => {
    await tap("批量发布");
    if (!(await box.locator(".lamp-change-source").evaluate((el) => el.open)))
      await box.getByText("切换来源", { exact: true }).click();
    await box.locator("select").first().selectOption(book);
    await box.getByLabel("当前文档 ID").fill(guide);
    await box.locator("select").nth(1).selectOption(kind);
    for (const label of labels) {
      if (label === "分享") {
        await box.getByText("新建独立分享 · 无需建站", { exact: true }).click();
        await box.getByLabel("生效后小时数").fill("0.03125");
      } else
        await box
          .locator("label.lamp-check")
          .filter({ hasText: label })
          .first()
          .click();
    }
    await tap("检查变化与范围");
    await box
      .locator("[role=status]")
      .filter({ hasText: "可选" })
      .waitFor({ timeout: 20000 });
    await box.getByLabel("首次发布别名", { exact: false }).fill("install");
    await tap("生成各处读者预览");
    if (missing) {
      await box
        .locator("[role=status]")
        .filter({ hasText: /来源待核实|附件|资源/ })
        .waitFor({ timeout: 12000 });
      assert.equal(
        await box.getByText("确认发布到此处", { exact: true }).count(),
        0,
      );
      return;
    }
    await box
      .locator("[role=status]")
      .filter({ hasText: "逐处核对后" })
      .waitFor({ timeout: 20000 });
    assert.equal(
      await box.getByText("确认发布到此处", { exact: true }).count(),
      labels.length,
    );
    for (let j = 0; j < labels.length; j++) {
      await box.getByText("确认发布到此处", { exact: true }).first().click();
      await box
        .getByText("复制链接", { exact: true })
        .nth(j)
        .waitFor({ timeout: 20000 });
    }
  };
  const scan = async () => {
    await tap("任务与同步");
    await box.getByText("同步管理", { exact: true }).click();
    await tap("完整核对已发布来源");
    await box
      .locator("[role=status]")
      .filter({ hasText: "核对完成" })
      .waitFor({ timeout: 25000 });
    console.log("scan:", await box.locator("[role=status]").innerText());
  };
  const current = async (target) =>
    (await dest(target)).Pages.find((a) => a.Source === guide);
  async function verify(target, yes, no) {
    const copy = await current(target);
    assert(copy?.URL && copy.Alias === "install");
    const html = await read(copy.URL);
    checked(
      html.includes(yes) && !html.includes(no),
      "destination content mismatch",
    );
    const imageURL = html.match(/class="zoom" href="([^"]+)"/)?.[1];
    assert(imageURL);
    const response = await fetch(imageURL);
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("content-type"), "image/png");
    return imageURL;
  }
  await select(["旅程博客", "旅程甲站", "分享"]);
  await select(["旅程手册"], "tree");
  const fixed = (await snapshot()).Dest.find(
    (d) => d.Kind === "share" && d.Pages.some((p) => p.Source === guide),
  );
  for (const d of [blog, wiki, manual, fixed.ID])
    await verify(d, "合成初版", "青禾");
  console.log(
    "PASS B1 first publication to blog, Wiki, manual and fixed link with independent images",
  );
  await modify(wiki, "sync", { Owner: Actor, Mode: "members", Root: guide });
  await scan();
  await change(guide, "青禾");
  await select(["旅程博客"]);
  await verify(blog, "青禾", "合成初版");
  for (const d of [wiki, manual, fixed.ID]) await verify(d, "合成初版", "青禾");
  console.log("PASS B2 update only blog");
  await scan();
  await change(appendix, "[说明](assets/absent-" + unique + ".txt)");
  await select(["旅程手册"], "tree", true);
  await verify(manual, "合成初版", "青禾");
  await delay(62500);
  await scan();
  await verify(wiki, "青禾", "合成初版");
  await verify(manual, "合成初版", "青禾");
  console.log(
    "PASS B3 Wiki stable auto update with unchanged image, required missing attachment blocks manual batch",
  );
  await change(appendix, "[新说明](" + file + ")");
  await select(["旅程手册"], "tree");
  await verify(manual, "青禾", "合成初版");
  console.log("PASS B4 retry manual only");
  const oldManual = (await current(manual)).URL;
  await p.keyboard.press("Escape");
  const originalOwner = process.env.LANTERN_TEST_OWNER === "yes";
  let toggle;
  const deviceRequests = base + "api/v1/device/**";
  if (originalOwner) {
    await p.route(deviceRequests, (r) => r.abort("internetdisconnected"));
    const unavailable = await p.evaluate(
      async (endpoint) =>
        fetch(endpoint, { method: "POST", body: "{}" }).then(
          () => false,
          () => true,
        ),
      base + "api/v1/device/action",
    );
    assert(unavailable);
  } else {
    await p.locator("#barMainMenu").click();
    await p
      .getByText("设置", { exact: true })
      .filter({ visible: true })
      .first()
      .click();
    await p
      .getByText("集市", { exact: true })
      .filter({ visible: true })
      .first()
      .click();
    toggle = p
      .locator("[data-name=siyuan-lantern] input[data-type=plugin-enable]")
      .first();
    await toggle.click();
    await p
      .locator('[data-topbar-entry="plugin:siyuan-lantern:lantern"]')
      .waitFor({ state: "detached" });
  }
  await modify(manual, "remove", { Sources: [guide] });
  await read(oldManual, 404);
  const other = (await dest(manual)).Pages.find((a) => a.Source === appendix);
  assert((await read(other.URL)).includes("下载"));
  await verify(blog, "青禾", "合成初版");
  await verify(wiki, "青禾", "合成初版");
  await verify(fixed.ID, "合成初版", "青禾");
  console.log(
    originalOwner
      ? "PASS B5 publishing transport offline, withdrawal keeps independent readers"
      : "PASS B5 plugin disabled, manual withdrawal preserves other chapters and destinations",
  );
  await delay(Math.max(0, fixed.Deadline - Date.now() + 100));
  await read(fixed.URL, 404);
  const right = await make("wiki", "旅程乙站");
  assert.equal((await dest(right)).Pages.length, 0);
  if (originalOwner) {
    await p.unroute(deviceRequests);
    await p
      .locator('[data-topbar-entry="plugin:siyuan-lantern:lantern"]')
      .first()
      .click();
    await box.getByText("检查变化与范围", { exact: true }).waitFor();
    await scan();
    const before = (await dest(wiki)).Scopes[guide];
    assert.equal(before.Owner, Actor);
    assert.equal(before.Mode, "members");
    const last = (await snapshot()).Devices.find(
      (d) => d.ID === Actor,
    ).LastCheck;
    assert(last?.At && Date.now() - last.At < 15000);
    await tap("任务与同步");
    p.once("dialog", (d) => d.accept());
    await box
      .locator("section")
      .filter({ hasText: "旅程甲站" })
      .getByText("暂停自动同步", { exact: true })
      .last()
      .click();
    await box
      .locator("section")
      .filter({ hasText: "旅程甲站" })
      .getByText("已暂停 / 手动", { exact: false })
      .last()
      .waitFor();
    const after = (await dest(wiki)).Scopes[guide];
    assert.equal(after.Mode, "manual");
    assert.equal(after.Owner, Actor);
    assert(after.Epoch > before.Epoch);
    console.log(
      "PASS original owner reconnected with same identity, paused its own Wiki A before editing; epoch advanced",
    );
  } else {
    await modify(wiki, "sync", { Root: guide, Owner: Actor, Mode: "manual" });
    await toggle.click();
    await p.keyboard.press("Escape");
    await p
      .locator('[data-topbar-entry="plugin:siyuan-lantern:lantern"]')
      .click();
    await tap("连接平台");
    await box.locator("input[type=url]").fill(base);
    if (await box.getByText("更换平台或重新配对").isVisible())
      await box.getByText("更换平台或重新配对").click();
    await box.getByRole("button", { name: /申请配对/ }).click();
    await box.getByText("检查授权", { exact: true }).waitFor();
    const code = (await box.locator("strong").first().innerText())
      .split(" ")
      .at(-1);
    const replacement = (await snapshot()).Devices.find(
      (a) => a.Status === "pending",
    ).ID;
    await api({
      Action: "device",
      Actor: replacement,
      Mode: "active",
      Code: code,
      Reauth: pass,
    });
    await grant(right, replacement);
    await tap("检查授权");
    await p
      .locator(".lantern-panel[aria-busy=true]")
      .waitFor({ state: "detached" });
    await tap("批量发布");
    await box.locator(".lamp-change-source").waitFor();
    assert(!(await box.innerText()).includes("旅程甲站"));
  }
  await change(guide, "暮雪");
  await select(["旅程乙站"]);
  console.log(
    originalOwner
      ? "PASS B6 deadline, Wiki B published while the original Wiki A owner stays online and paused"
      : "PASS B6 deadline, re-enable and reapprove device for Wiki B only",
  );
  const wikiLink = (await current(wiki)).URL;
  const wikiImg = await verify(wiki, "青禾", "暮雪");
  const pair = async () => {
    assert.equal((await current(wiki)).URL, wikiLink);
    assert.equal(await verify(wiki, "青禾", "暮雪"), wikiImg);
    await verify(blog, "青禾", "暮雪");
    await read(oldManual, 404);
    await read(fixed.URL, 404);
    for (const [target, a, b] of [
      [wiki, "青禾", "暮雪"],
      [right, "暮雪", "青禾"],
    ]) {
      const d = await dest(target);
      if (d.Status !== "live") {
        await read(d.URL, 404);
        continue;
      }
      await verify(target, a, b);
      assert(
        (await read(d.URL + "search?q=" + encodeURIComponent(a))).includes(
          "1 篇结果",
        ),
      );
      assert(
        (await read(d.URL + "search?q=" + encodeURIComponent(b))).includes(
          "0 篇结果",
        ),
      );
    }
  };
  await delay(61500);
  await scan();
  if (originalOwner) {
    const scope = (await dest(wiki)).Scopes[guide];
    assert(scope.Owner === Actor && scope.Mode === "manual");
    assert(
      Date.now() -
        (await snapshot()).Devices.find((d) => d.ID === Actor).LastCheck.At <
        15000,
    );
    console.log("PASS same online owner still paused after more than 61s");
  }
  await pair();
  let old = (await current(right)).URL;
  await modify(right, "editSite", { Name: "旅程乙站", URL: base + "another/" });
  await read(old, 404);
  await pair();
  old = (await current(right)).URL;
  await modify(right, "remove", { Sources: [guide] });
  await read(old, 404);
  await verify(wiki, "青禾", "暮雪");
  await select(["旅程乙站"]);
  await read(old, 404);
  await pair();
  for (const Action of [
    "stop",
    "activate",
    "delete",
    "restoreSite",
    "activate",
  ]) {
    await modify(right, Action, { Selected: [guide] });
    await pair();
  }
  const Backup = (await api({ Action: "backup", Reauth: pass })).Backup;
  const plan = await api({
    Action: "drill",
    Target: right,
    Backup,
    Reauth: pass,
  });
  await api({
    Action: "restore",
    Target: right,
    Backup,
    Confirm: plan.Plan,
    Revision: plan.Revision,
    Terminate: true,
    Reauth: pass,
  });
  await pair();
  await modify(right, "activate", { Selected: [guide] });
  await pair();
  await screenshot(p, "dual-wiki-desktop");
  console.log(
    "PASS A11 same alias different editions, original links and images, 61s online, route change, local withdrawal, new identity, stop/activate, delete/restore and single-site recovery",
  );
}
