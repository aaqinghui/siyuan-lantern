"""Only fetch from the configured repository. No downloaded scripts or latest URLs."""

from __future__ import annotations
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import (
    REPO,
    checksums,
    ASSETS,
    REGISTRY,
    PLUGIN,
    MAX_ZIP,
    SHA,
    COMMIT,
    Refuse,
    canonical,
    parse_json,
    require,
    release_record,
    sha,
    version,
)


def run(*args, cwd=None):
    # Do not return arbitrary tool diagnostics, credentials, HTTP URLs or response bodies.
    p = subprocess.run(
        args,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=180,
        env={**os.environ, "GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1"},
    )
    require(p.returncode == 0, "release provider rejected request")
    return p.stdout


class Github:
    def api(self, path):
        return parse_json(
            run(
                "gh",
                "api",
                "--hostname",
                "github.com",
                ("repos/" + REPO + "/" + path).rstrip("/"),
            )
        )

    def resolve(self, tag):
        version(tag[1:])
        require(tag.startswith("v"), "unexpected tag")
        obj = self.api("git/ref/tags/" + tag)["object"]
        if obj["type"] == "tag":
            require(re.fullmatch(COMMIT, obj["sha"]), "invalid tag object")
            obj = self.api("git/tags/" + obj["sha"])["object"]
        require(
            obj["type"] == "commit" and re.fullmatch(COMMIT, obj["sha"]),
            "tag not a commit",
        )
        return obj["sha"]

    def fetch(self, release_id):
        require(type(release_id) is int and release_id > 0, "release number")
        release = self.api("releases/" + str(release_id))
        require(release["id"] == release_id, "wrong release id")
        tag = release["tag_name"]
        require(
            release.get("immutable") is True
            and not release["prerelease"]
            and not release["draft"],
            "unapproved release state",
        )
        commit = self.resolve(tag)

        def asset(name, limit):
            rows = [r for r in release["assets"] if r["name"] == name]
            require(
                len(rows) == 1
                and 0 < rows[0]["size"] <= limit
                and type(rows[0]["id"]) is int
                and rows[0]["id"] > 0,
                "unexpected release asset",
            )
            result = run(
                "gh",
                "api",
                "--hostname",
                "github.com",
                "-H",
                "Accept: application/octet-stream",
                "repos/" + REPO + "/releases/assets/" + str(rows[0]["id"]),
            )
            require(
                rows[0]["state"] == "uploaded"
                and len(result) == rows[0]["size"]
                and "sha256:" + sha(result) == rows[0]["digest"],
                "downloaded release asset changed",
            )
            return result

        raw = asset("release.json", 65536)
        package = asset("package.zip", MAX_ZIP)
        extra = {
            name: asset(name, 1 << 20)
            for name in ASSETS - {"release.json", "package.zip"}
        }
        meta, receipt = release_record(release, commit, raw, package, extra)
        return meta, raw, package, receipt

    def verify(self, meta, raw, package, receipt, promoted=True):
        with tempfile.TemporaryDirectory() as d:
            for name, data, workflow in (
                ("release.json", raw, "prepare"),
                ("package.zip", package, "prepare"),
                ("draft-assets.json", receipt, "prepare"),
                ("promotion.json", receipt, "promote"),
            ):
                if workflow == "promote" and not promoted:
                    continue
                f = Path(d, name)
                f.write_bytes(data)
                run(
                    "gh",
                    "attestation",
                    "verify",
                    str(f),
                    "--repo",
                    REPO,
                    "--signer-workflow",
                    REPO + "/.github/workflows/" + workflow + ".yml",
                    "--source-ref",
                    "refs/tags/v" + meta["version"],
                    "--source-digest",
                    meta["commit"],
                    "--deny-self-hosted-runners",
                )

    def pending(self, current, quarantine=()):
        # Pick the next stable version, never ignore a missing intermediate release.
        candidates = []
        for page in range(1, 11):
            rows = self.api("releases?per_page=100&page=" + str(page))
            for row in rows:
                tag = row["tag_name"]
                if not row["draft"] and not row["prerelease"] and tag.startswith("v"):
                    try:
                        v = version(tag[1:])
                    except Refuse:
                        continue
                    if v > version(current) and row["id"] not in quarantine:
                        candidates.append((v, row["id"]))
            if len(rows) < 100:
                break
        else:
            raise Refuse("pagination exceeds safety limit")
        return min(candidates)[1] if candidates else None


def production_receipt():
    require(
        os.environ.get("GITHUB_REPOSITORY") == REPO
        and os.environ.get("GITHUB_EVENT_NAME") == "release",
        "wrong event",
    )
    event = parse_json(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    release = event["release"]
    require(
        event["action"] in ("published", "released")
        and release["draft"] is False
        and release["prerelease"] is False
        and event["repository"]["full_name"] == REPO
        and event["repository"]["id"] == int(os.environ["EXPECTED_REPOSITORY_ID"]),
        "not a stable release event",
    )
    gh = Github()
    args = gh.fetch(release["id"])
    meta = args[0]
    require(
        meta["commit"] == os.environ["GITHUB_SHA"]
        and os.environ["GITHUB_REF"] == "refs/tags/v" + meta["version"]
        and release["tag_name"] == "v" + meta["version"],
        "event/commit mismatch",
    )
    gh.verify(*args, promoted=False)
    Path(os.environ["RUNNER_TEMP"], "promotion.json").write_bytes(args[-1])


def private_package():
    # The package must first be provisioned privately and grant this repository write access.
    row = parse_json(
        run(
            "gh",
            "api",
            "--hostname",
            "github.com",
            "users/aaqinghui/packages/container/siyuan-lantern-runtime",
        )
    )
    require(
        row["name"] == "siyuan-lantern-runtime"
        and row["visibility"] == "private"
        and row["owner"]["login"] == "aaqinghui",
        "private registry access not confirmed",
    )


def assemble():
    output = Path(os.environ["RUNNER_TEMP"], "release")
    output.mkdir()
    pkg = Path("platform/package.zip").read_bytes()
    v = parse_json(Path("platform/package.json").read_bytes())["version"]
    version(v)
    require(
        os.environ["GITHUB_REF"] == "refs/tags/v" + v
        and os.environ["GITHUB_REPOSITORY"] == REPO,
        "wrong release ref",
    )
    commit = os.environ["GITHUB_SHA"]
    require(re.fullmatch(COMMIT, commit), "invalid commit")
    compatibility = parse_json(Path("review/compatibility.json").read_bytes())
    previous = compatibility["previous"]
    require(
        compatibility["migration"] == "none"
        and compatibility["data"] == 1
        and compatibility["content"] == 1
        and compatibility["rules"] == 3
        and compatibility["protocol"] == "1.4"
        and v in compatibility["sameContractClients"]
        and previous in compatibility["sameContractClients"],
        "a reviewed protocol or data migration is required",
    )
    require(version(previous) < version(v), "predecessor must be older")
    images = {}
    bom = {}
    for arch in ("amd64", "arm64"):
        src = Path(os.environ["RUNNER_TEMP"], "verified", arch)
        record = parse_json((src / "image.json").read_bytes())
        require(
            record["arch"] == arch
            and record["commit"] == commit
            and record["package"] == sha(pkg)
            and re.fullmatch("sha256:" + SHA, record["digest"]),
            "build mismatch",
        )
        images[arch] = record["digest"]
        filename = "sbom-" + arch + ".json"
        data = (src / filename).read_bytes()
        require(
            parse_json(data)["arch"] == arch and sha(data) == record["sbom"],
            "SBOM mismatch",
        )
        (output / filename).write_bytes(data)
        bom[arch] = sha(data)
    private_package()
    ref = REGISTRY + ":reviewed-" + commit
    run(
        "docker",
        "buildx",
        "imagetools",
        "create",
        "-t",
        ref,
        *[REGISTRY + "@" + digest for digest in images.values()],
    )
    index = run(
        "docker",
        "buildx",
        "imagetools",
        "inspect",
        ref,
        "--format",
        "{{json .Manifest}}",
    )
    index = parse_json(index)["digest"]
    require(re.fullmatch("sha256:" + SHA, index), "invalid index")
    by_digest = parse_json(
        run(
            "docker", "buildx", "imagetools", "inspect", REGISTRY + "@" + index, "--raw"
        )
    )
    rows = by_digest["manifests"]
    require(
        len(rows) == 2
        and {
            r["platform"]["architecture"]: r["digest"]
            for r in rows
            if r["platform"]["os"] == "linux"
        }
        == images,
        "registry index mismatch",
    )
    from contract import CONTRACT

    meta = dict(
        repository=REPO,
        commit=commit,
        version=v,
        plugin=PLUGIN,
        sha256=sha(pkg),
        images=images,
        contract=CONTRACT,
        data=1,
        index=index,
        previous=previous,
        sbom=bom,
    )
    (output / "release.json").write_bytes(canonical(meta))
    (output / "package.zip").write_bytes(pkg)
    (output / "SHA256SUMS").write_bytes(
        checksums({p.name: p.read_bytes() for p in output.iterdir()})
    )


def draft_receipt():
    tag = os.environ["GITHUB_REF_NAME"]
    require(
        os.environ["GITHUB_REPOSITORY"] == REPO
        and os.environ["GITHUB_REF"] == "refs/tags/" + tag,
        "wrong draft repository",
    )
    gh = Github()
    commit = gh.resolve(tag)
    require(commit == os.environ["GITHUB_SHA"], "tag moved")
    rid = int(
        run(
            "gh",
            "release",
            "view",
            tag,
            "--repo",
            REPO,
            "--json",
            "databaseId",
            "--jq",
            ".databaseId",
        )
    )
    remote = gh.api("releases/" + str(rid))
    require(remote["id"] == rid and remote["tag_name"] == tag, "wrong draft")
    target = Path(os.environ["RUNNER_TEMP"])
    files = {name: (target / "release" / name).read_bytes() for name in ASSETS}
    _, record = release_record(
        remote,
        commit,
        files.pop("release.json"),
        files.pop("package.zip"),
        files,
        draft=True,
    )
    (target / "draft-assets.json").write_bytes(record)


if __name__ == "__main__":
    {
        "draft": draft_receipt,
        "receipt": production_receipt,
        "assemble": assemble,
        "private": private_package,
    }[sys.argv[1]]()
