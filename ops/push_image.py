"""Bind the tested native export to public metadata; verify the imported index."""

from __future__ import annotations

import base64
import gzip
import io
import os
from pathlib import Path
import re
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import (
    COMMIT,
    REPO,
    REPOSITORY_ID,
    SHA,
    canonical,
    parse_json,
    require,
    sha,
)
from registry import MAX_BLOB, MAX_JSON, configured, digest, manifest


def image_bytes(archive, arch, tested_id=None, proof_out=None):
    # The Docker and OCI containers can differ. The tested configuration and
    # each uncompressed filesystem layer must be byte-identical.
    require(0 < len(archive) <= MAX_BLOB, "unexpected image export size")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
        require(
            len(tar.getnames()) == len(set(tar.getnames())), "duplicate export path"
        )

        def read(name, cap):
            entry = tar.getmember(name)
            require(entry.isfile() and 0 < entry.size <= cap, "invalid export member")
            blob = tar.extractfile(entry).read()
            if name.startswith("blobs/sha256/"):
                require(name == "blobs/sha256/" + sha(blob), "changed OCI blob")
            return blob

        images = parse_json(read("manifest.json", MAX_JSON))
        require(len(images) == 1, "ambiguous native platform")
        entry = images[0]
        config = read(entry["Config"], MAX_JSON)
        obj = parse_json(config)
        if tested_id is not None and digest(config) != tested_id:
            # Docker's containerd store can identify the tested image by its
            # manifest ID instead of the config. Follow the hash, not a tag.
            require(
                re.fullmatch("sha256:" + SHA, tested_id)
                and "blobs/sha256/" + tested_id[7:] in tar.getnames(),
                "smoke image not present in verified export",
            )
            original = read("blobs/sha256/" + tested_id[7:], MAX_JSON)
            if proof_out is not None:
                proof_out["manifest"] = base64.b64encode(original).decode("ascii")
            desc = parse_json(original)
            require(
                desc.get("schemaVersion") == 2
                and desc.get("config", {}).get("digest") == digest(config)
                and [r["digest"] for r in desc.get("layers", [])]
                == [digest(read(n, MAX_BLOB)) for n in entry["Layers"]],
                "smoke manifest does not bind verified image",
            )
        ids = obj["rootfs"]["diff_ids"]
        require(
            arch in ("amd64", "arm64")
            and obj["os"] == "linux"
            and obj["architecture"] == arch
            and obj["rootfs"]["type"] == "layers"
            and 0 < len(ids) == len(entry["Layers"]) <= 64
            and obj["config"]["Entrypoint"] == ["/app/lantern"]
            and obj["config"]["User"] == "10001:10001"
            and not obj["config"].get("Cmd"),
            "invalid native configuration",
        )
        layers = []
        remaining = 2 * MAX_BLOB
        for name, expected in zip(entry["Layers"], ids):
            blob = read(name, MAX_BLOB)
            if blob.startswith(b"\x1f\x8b"):
                with gzip.GzipFile(fileobj=io.BytesIO(blob)) as z:
                    plain = z.read(remaining + 1)
            else:
                plain = blob
                blob = gzip.compress(plain, mtime=0)
            remaining -= len(plain)
            require(
                remaining >= 0 and digest(plain) == expected, "native rootfs changed"
            )
            layers.append(blob)
    return config, layers


def stable_context(env):
    version = parse_json(Path("platform/package.json").read_bytes())["version"]
    require(
        re.fullmatch(COMMIT, env.get("GITHUB_SHA", ""))
        and env.get("GITHUB_REPOSITORY") == REPO
        and env.get("GITHUB_REPOSITORY_ID") == str(REPOSITORY_ID)
        and env.get("GITHUB_EVENT_NAME") == "push"
        and env.get("GITHUB_REF_PROTECTED") == "true"
        and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", "v" + version)
        and env.get("GITHUB_REF") == "refs/tags/v" + version
        and env.get("GITHUB_ACTOR")
        == env.get("GITHUB_TRIGGERING_ACTOR")
        == REPO.split("/")[0],
        "owner and protected stable tag required",
    )
    return env["GITHUB_SHA"]


def records(folder, commit):
    result = {}
    for arch in ("amd64", "arm64"):
        root = folder / arch
        row = parse_json((root / "image.json").read_bytes())
        sbom = (root / ("sbom-" + arch + ".json")).read_bytes()
        require(
            set(row)
            == {"arch", "commit", "digest", "size", "config", "package", "sbom"}
            and row["arch"] == arch
            and row["commit"] == commit
            and re.fullmatch("sha256:" + SHA, row["config"])
            and all(re.fullmatch(SHA, row[k]) for k in ("package", "sbom"))
            and parse_json(sbom)["arch"] == arch
            and row["sbom"] == sha(sbom),
            "invalid native metadata",
        )
        result[arch] = row
    require(
        result["amd64"]["package"] == result["arm64"]["package"], "cross-platform drift"
    )
    return result


def tested_bytes(arch, proof_out=None):
    require(arch in ("amd64", "arm64"), "invalid architecture")
    src = Path("platform/artifacts")
    archive = (src / ("lantern-" + arch + ".tar")).read_bytes()
    proof = (src / ("tested-" + arch + ".sha256")).read_text().splitlines()
    require(len(proof) == 2 and sha(archive) == proof[0], "tested export changed")
    if proof_out is not None:
        proof_out.update(export=proof[0], tested_id=proof[1])
    return image_bytes(archive, arch, proof[1], proof_out)


def stage(arch, commit, folder):
    src = Path("platform/artifacts")
    proof = {}
    config, layers = tested_bytes(arch, proof)
    name = "sbom-" + arch + ".json"
    bill = (src / name).read_bytes()
    require(parse_json(bill)["arch"] == arch, "SBOM mismatch")
    package = sha(Path("platform/package.zip").read_bytes())
    raw = manifest(config, layers)
    out = folder / arch
    out.mkdir(parents=True)
    (out / name).write_bytes(bill)
    (out / "image.json").write_bytes(
        canonical(
            {
                "arch": arch,
                "commit": commit,
                "digest": digest(raw),
                "size": len(raw),
                "config": digest(config),
                "package": package,
                "sbom": sha(bill),
            }
        )
    )
    return config, layers, proof


def join(registry, commit, folder):
    verified = records(folder, commit)
    registry.check()
    raw = registry.join(verified, verify_only=True)
    out = folder / "index"
    out.mkdir()
    (out / "oci.json").write_bytes(raw)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "check-export":
            tested_bytes(sys.argv[2])
            sys.exit(0)
        commit = stable_context(os.environ)
        folder = Path(os.environ["RUNNER_TEMP"], "verified")
        require(sys.argv[1:] == ["index"], "only readback is permitted")
        join(configured(), commit, folder)
    except Exception:
        sys.exit("Private image verification or transfer failed. No fallback.")
