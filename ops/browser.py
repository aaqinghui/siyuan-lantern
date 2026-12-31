"""Run-scoped probe. No persistent browser lock or release image."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "platform"
LOCK = ROOT / "ops/browser.lock.json"
if os.environ.get("GITHUB_REF") == "refs/heads/ci/lantern-r18-20270101-711d" and os.environ.get("TRIAL_ARCHIVE"):
    LOCK = Path(os.environ["RUNNER_TEMP"]) / "trial-browser.json"
INPUTS = ("platform/package.json", "platform/package-lock.json", "ops/browser.Dockerfile",
          "ops/browser.py", ".github/workflows/isolate.yml", "ops/check.sh",
          ".github/actions/dependencies/action.yml")
PROBE = """
const pw = require('playwright');
(async () => {
  for (const engine of [pw.chromium, pw.webkit]) {
    const browser = await engine.launch();
    console.log("Container probe passed",engine.name(),browser.version());
    await browser.close();
  }
})().catch(() => process.exit(1))
"""


def fingerprint(root=ROOT):
    h = hashlib.sha256(b"ubuntu-24.04/linux/amd64/node26.13.1/npm11.20.0/v1")
    for name in INPUTS:
        h.update(hashlib.sha256((root / name).read_bytes()).digest())
    return h.hexdigest()


def selected():
    try:
        row = json.loads(LOCK.read_text())
        if (isinstance(row, dict) and set(row) == {"inputs", "archive", "image"}
                and row["inputs"] == fingerprint()
                and re.fullmatch("[0-9a-f]{64}", row["archive"])
                and re.fullmatch("sha256:[0-9a-f]{64}", row["image"])):
            return row
    except (OSError, ValueError, TypeError):
        pass
    return None


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def docker(image):
    # The browser process sees only the platform, never runner credentials or a Docker socket.
    results = APP / "test-results"
    results.mkdir(exist_ok=True)
    return ["docker", "run", "--rm", "--pull=never", "--network=none", "--shm-size=1g",
            "--user", f"{os.getuid()}:{os.getgid()}", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "-v", f"{APP}:/suite:ro",
            "-v", f"{results}:/suite/test-results:rw", "-e", "LANTERN_TEST_PREBUILT_SHA256", image]


def probe(image, inputs):
    actual = subprocess.check_output(
        ["docker", "image", "inspect", "--format",
         '{{.Id}} {{.Os}}/{{.Architecture}} {{index .Config.Labels "lantern.inputs"}}', image],
        text=True, timeout=10).strip()
    if actual != f"{image} linux/amd64 {inputs}":
        raise ValueError("unexpected browser environment")
    subprocess.run(docker(image) + ["node", "-e", PROBE], check=True, timeout=45)


def build(archive, *, node_only=False):
    inputs = fingerprint()
    # Explicit allowlist. Never copy the checkout, npm config or any test output.
    with tempfile.TemporaryDirectory() as d:
        work = Path(d)
        shutil.copyfile(ROOT / "ops/browser.Dockerfile", work / "Dockerfile")
        shutil.copy2(shutil.which("node"), work / "node")
        shutil.copytree(Path(shutil.which("npm")).resolve().parents[1], work / "npm", symlinks=True)
        if node_only:
            subprocess.run(["docker", "build", "--progress=plain", "--platform=linux/amd64",
                            "--target=node-probe", d], check=True)
            return
        shutil.copytree(APP / "node_modules/playwright-core", work / "playwright-core")
        # BuildKit may report an index digest. Pin the local config ID used by docker run.
        tag = "lantern-browser:seed-" + inputs
        subprocess.run(["docker", "build", "--platform=linux/amd64", "-t", tag,
                        "--build-arg", "INPUTS=" + inputs, d], check=True)
        image = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", tag],
                                        text=True).strip()
    probe(image, inputs)
    subprocess.run(["docker", "save", "-o", archive, image], check=True)
    row = dict(inputs=inputs, image=image, archive=digest(archive))
    print("Review before pinning ops/browser.lock.json", json.dumps(row), "bytes", archive.stat().st_size)
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        for key, value in row.items():
            print(f"{key}={value}", file=out)


def restore(archive, *, required=False):
    row = selected()
    if row:
        try:
            if archive.is_symlink() or not archive.is_file() or digest(archive) != row["archive"]:
                raise ValueError("missing or changed archive")
            subprocess.run(["docker", "load", "-i", archive], check=True, timeout=90)
            probe(row["image"], row["inputs"])
            return row["image"]
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            print("Prebuilt unavailable:", type(exc).__name__, flush=True)
    if required:
        raise RuntimeError("Exact container required for this trial")
    # Only setup can fall back. Never retry a failed test.
    subprocess.run(["./node_modules/.bin/playwright", "install", "--with-deps", "chromium", "webkit"],
                   cwd=APP, check=True)
    return ""


def main():
    action, = sys.argv[1:]
    folder = Path(os.environ["RUNNER_TEMP"])
    archive, state = folder / "lantern-browser.tar", folder / "lantern-browser.mode"
    if action == "select":
        print("archive=" + (selected() or {}).get("archive", ""), file=open(os.environ["GITHUB_OUTPUT"], "a"))
    elif action in ("node-probe", "build"):
        build(archive, node_only=action == "node-probe")
    elif action == "prepare":
        image = restore(archive, required=os.environ.get("TRIAL_REQUIRE_IMAGE") == "1")
        state.write_text(image)
        print("Browser environment:", image or "host")
    elif action in ("browser-e2e", "no-backup"):
        image = state.read_text()
        if image and image != (selected() or {}).get("image"):
            sys.exit("Browser pin changed")
        command = ["npm", "run", "e2e"] if action == "browser-e2e" else ["node", "tools/no-backup.mjs"]
        sys.exit(subprocess.call((docker(image) if image else []) + command, cwd=APP))
    else:
        sys.exit("unknown browser action")


if __name__ == "__main__":
    started = time.monotonic()
    try:
        main()
    finally:
        print(f"browser {sys.argv[1]} {time.monotonic() - started:.2f}s")
