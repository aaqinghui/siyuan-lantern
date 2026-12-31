import { createHash, randomUUID } from "node:crypto";
import { spawn, execFileSync } from "node:child_process";
import { once } from "node:events";
import { readFile, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import assert from "node:assert/strict";
import net from "node:net";
import { chromium } from "playwright";
import { pathToFileURL } from "node:url";
import { Client } from "../plugin/src/client.ts";

const baseline = process.env.LANTERN_UPGRADE_FROM || "0.5.1";
const sameContract = ["0.5.0", "0.5.1"].includes(baseline);
const expected = new Map([
  ["0.5.1", "82be8322a57fa6b66f26c8338733f1a9760bfb2214acb7ab36480f02cf1bf74e"],
  ["0.5.0", "1898aa112fc3f145e18d20d5d44c33b26ce6cab4faedbe588995ffddc5e7972c"],
  ["0.4.0", "b30de023c925081f54165be3777ee9b7fff8fc0dd876df807a75a59ae35c483a"],
  ["0.3.0", "43ba5e555d73c14e2b5d77888b89515622d7627234f5abc0cbec38402567310f"],
  ["0.1.0", "92f10b301b836e787ec8668f64f57321d580b690ddecebfc9f36b9c3d12a6258"],
  ["0.2.0", "884a14ba8b23bdd79ca184b53a02c5d72a509fa8bb63e32348fa5adb01b4d098"],
]);
assert(expected.has(baseline));
const path = "artifacts/" + baseline + "/lantern-source.tar.gz";
const recorded = expected.get(baseline);
assert.equal(
  createHash("sha256")
    .update(await readFile(path))
    .digest("hex"),
  recorded,
);
const work = await mkdtemp(join(tmpdir(), "lantern-upgrade-"));
let processHandle;
const browser = await chromium.launch();
const p = await browser.newPage();
async function stop() {
  if (processHandle && processHandle.exitCode === null) {
    const done = once(processHandle, "exit");
    processHandle.kill("SIGTERM");
    const [code] = await done;
    assert.equal(code, 0);
  }
  processHandle = null;
}
try {
  execFileSync("tar", ["xzf", path, "-C", work]);
  const listener = net.createServer();
  listener.listen(0, "127.0.0.1");
  await once(listener, "listening");
  const port = listener.address().port;
  await new Promise((r) => listener.close(r));
  const base = "http://127.0.0.1:" + port + "/";
  const env = {
    ...process.env,
    DATA_DIR: join(work, "business"),
    GUARD_DIR: join(work, "guard"),
    BACKUP_DIR: join(work, "backup"),
    PUBLIC_URL: base,
    LISTEN: "127.0.0.1:" + port,
    TRUSTED_PROXY: "",
    TLS_CERT: "",
    TLS_KEY: "",
  };
  const previous = join(work, "previous"),
    next = join(work, "next");
  for (const [cwd, bin] of [
    [join(work, "platform"), previous],
    [process.cwd(), next],
  ])
    execFileSync("go", ["build", "-tags", "sqlite_fts5", "-o", bin, "."], {
      cwd,
    });
  execFileSync(previous, ["-init"], { env });
  async function boot(bin) {
    processHandle = spawn(bin, [], { env, stdio: "ignore" });
    for (let i = 0; i < 100; i++) {
      if ((await fetch(base + "healthz").catch(() => null))?.ok) return;
      if (processHandle.exitCode !== null) break;
      await delay(80);
    }
    throw Error("failed to start a verified generation");
  }
  await boot(previous);
  await p.goto(base + "admin/");
  const send = async (input, identity = false) => {
    const result = await p.evaluate(
      async (args) => {
        const r = await fetch(
          "/api/v1/" + (args.identity ? "identity" : "admin/action"),
          {
            method: "POST",
            headers: { "X-Lantern": "1", "Content-Type": "application/json" },
            body: JSON.stringify(args.input),
          },
        );
        return { ok: r.ok, value: await r.json() };
      },
      { input: identity ? input : { ID: randomUUID(), ...input }, identity },
    );
    if (!result.ok)
      throw Error("request " + input.Action + " " + result.value.Error);
    return result.value;
  };
  const password = randomUUID();
  await send(
    {
      Action: "claim",
      Name: "本地迁移",
      Zone: "Asia/Shanghai",
      Proof: await readFile(join(work, "guard", "claim"), "utf8"),
      Password: password,
    },
    true,
  );
  const modern = new Client(base, new AbortController().signal);
  if (!sameContract)
    await assert.rejects(modern.pair("新协议检测"), /无法确认平台协议|不兼容/);
  const { Client: OldClient } = await import(
    pathToFileURL(join(work, "platform/plugin/src/client.ts")).href
  );
  const c = new OldClient(base, new AbortController().signal);
  const pair = await c.pair("迁移合成设备");
  await send({
    Action: "device",
    Actor: pair.Device,
    Mode: "active",
    Code: pair.Code,
    Reauth: password,
  });
  await send({
    Action: "grant",
    Actor: pair.Device,
    Target: "new",
    Grant: { Rights: ["view", "preview", "create"] },
    Reauth: password,
  });
  const make = async (src) => {
    const candidate = await c.stage(
      { Target: "new", Kind: "book", Root: "trial", Single: true },
      [
        {
          Title: "迁移稿件",
          Source: src,
          Markdown: "清晨",
          Ancestors: ["trial"],
          Files: [],
        },
      ],
    );
    return c.call({
      Action: "commit",
      ID: candidate.ID,
      Confirm: candidate.Confirm,
    });
  };
  const a = await make("first"),
    b = await make("second");
  const snapshot = await send({ Action: "backup", Reauth: password });
  await send({
    Action: "withdraw",
    Source: "first",
    Terminate: true,
    Reauth: password,
  });
  assert.equal((await fetch(a.URL)).status, 404);
  await stop();
  execFileSync(next, ["-inspect"], { env });
  await boot(next);
  await assert.rejects(send({ Action: "snapshot" }));
  await send({ Action: "login", Password: password }, true);
  const state = await send({ Action: "snapshot" });
  assert.equal(state.Dest.length, 2);
  assert.equal((await fetch(a.URL)).status, 404);
  assert.equal((await fetch(b.URL)).status, 200);
  const plan = await send({
    Action: "drill",
    Backup: snapshot.Backup,
    Reauth: password,
  });
  assert(plan.Rows.length > 0);
  assert.equal((await fetch(a.URL)).status, 404);
  if (sameContract) {
    const added = await make("third");
    assert.equal((await fetch(added.URL)).status, 200);
  } else
    await assert.rejects(
      c.post("action", { Action: "begin", ID: randomUUID(), Authorize: true }),
    );
  const historical = await c.call({ Action: "query", ID: a.ID });
  console.log(
    sameContract
      ? "PASS prior client writes with the same contract and original historical result still queryable"
      : "PASS incompatible device writes rejected before staging; historical result still queryable",
  );
  assert(!historical.Available && !historical.URL);
  await stop();
  console.log(
    "PASS " +
      baseline +
      " to 0.5.3 restart: independent journal and backup, revoked link stayed closed, valid link and historical decision preserved, author session invalidated",
  );
} finally {
  await stop();
  await browser.close();
  await rm(work, { recursive: true, force: true });
}
