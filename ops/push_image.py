"""Push only the native, already-tested image to the pre-existing private package."""

import os
from pathlib import Path
import re
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import REPO, REGISTRY, COMMIT, SHA, require, sha, canonical, parse_json
from github_release import run, private_package

arch = sys.argv[1]
commit = os.environ["GITHUB_SHA"]
require(
    arch in ("arm64", "amd64")
    and re.fullmatch(COMMIT, commit)
    and os.environ["GITHUB_REPOSITORY"] == REPO,
    "trusted repository and architecture required",
)
# Containerd may return the descriptor digest as image Id. Bind the actual
# tested export to its OCI config, including the uncompressed rootfs diff IDs.
with tarfile.open("platform/artifacts/lantern-" + arch + ".tar") as archive:
    entries = parse_json(archive.extractfile("manifest.json").read())
    require(len(entries) == 1, "unexpected platform count")
    config = archive.extractfile(entries[0]["Config"]).read()
    approved_config = "sha256:" + sha(config)
local = parse_json(run("docker", "image", "inspect", "lantern:ready-" + arch))[0]
ids = {
    local["Id"],
    local.get("Descriptor", {}).get("annotations", {}).get("config.digest"),
}
require(approved_config in ids, "image no longer matches verified export")
private_package()
ref = REGISTRY + ":" + commit + "-" + arch
run("docker", "tag", "lantern:ready-" + arch, ref)
run("docker", "push", ref)
digest = run(
    "docker", "buildx", "imagetools", "inspect", ref, "--format", "{{json .Manifest}}"
)

digest = parse_json(digest)["digest"]
require(re.fullmatch("sha256:" + SHA, digest), "bad registry digest")
cfg = parse_json(
    run("docker", "buildx", "imagetools", "inspect", REGISTRY + "@" + digest, "--raw")
)["config"]["digest"]
require(
    cfg == approved_config,
    "pushed image differs from tested image",
)
public = Path(os.environ["RUNNER_TEMP"], "verified", arch)
public.mkdir(parents=True)
name = "sbom-" + arch + ".json"
data = Path("platform/artifacts", name).read_bytes()
(public / name).write_bytes(data)
(public / "image.json").write_bytes(
    canonical(
        {
            "commit": commit,
            "digest": digest,
            "arch": arch,
            "package": sha(Path("platform/package.zip").read_bytes()),
            "sbom": sha(data),
        }
    )
)
