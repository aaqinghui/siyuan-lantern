"""Read-only source, package, service and delivery gates. Use from any directory."""

from __future__ import annotations
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import (
    PLUGIN,
    AUTHOR,
    MIT_SHA256,
    REPO,
    SHA,
    Refuse,
    check_zip,
    parse_json,
    require,
    sha,
    version,
)

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "platform"
RULES = ROOT / "review/rights.json"
INDEX = ROOT / "review/files.json"
SKIP = {
    "platform/" + name
    for name in (
        "node_modules",
        "dist",
        "lantern",
        "package.zip",
        "test-results",
        "artifacts",
        "var",
    )
}
SCOPES = {
    "source",
    "plugin",
    "service",
    "image-amd64",
    "image-arm64",
    "store",
    "distribution",
}
SECRET = re.compile(
    rb"(?:-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[a-zA-Z0-9_]{25,}|AKIA[A-Z0-9]{16}|(?:api[_-]?key|authorization|cookie|password|recovery|secret)\s*[:=]\s*[\x22\x27]?[a-zA-Z0-9_-]{20,}|https?://[^/:\s]+:[^/@\s]+@|/(?:Users|home)/[^/\s]+/)",
    re.I,
)


def safe(name, data):
    require(
        len(data) < 2 << 20 and b"\0" not in data and not SECRET.search(data),
        "sensitive or non-source input: " + name,
    )
    data.decode("utf-8")
    require(
        name.isascii()
        and re.fullmatch(r"[a-zA-Z0-9_./-]+", name)
        and not set(Path(name).parts)
        & {
            ".git",
            "var",
            "trial-data",
            "backups",
            "guard",
            "node_modules",
            "dist",
            "artifacts",
            "claim",
            "test-results",
            "__pycache__",
        }
        and not re.search(
            r"(^|/)\.env|(\.pem|\.db.*|\.key|\.tar|\.gz|\.zip|\.log|\.lamp|\.sqlite|\.png|\.pyc|\.p12)$",
            name,
            re.I,
        ),
        "forbidden path: " + name,
    )


def discover(root=ROOT):
    records = {}
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in list(dirs) + files:
            path = Path(parent, name)
            key = path.relative_to(root).as_posix()
            require(not path.is_symlink(), "symlink in source tree")
            if key == ".git" or key in SKIP:
                if name in dirs:
                    dirs.remove(name)
                continue
            if name in dirs:
                continue
            require(path.is_file(), "non-regular worktree input")
            data = path.read_bytes()
            safe(key, data)
            if key not in ("review/files.json", "review/rights.json"):
                records[key] = sha(data)
    if (root / ".git").exists():
        tracked = (
            subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
            .decode()
            .rstrip("\0")
            .split("\0")
        )
        require(
            set(tracked) == set(records) | {"review/rights.json", "review/files.json"},
            "tracked files differ from reviewed tree",
        )
    return dict(sorted(records.items()))


def source():
    entries = parse_json(INDEX.read_bytes())
    current = discover()
    require(set(entries) == set(current), "unregistered source or missing entry")
    for path, digest in current.items():
        entry = entries[path]
        require(
            set(entry) == {"sha256", "origin"}
            and entry["sha256"] == digest
            and entry["origin"] in ("baseline", "modified", "new", "third-party"),
            "unreviewed content: " + path,
        )
    origin = parse_json((APP / "verification/origins.json").read_bytes())
    require(
        set(origin["files"]) == {p[9:] for p in current if p.startswith("platform/")},
        "platform provenance incomplete",
    )
    for name, row in origin["files"].items():
        require(
            row.get("record") or row.get("fromSnapshot"), "missing provenance: " + name
        )
        require(
            "lockedHash" not in row or row["lockedHash"] == current["platform/" + name],
            "third-party input changed",
        )
    pkg = parse_json((APP / "package.json").read_bytes())
    manifest = parse_json((APP / "plugin/plugin.json").read_bytes())
    lock = parse_json((APP / "package-lock.json").read_bytes())
    v = pkg["version"]
    version(v)
    require(
        origin["version"]
        == manifest["version"]
        == lock["version"]
        == lock["packages"][""]["version"]
        == v
        and manifest["name"] == pkg["name"] == lock["name"] == PLUGIN
        and manifest["url"] == "https://github.com/" + REPO
        and manifest["author"] == pkg["author"] == AUTHOR
        and pkg["license"] == lock["packages"][""]["license"] == "MIT",
        "manifest/version mismatch",
    )
    for key, entry in lock["packages"].items():
        if key:
            require(
                entry.get("license")
                and entry["resolved"].startswith("https://registry.npmjs.org/")
                and entry["integrity"].startswith("sha512-")
                and not key.endswith("/siyuan"),
                "npm dependency evidence",
            )
    return v, manifest


def approvals(scope, rules, digest, manifest, license_bytes):
    require(
        set(rules)
        == {
            "owner",
            "author",
            "license",
            "license_sha256",
            "contributions_sha256",
            "approvals",
        }
        and set(rules["approvals"]) == SCOPES,
        "approval schema",
    )
    if scope == "review":
        return
    require(
        all(
            isinstance(rules[k], str)
            and rules[k].strip()
            and not re.search("待|未确认|placeholder|example", rules[k], re.I)
            for k in ("owner", "author", "license")
        ),
        "rights holder, attribution or license pending",
    )
    require(
        rules["author"] == manifest["author"]
        and len(license_bytes) > 80
        and sha(license_bytes) == rules["license_sha256"]
        and re.fullmatch(SHA, rules.get("contributions_sha256") or ""),
        "unverified license or contribution chain",
    )
    needed = {scope}
    if scope.startswith("image-"):
        needed.add("service")
    if scope == "store":
        needed.add("plugin")
    if scope == "distribution":
        needed |= {"service", "image-amd64", "image-arm64", "plugin"}
    for key in sorted(needed):
        row = rules["approvals"][key]
        require(
            isinstance(row, dict)
            and set(row) == {"files_sha256", "evidence_sha256"}
            and row["files_sha256"] == digest
            and re.fullmatch(SHA, row["evidence_sha256"]),
            "pending scope: " + key,
        )


def outputs(scope, v, license_bytes):
    if scope in ("plugin", "store", "distribution", "review-build"):
        inputs = parse_json((APP / "artifacts/plugin-inputs.json").read_bytes())
        expected = sorted(
            f.relative_to(APP).as_posix()
            for f in (APP / "plugin/src").iterdir()
            if f.is_file() and f.name != "host.d.ts"
        )
        require(inputs == expected, "unexpected bundled plugin module graph")
        contents = check_zip(
            (APP / "package.zip").read_bytes(),
            v,
            sha((APP / "package.zip").read_bytes()),
        )
        for name, data in contents.items():
            safe("plugin/" + name, data)
            require(
                (APP / "dist/plugin" / name).read_bytes() == data, "unmapped ZIP entry"
            )
        if license_bytes:
            require(
                contents["README.md"].endswith(license_bytes),
                "missing project license in ZIP",
            )
        subprocess.run(["node", "tools/check.mjs"], check=True, cwd=APP)
    if scope in ("service", "distribution", "review-build") or scope.startswith(
        "image-"
    ):
        notices = (APP / "artifacts/NOTICE-ui.txt").read_bytes()
        require(
            notices == (APP / "dist/admin/NOTICE-ui.txt").read_bytes()
            and license_bytes in notices,
            "missing web license",
        )
        records = parse_json((APP / "artifacts/ui-modules.json").read_bytes())
        require(
            {x["name"] for x in records}
            == {
                "@vue/" + p
                for p in ("reactivity", "runtime-core", "runtime-dom", "shared")
            },
            "UI dependency changed",
        )
        for x in records:
            license_file = (APP / "node_modules" / x["name"] / "LICENSE").read_bytes()
            require(
                x["version"] == "3.5.48"
                and x["terms"] == "MIT"
                and sha(license_file) == x["sha256"]
                and license_file in notices,
                "UI license changed",
            )
        require((APP / "lantern").is_file(), "missing server")
        meta = subprocess.check_output(
            ["go", "version", "-m", "lantern"], cwd=APP, text=True
        )
        notice = (APP / "artifacts/NOTICE-go.txt").read_text()
        require(
            "local/lantern" in meta
            and "go1.27.4" in meta
            and "sqlite_fts5" in meta
            and "CGO_ENABLED=1" in meta
            and "The Go Authors" in notice
            and "SQLite" in notice
            and "IANA" in notice,
            "Go runtime or notice",
        )
        for name, ver in re.findall(r"^\s*dep\t(\S+)\t(\S+)", meta, re.M):
            require("===== " + name + " " + ver + " " in notice, "missing Go notice")
    for arch in ("amd64", "arm64"):
        if scope in ("image-" + arch, "distribution"):
            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "tools/runtime_image.py",
                    "verify",
                    arch,
                    "artifacts/lantern-" + arch + ".tar",
                ],
                check=True,
                cwd=APP,
            )


def check_authority(scope, rules, terms):
    # Public scope statements are checked verbatim. Their hashes do not assert
    # authorship of third-party files or replace review of future contributions.
    require((APP / "LICENSE").read_bytes() == terms, "platform license drift")
    declaration = (ROOT / "review/OWNERSHIP.md").read_bytes()
    channels = (ROOT / "review/channels.json").read_bytes()
    allowed = {
        "source": "public-source",
        "plugin": "public-github-release-package.zip",
        "store": "private-store-same-package.zip",
        "service": "self-hosted-service",
        "image-arm64": "private-linux-arm64",
        "image-amd64": "private-linux-amd64",
        "distribution": None,
    }
    require(
        parse_json(channels) == allowed
        and rules["owner"] == rules["author"] == AUTHOR
        and rules["license"] == "MIT"
        and sha(terms) == rules["license_sha256"] == MIT_SHA256
        and rules["contributions_sha256"] == sha(declaration),
        "unverified project scope or license",
    )
    for name, record in rules["approvals"].items():
        if record is not None:
            require(
                allowed.get(name) and record["evidence_sha256"] == sha(channels),
                "unapproved channel or evidence",
            )
    if scope in SCOPES:
        require(
            allowed.get(scope),
            "public distribution of service bundles or images is outside this release",
        )


def gate(scope):
    v, manifest = source()
    rules = parse_json(RULES.read_bytes())
    terms = (ROOT / "LICENSE").read_bytes() if (ROOT / "LICENSE").is_file() else b""
    # A local review validates the actual bytes but confers no rights.
    check_authority(scope, rules, terms)
    outputs(scope, v, terms)
    approvals(
        "review" if scope == "review-build" else scope,
        rules,
        sha(INDEX.read_bytes()),
        manifest,
        terms,
    )
    print("Validated", v, scope, "inventory", sha(INDEX.read_bytes()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("scope", choices=sorted(SCOPES | {"review", "review-build"}))
    try:
        gate(parser.parse_args().scope)
    except Refuse as err:
        sys.exit("Blocked: " + str(err))
