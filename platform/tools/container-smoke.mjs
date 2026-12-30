// Explicitly opt in inside a disposable Linux guest using the already built
// local image. All test credentials and cookies exist only in this process.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { once } from "node:events";
import { mkdtempSync, writeFileSync, unlinkSync, rmdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import net from "node:net";
import { setTimeout as delay } from "node:timers/promises";
import { Client, uid } from "../plugin/src/client.ts";
assert(
  process.platform === "linux" && process.env.LANTERN_TEST_CONTAINER === "yes",
  "use only an isolated Linux test guest",
);
const name = "lantern-proof-" + uid().replaceAll("-", "").slice(0, 14);
const listener = net.createServer();
listener.listen(0, "127.0.0.1");
await once(listener, "listening");
const port = listener.address().port;
await new Promise((r) => listener.close(r));
const origin = "http://127.0.0.1:" + port,
  base = origin + "/";
const docker = (...args) =>
  execFileSync("docker", ["--host", "unix:///var/run/docker.sock", ...args], {
    encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
    env: {
      PATH: process.env.PATH,
      HOME: process.env.HOME,
      PORT: String(port),
      PUBLIC_URL: base,
      TRUSTED_PROXY: "",
    },
  });
const extra = process.env.LANTERN_TEST_AMD64 === "yes";
const image = extra ? "lantern:amd64-review" : "lantern:local";
const override = extra ? mkdtempSync(join(tmpdir(), "lantern-override-")) : "";
const auxiliary = join(override, "test.yaml");
if (extra)
  writeFileSync(
    auxiliary,
    "services:\n  lantern:\n    image: lantern:amd64-review\n    platform: linux/amd64\n",
  );
const compose = (...args) =>
  docker(
    "compose",
    "--env-file",
    "/dev/null",
    "-p",
    name,
    "-f",
    "compose.yaml",
    ...(extra ? ["-f", auxiliary] : []),
    ...args,
  );
assert(
  docker("image", "inspect", image, "--format", "{{.Config.User}}").trim() ===
    "10001:10001",
);
if (extra)
  assert.equal(
    docker("image", "inspect", image, "--format", "{{.Architecture}}").trim(),
    "amd64",
  );
const start = async () => {
  compose("up", "--no-build", "--pull", "never", "-d");
  for (let i = 0; i < 100; i++) {
    const r = await fetch(base + "healthz").catch(() => null);
    if (r?.ok && (await r.text()) === "ready") return;
    await delay(150);
  }
  throw Error("test container did not become ready");
};
let cookie = "";
const pass = uid();
async function send(body, identity = false) {
  const r = await fetch(
    base + "api/v1/" + (identity ? "identity" : "admin/action"),
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Lantern": "1",
        Origin: origin,
        ...(!identity ? { Cookie: cookie } : {}),
      },
      redirect: "error",
      body: JSON.stringify(identity ? body : { ID: uid(), ...body }),
    },
  );
  if (!r.ok)
    throw Error(
      "container action " + body.Action + " returned HTTP " + r.status,
    );
  if (identity) cookie = r.headers.get("set-cookie").split(";")[0];
  return r.json();
}
try {
  compose("run", "--rm", "--no-deps", "lantern", "-init");
  await start();
  const cid = compose("ps", "-q", "lantern").trim();
  assert(/^[0-9a-f]{12,64}$/.test(cid));
  const claim = execFileSync("tar", ["-xOf", "-"], {
    input: execFileSync(
      "docker",
      [
        "--host",
        "unix:///var/run/docker.sock",
        "cp",
        cid + ":/guard/claim",
        "-",
      ],
      { stdio: ["ignore", "pipe", "ignore"] },
    ),
    encoding: "utf8",
    stdio: ["pipe", "pipe", "ignore"],
  }).trim();
  assert(/^[\da-f]{36}$/.test(claim));
  await send(
    {
      Action: "claim",
      Name: "本地容器",
      Zone: "Asia/Shanghai",
      Proof: claim,
      Password: pass,
    },
    true,
  );
  const actor = new Client(base, new AbortController().signal);
  const pair = await actor.pair("隔离设备");
  await send({
    Action: "device",
    Actor: pair.Device,
    Mode: "active",
    Code: pair.Code,
    Reauth: pass,
  });
  await send({
    Action: "grant",
    Actor: pair.Device,
    Target: "new",
    Grant: { Rights: ["view", "preview", "create"] },
    Reauth: pass,
  });
  const staged = await actor.stage(
    { Target: "new", Root: "book", Kind: "book", Single: true },
    [
      {
        Title: "容器读者",
        Source: "demo",
        Ancestors: ["book"],
        Files: [],
        Markdown: "容器内的合成正文",
      },
    ],
  );
  assert(staged.Pages[0].Preview.includes("容器内的合成正文"));
  const result = await actor.call({
    Action: "commit",
    ID: staged.ID,
    Confirm: staged.Confirm,
  });
  assert(result.Available && result.URL.startsWith(base));
  assert((await (await fetch(result.URL)).text()).includes("容器内的合成正文"));
  console.log(
    "PASS Compose claim, pairing, grant, preview, commit and anonymous reader",
  );
  const job = {
    Action: "backup",
    ID: "mjob-" + uid(),
    Mode: "background",
    Reauth: pass,
  };
  const accepted = await send(job);
  assert.equal(accepted.Job.State, "running");
  let latest;
  for (let j = 0; j < 100; j++) {
    latest = await send({ Action: "maintenanceStatus", ID: job.ID });
    if (latest.Job.State !== "running") break;
    await delay(100);
  }
  assert.equal(latest.Job.State, "done");
  const point = latest.Job.Backup;
  assert(point);
  compose("stop");
  assert(
    compose("run", "--rm", "--no-deps", "lantern", "-inspect").includes(
      "干净停机 true",
    ),
  );
  await start();
  assert.equal((await fetch(result.URL)).status, 200);
  await assert.rejects(send({ Action: "snapshot" }));
  await send({ Action: "login", Password: pass }, true);
  const repeated = await send(job);
  assert.equal(repeated.Job.Backup, point);
  let snapshot;
  for (let j = 0; j < 100; j++) {
    snapshot = await send({ Action: "snapshot" });
    if (!snapshot.Maintenance.Checking) break;
    await delay(100);
  }
  assert.equal(snapshot.Maintenance.Points.length, 1);
  assert.equal(snapshot.Maintenance.Points[0].Name, point);
  const closed = await send({
    Action: "withdraw",
    Source: "demo",
    Terminate: true,
    Reauth: pass,
  });
  assert.equal(closed.State, "done");
  assert.equal((await fetch(result.URL)).status, 404);
  console.log(
    "PASS encrypted backup, clean inspection, three-volume restart, session invalidation, same-ID receipt and source withdrawal",
  );
} finally {
  try {
    compose("down", "--volumes");
  } finally {
    if (extra) {
      unlinkSync(auxiliary);
      rmdirSync(override);
    }
  }
}
