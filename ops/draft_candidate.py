"""Keep one independently verified draft per protected job. Never import a PR bundle."""
from __future__ import annotations

import os
from pathlib import Path
import platform
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import ASSETS, REPO, canonical, parse_json, require, sha
from gate import gate
from github_release import assemble
from push_image import stable_context


def identity():
    env = os.environ
    commit = stable_context(env)
    require(env["GITHUB_JOB"] == "draft" and env["GITHUB_ACTIONS"] == "true"
            and env["RUNNER_ENVIRONMENT"] == "github-hosted" and env["RUNNER_ARCH"] == "X64"
            and env["RUNNER_OS"] == "Linux" and env["GITHUB_WORKFLOW_SHA"] == commit
            and env["GITHUB_WORKFLOW_REF"] == REPO + "/.github/workflows/prepare.yml@" + env["GITHUB_REF"]
            and int(env["GITHUB_RUN_ID"]) > 0 and int(env["GITHUB_RUN_ATTEMPT"]) > 0,
            "wrong draft job")
    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()
    require(git("rev-parse", "HEAD") == commit and not git("status", "--porcelain"),
            "dirty draft checkout")
    gate("source")
    require(subprocess.check_output(["node", "-v"], text=True).strip() == "v26.13.1"
            and subprocess.check_output(["npm", "-v"], text=True).strip() == "11.20.0",
            "draft toolchain changed")
    return dict(commit=commit, tree=git("rev-parse", "HEAD^{tree}"),
                run=int(env["GITHUB_RUN_ID"]), attempt=int(env["GITHUB_RUN_ATTEMPT"]),
                tag=env["GITHUB_REF"], role="release-draft", platform=platform.machine(),
                node=sha(Path(subprocess.check_output(["node", "-p", "process.execPath"],
                                                       text=True).strip()).read_bytes()),
                lock=sha(Path("platform/package-lock.json").read_bytes()),
                policy=sha(Path(".github/workflows/prepare.yml").read_bytes()))


def read_outputs(root):
    release = root / "release"
    require(not release.is_symlink() and {p.name for p in release.iterdir()} == ASSETS,
            "unexpected release files")
    result = {}
    for name in sorted(ASSETS):
        path = release / name
        require(path.is_file() and not path.is_symlink(), "not a regular asset")
        result[name] = sha(path.read_bytes())
    require(result["package.zip"] == sha(Path("platform/package.zip").read_bytes()),
            "different package from smoke")
    return result


def build():
    subprocess.run(["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
                   cwd="platform", check=True)
    subprocess.run(["node", "tools/plugin.mjs"], cwd="platform", check=True)
    gate("plugin")
    subprocess.run(["node", "tools/smoke-package.mjs"], cwd="platform", check=True)
    assemble()  # Reconcile both native checks, SBOMs and imported index before signing.


def guard(mode, root, inputs, now, builder=build, outputs=read_outputs):
    require(mode in ("prepare", "reserve"), "unknown draft operation")
    stamp = root / "checked-draft.json"
    intent = root / "upload-intent"
    require(not intent.exists(), "inspect existing draft before any further action")
    if mode == "prepare" and not stamp.exists():
        # A crash or concurrent invocation may not silently overwrite the build.
        (root / "build-intent").touch(exist_ok=False)
        builder()
        record = dict(inputs=inputs, checked=now, assets=outputs(root))
        with stamp.open("xb") as out:
            out.write(canonical(record))
    record = parse_json(stamp.read_bytes())
    require(canonical(record["inputs"]) == canonical(inputs) and 0 <= now-record["checked"] <= 900
            and record["assets"] == outputs(root), "stale, foreign or changed draft")
    if mode == "reserve":
        intent.touch(exist_ok=False)
    return record["assets"]


if __name__ == "__main__":
    mode, = sys.argv[1:]
    root = Path(os.environ["RUNNER_TEMP"])
    guard(mode, root, identity(), int(time.time()))
