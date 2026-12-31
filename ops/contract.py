"""Shared, fail-closed release contract. Never execute downloaded content."""

from __future__ import annotations
import hashlib
import io
import json
import re
import stat
import zipfile

REPO = "aaqinghui/siyuan-lantern"
PLUGIN = "siyuan-lantern"
AUTHOR = "aaqinghui"
MIT_SHA256 = "da094ce117315f12396e28e4eefd13509b1cea53c85df4c10340ce5edc87379e"
RUNTIME_REPO = "siyuan-lantern-runtime"
REPOSITORY_ID = 1518319622
PROMOTE_WORKFLOW_ID = 474570291
CONTRACT = "1.4-content1-rules3-birth-cells-checks-preview-edits-delete-witness-diff-guardrefs-selection"
CAPS = [
    "birth",
    "cells",
    "checks",
    "preview",
    "edits",
    "delete-witness",
    "diff",
    "guardrefs",
    "selection",
]
FILES = {
    "plugin.json",
    "README.md",
    "index.js",
    "index.css",
    "i18n/en.json",
    "i18n/zh-CN.json",
}
STORAGE = {
    "modes": ["enabled", "disabled"],
    "inspection": "original-volumes-v1",
    "data": 1,
    "content": 1,
    "rules": 3,
    "protocol": "1.4",
    "migration": "none",
}
MAX_ZIP = 64 << 20
MAX_EXPANDED = 16 << 20
SHA = r"[a-f0-9]{64}"
COMMIT = r"[a-f0-9]{40}"


class Refuse(Exception):
    """Only static reason strings, never response bodies or credentials."""


def require(ok, reason):
    if not ok:
        raise Refuse(reason)


def registry_repository(host):
    # The authority comes only from the protected environment or local config.
    # Never accept a registry URL, route, port, or credentials from a release.
    require(
        isinstance(host, str)
        and len(host) <= 253
        and re.fullmatch(
            r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host
        )
        and not any(
            host == name or host.endswith("." + name)
            for name in (
                "ghcr.io",
                "docker.io",
                "docker.com",
                "quay.io",
                "gcr.io",
                "localhost",
                "invalid",
                "local",
            )
        ),
        "a dedicated private HTTPS registry is required",
    )
    return host + "/" + RUNTIME_REPO


def parse_json(raw):
    def unique(pairs):
        out = {}
        for k, v in pairs:
            require(k not in out, "duplicate JSON key")
            out[k] = v
        return out

    return json.loads(raw, object_pairs_hook=unique)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode()


def version(v):
    require(
        isinstance(v, str)
        and re.fullmatch(r"(?:0|[1-9]\d{0,8})(?:\.(?:0|[1-9]\d{0,8})){2}", v, re.ASCII),
        "stable SemVer required",
    )
    return tuple(map(int, v.split(".")))


def check_zip(raw, v, expected):
    version(v)
    require(0 < len(raw) <= MAX_ZIP and sha(raw) == expected, "package size or digest")
    require(
        raw[:4] == b"PK\x03\x04"
        and raw[-22:-18] == b"PK\x05\x06"
        and raw[-2:] == b"\0\0",
        "zip framing",
    )
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        require(
            len(z.infolist()) == len(FILES) and set(z.namelist()) == FILES,
            "ZIP root or duplicate path",
        )
        require(
            sum(e.file_size for e in z.infolist()) <= MAX_EXPANDED,
            "expanded ZIP too large",
        )
        end = 0
        payload = {}
        for e in sorted(z.infolist(), key=lambda item: item.header_offset):
            require(
                e.orig_filename == e.filename
                and e.header_offset == end
                and stat.S_ISREG(e.external_attr >> 16)
                and not e.flag_bits & 9
                and 0 < e.file_size <= MAX_EXPANDED
                and not e.extra
                and not e.comment
                and e.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                "unsafe archive metadata",
            )
            start = end + 30
            end = (
                start
                + int.from_bytes(raw[start - 4 : start - 2], "little")
                + int.from_bytes(raw[start - 2 : start], "little")
                + e.compress_size
            )
            payload[e.filename] = z.read(e)
        require(end == z.start_dir and z.testzip() is None, "bad local ZIP records")
    m = parse_json(payload["plugin.json"])
    require(
        m["name"] == PLUGIN
        and m["author"] == AUTHOR
        and m["version"] == v
        and m["url"] == "https://github.com/" + REPO,
        "wrong package identity",
    )
    require(
        m["frontends"] == ["desktop"]
        and m["backends"] == ["darwin", "linux"]
        and m["minAppVersion"] == "3.8.12"
        and m["disabledInPublish"] is True
        and not m.get("kernels")
        and not m.get("publish")
        and m["readme"]["default"] == "README.md",
        "unexpected plugin capabilities",
    )
    notice = payload["README.md"].rsplit("\n\n## 许可\n\n".encode(), 1)
    require(
        len(notice) == 2 and sha(notice[1]) == MIT_SHA256,
        "missing or changed MIT notice",
    )
    for loc in ("en", "zh-CN"):
        require(
            set(parse_json(payload["i18n/" + loc + ".json"])) == {"publish"},
            "wrong locale",
        )
    js = payload["index.js"]
    require(
        set(re.findall(rb'require\(["\x27]([^"\x27]+)', js)) == {b"siyuan"}
        and b"X-Lantern-Contract" in js
        and b"sourceMappingURL" not in js,
        "unexpected plugin runtime",
    )
    return payload


ASSETS = {
    "release.json",
    "package.zip",
    "sbom-amd64.json",
    "sbom-arm64.json",
    "SHA256SUMS",
}


def checksums(blobs):
    require(set(blobs) == ASSETS - {"SHA256SUMS"}, "missing checksum inputs")
    return "".join(sha(blobs[n]) + "  " + n + "\n" for n in sorted(blobs)).encode()


def release_record(release, commit, manifest, package, supporting, *, draft=False):
    """Return the only bytes authorized by the protected release workflow."""
    tag = release["tag_name"]
    v = tag[1:]
    version(v)
    require(
        tag == "v" + v
        and release.get("prerelease") is False
        and release.get("draft") is draft,
        "unexpected release status",
    )
    if not draft:
        require(
            release.get("published_at") and release.get("immutable") is True,
            "mutable release",
        )
    else:
        require(not release.get("published_at"), "draft already published")
    require(
        re.fullmatch(COMMIT, commit)
        and type(release["id"]) is int
        and release["id"] > 0,
        "release identity",
    )
    receipt = {
        "repository": REPO,
        "release_id": release["id"],
        "tag": tag,
        "commit": commit,
        "assets": {},
    }
    require(
        set(supporting) == ASSETS - {"release.json", "package.zip"}
        and len(release["assets"]) == len(ASSETS),
        "unexpected asset set",
    )
    blobs = {"release.json": manifest, "package.zip": package, **supporting}
    require(
        len({a.get("id") for a in release["assets"]}) == len(ASSETS),
        "duplicate asset ID",
    )
    require(
        blobs["SHA256SUMS"]
        == checksums({k: v for k, v in blobs.items() if k != "SHA256SUMS"}),
        "noncanonical or incorrect checksum manifest",
    )
    for name, blob in sorted(blobs.items()):
        rows = [a for a in release["assets"] if a["name"] == name]
        require(len(rows) == 1, "duplicate or missing asset")
        a = rows[0]
        require(
            type(a["size"]) is int
            and a["state"] == "uploaded"
            and a["size"] == len(blob)
            and a["digest"] == "sha256:" + sha(blob)
            and type(a["id"]) is int
            and a["id"] > 0,
            "asset integrity",
        )
        receipt["assets"][name] = {
            "id": a["id"],
            "sha256": sha(blob),
            "size": len(blob),
        }
    meta = parse_json(manifest)
    require(
        set(meta) - {"storage"}
        == {
            "repository",
            "commit",
            "version",
            "plugin",
            "sha256",
            "images",
            "contract",
            "data",
            "index",
            "previous",
            "sbom",
        },
        "unknown release metadata",
    )
    require(
        meta["repository"] == REPO
        and meta["commit"] == commit
        and meta["version"] == v
        and meta["plugin"] == PLUGIN
        and meta["contract"] == CONTRACT
        and meta["data"] == 1,
        "incompatible release contract",
    )
    # Pre-policy manifests remain valid for legacy, backed installations only.
    if "storage" in meta:
        require(
            canonical(meta["storage"]) == canonical(STORAGE),
            "unsupported storage transition",
        )
    require(version(meta["previous"]) < version(v), "invalid predecessor")
    require(
        set(meta["images"]) == {"amd64", "arm64"}
        and set(meta["sbom"]) == set(meta["images"])
        and all(
            re.fullmatch("sha256:" + SHA, x)
            for x in [*meta["images"].values(), meta["index"]]
        )
        and all(re.fullmatch(SHA, x) for x in meta["sbom"].values()),
        "invalid image or SBOM",
    )
    for arch in ("amd64", "arm64"):
        data = blobs["sbom-" + arch + ".json"]
        require(
            sha(data) == meta["sbom"][arch] and parse_json(data)["arch"] == arch,
            "wrong bill of materials",
        )
    check_zip(package, v, meta["sha256"])
    return meta, canonical(receipt)
