"""Seal exact native bytes on Actions; verify both SSH-bound archives before import."""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import io
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import COMMIT, REPO, REPOSITORY_ID, SHA, canonical, parse_json, require, sha, version
from push_image import stable_context, stage
from registry import MAX_BLOB, MAX_JSON, configured, digest, index_bytes, manifest

RECIPIENT = "age1hfu6zwen5tpz6eq6v8nt3nc7e9gh84vxwcupegnclrsk4xwrrawsz02474"
ARCHES = ("amd64", "arm64")
MAX_ARCHIVE = 72 << 20
MAGIC = b"age-encryption.org/v1\n-> X25519 "


def age(data, *args):
    # Never inherit publisher credentials, proxies, API settings or a user keyring.
    result = subprocess.run(
        ["age", *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={"PATH": os.environ["PATH"], "HOME": "/nonexistent"}, timeout=90,
    )
    require(result.returncode == 0 and 0 < len(result.stdout) < MAX_ARCHIVE, "age failed")
    return result.stdout


def encode(binding, row, proof, config, layers):
    header = dict(schema=1, binding=binding, image=row, proof=proof,
                  manifest=parse_json(manifest(config, layers)))
    raw = canonical(header)
    require(len(raw) <= 2 * MAX_JSON, "oversized handoff header")
    return b"".join([raw, config, *layers])


def seal(arch):
    env = os.environ
    commit = stable_context(env)
    require(env["GITHUB_ACTIONS"] == "true" and env["RUNNER_ENVIRONMENT"] == "github-hosted",
            "hosted release required")
    folder = Path(env["RUNNER_TEMP"], "verified")
    config, layers, proof = stage(arch, commit, folder)
    row = parse_json((folder / arch / "image.json").read_bytes())
    binding = dict(repository=REPO, repository_id=REPOSITORY_ID, tag=env["GITHUB_REF_NAME"],
                   commit=commit, run_id=int(env["GITHUB_RUN_ID"]),
                   attempt=int(env["GITHUB_RUN_ATTEMPT"]), package=row["package"])
    require(env["GITHUB_REF"] == "refs/tags/" + binding["tag"], "tag mismatch")
    encrypted = age(encode(binding, row, proof, config, layers), "-r", RECIPIENT)
    require(encrypted.startswith(MAGIC), "unexpected encryption format")
    with (folder / "image.age").open("xb") as output:
        output.write(encrypted)


def checked_binding(raw):
    b = parse_json(raw)
    require(set(b) == {"repository", "repository_id", "tag", "commit", "run_id",
                       "attempt", "package", "artifacts"}
            and b["repository"] == REPO and b["repository_id"] == REPOSITORY_ID
            and b["tag"].startswith("v") and re.fullmatch(COMMIT, b["commit"])
            and re.fullmatch(SHA, b["package"]) and set(b["artifacts"]) == set(ARCHES),
            "untrusted target")
    version(b["tag"][1:])
    artifacts = b.pop("artifacts")
    for item in artifacts.values():
        require(set(item) == {"id", "sha256"} and re.fullmatch(SHA, item["sha256"]),
                "invalid artifact binding")
    ids = [item["id"] for item in artifacts.values()]
    require(len(set(ids)) == 2 and all(type(i) is int and i > 0 for i in
                                      [*ids, b["run_id"], b["attempt"]]), "invalid run or IDs")
    return b, artifacts


def read_archive(path, expected):
    # Verify the original Actions ZIP, not a locally recompressed archive.
    require(path.is_file() and not path.is_symlink(), "invalid archive path")
    with path.open("rb") as file:
        data = file.read(MAX_ARCHIVE + 1)
    require(len(data) <= MAX_ARCHIVE and sha(data) == expected, "wrong artifact digest")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        require(len(archive.infolist()) == 1, "expected one sealed file")
        entry = archive.infolist()[0]
        require(entry.orig_filename == "image.age" and 0 < entry.file_size < MAX_ARCHIVE
                and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
                and entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                "unexpected archive member")
        encrypted = archive.read(entry)
    require(encrypted.startswith(MAGIC), "expected one sealed image")
    return encrypted


def decode(raw, binding, arch):
    end = raw.find(b"\n", 0, 2 * MAX_JSON)
    require(end > 0 and len(raw) <= MAX_ARCHIVE, "invalid sealed data")
    header = parse_json(raw[:end])
    require(set(header) == {"schema", "binding", "image", "proof", "manifest"}
            and canonical(header) == raw[:end + 1] and header["schema"] == 1
            and canonical(header["binding"]) == canonical(binding), "wrong release binding")
    desc, proof, row = header["manifest"], header["proof"], header["image"]
    payload = io.BytesIO(raw[end + 1:])

    def take(d, cap):
        size = d["size"]
        require(type(size) is int and 0 < size <= cap, "invalid OCI size")
        data = payload.read(size)
        require(len(data) == size and digest(data) == d["digest"], "OCI content changed")
        return data

    config = take(desc["config"], MAX_JSON)
    obj = parse_json(config)
    ids = obj["rootfs"]["diff_ids"]
    require(obj["architecture"] == arch and obj["os"] == "linux"
            and obj["rootfs"]["type"] == "layers" and 0 < len(ids) == len(desc["layers"]) <= 64
            and obj["config"]["Entrypoint"] == ["/app/lantern"]
            and obj["config"]["User"] == "10001:10001" and not obj["config"].get("Cmd"),
            "unexpected platform or runtime")
    layers = []
    remaining = 2 * MAX_BLOB
    for layer, expected in zip(desc["layers"], ids):
        blob = take(layer, MAX_BLOB)
        content = hashlib.sha256()
        with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
            while chunk := stream.read(65536):
                remaining -= len(chunk)
                require(remaining >= 0, "oversized rootfs")
                content.update(chunk)
        require("sha256:" + content.hexdigest() == expected, "rootfs changed")
        layers.append(blob)
    image = manifest(config, layers)
    require(not payload.read(1) and image == canonical(desc) and re.fullmatch(SHA, row["sbom"])
            and row == dict(arch=arch, commit=binding["commit"], package=binding["package"],
                            digest=digest(image), size=len(image), config=digest(config),
                            sbom=row["sbom"]), "invalid image descriptor")
    require(re.fullmatch(SHA, proof["export"]), "invalid export evidence")
    if proof["tested_id"] == digest(config):
        require(set(proof) == {"export", "tested_id"}, "unexpected config proof")
    else:
        original = base64.b64decode(proof["manifest"], validate=True)
        tested = parse_json(original)
        require(set(proof) == {"export", "tested_id", "manifest"}
                and digest(original) == proof["tested_id"] and tested["schemaVersion"] == 2
                and tested["config"]["digest"] == digest(config)
                and len(tested["layers"]) == len(layers)
                and all(old["digest"] in (digest(blob), diff)
                        for old, blob, diff in zip(tested["layers"], layers, ids)),
                "smoke identity mismatch")
    return row, config, layers


def receive(mode, binding_file, folder, identity):
    require(mode in ("verify", "import") and not os.environ.get("GITHUB_ACTIONS"),
            "receiver is host-only")
    binding, artifacts = checked_binding(binding_file.read_bytes())
    records, images = {}, {}
    for arch in ARCHES:
        encrypted = read_archive(folder / (arch + ".zip"), artifacts[arch]["sha256"])
        raw = age(encrypted, "-d", "-i", str(identity))
        row, config, layers = decode(raw, binding, arch)
        records[arch], images[arch] = row, (config, layers)
        del raw, encrypted
    index = index_bytes(records)
    if mode == "import":
        client = configured()
        client.check()
        for arch, (config, layers) in images.items():
            require(client.publish(config, layers) == manifest(config, layers),
                    "published manifest changed")
        require(client.join(records) == index, "published index changed")
    return dict(mode=mode, commit=binding["commit"], run_id=binding["run_id"],
                attempt=binding["attempt"], package=binding["package"], index=digest(index),
                images={arch: row["digest"] for arch, row in records.items()})


if __name__ == "__main__":
    os.umask(0o077)
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "seal":
            seal(sys.argv[2])
        else:
            parser = argparse.ArgumentParser()
            parser.add_argument("mode", choices=("verify", "import"))
            for name in ("binding", "dir", "identity"):
                parser.add_argument("--" + name, type=Path, required=True)
            args = parser.parse_args()
            sys.stdout.buffer.write(canonical(receive(args.mode, args.binding, args.dir, args.identity)))
    except Exception as exc:
        sys.exit("Native handoff stopped: " + type(exc).__name__)
