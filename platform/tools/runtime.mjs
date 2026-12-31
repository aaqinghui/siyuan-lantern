import { spawn, execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtemp, readFile, rm, mkdir, copyFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { once } from "node:events";
import net from "node:net";
import { setTimeout as delay } from "node:timers/promises";
export async function server({ noBackup = false } = {}) {
  const root = await mkdtemp(join(tmpdir(), "lantern-run-"));
  const port = net.createServer();
  port.listen(0, "127.0.0.1");
  await once(port, "listening");
  const address = "127.0.0.1:" + port.address().port;
  await new Promise((r) => port.close(r));
  const env = {
    ...process.env,
    DATA_DIR: join(root, "data"),
    GUARD_DIR: join(root, "guard"),
    LANTERN_BACKUP_MODE: noBackup ? "disabled" : "enabled",
    LANTERN_GATE_DIR: "",
    BACKUP_DIR: noBackup ? "" : join(root, "backups"),
    LISTEN: address,
    PUBLIC_URL: "http://" + address + "/",
    TLS_CERT: "",
    TLS_KEY: "",
    TRUSTED_PROXY: "",
  };
  const bin = join(root, "lantern");
  const selected = process.env.LANTERN_TEST_PREBUILT_SHA256;
  if (selected) {
    await copyFile("lantern", bin);
    if (
      !/^[0-9a-f]{64}$/.test(selected) ||
      createHash("sha256")
        .update(await readFile(bin))
        .digest("hex") !== selected
    )
      throw Error("local test binary digest mismatch");
  } else execFileSync("go", ["build", "-tags", "sqlite_fts5", "-o", bin, "."]);
  execFileSync(bin, ["-init"], { env });
  const proof = await readFile(join(env.GUARD_DIR, "claim"), "utf8");
  const child = spawn(bin, [], { env, stdio: "ignore" });
  const close = async () => {
    if (child.exitCode === null) {
      child.kill("SIGTERM");
      await once(child, "exit");
    }
    await rm(root, { recursive: true, force: true });
  };
  const base = env.PUBLIC_URL;
  for (let j = 0; j < 100; j++) {
    if ((await fetch(base + "healthz").catch(() => null))?.ok)
      return { base, proof, close };
    await delay(100);
  }
  await close();
  throw Error("local server failed");
}
export const screenshot = async (page, name) => {
  await mkdir("test-results", { recursive: true });
  await page.screenshot({
    path: "test-results/" + name + ".png",
    fullPage: true,
    animations: "disabled",
  });
};
