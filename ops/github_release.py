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
    REPOSITORY_ID,
    checksums,
    ASSETS,
    PLUGIN,
    MAX_ZIP,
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
        return self._fetch(release_id, draft=False)

    def _fetch(self, release_id, *, draft):
        require(type(release_id) is int and release_id > 0, "release number")
        release = self.api("releases/" + str(release_id))
        require(release["id"] == release_id, "wrong release id")
        tag = release["tag_name"]
        require(
            (draft or release.get("immutable") is True)
            and release["prerelease"] is False
            and release["draft"] is draft,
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
        meta, receipt = release_record(
            release, commit, raw, package, extra, draft=draft
        )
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

    def receipt_count(self, receipt):
        # The preparation and promotion sign the same bytes, using different
        # workflows. Count every page. Only a positive, complete listing plus
        # a verified preparation can establish that it is the sole signature.
        pages = parse_json(
            run(
                "gh",
                "api",
                "--hostname",
                "github.com",
                "--paginate",
                "--slurp",
                "repos/"
                + REPO
                + "/attestations/sha256:"
                + sha(receipt)
                + "?per_page=100",
            )
        )
        require(isinstance(pages, list) and pages, "missing attestation listing")
        count = 0
        for page in pages:
            entries = page.get("attestations") if isinstance(page, dict) else None
            require(
                isinstance(entries, list) and entries, "incomplete attestation listing"
            )
            for entry in entries:
                require(
                    isinstance(entry, dict)
                    and entry.get("repository_id") == REPOSITORY_ID
                    and (entry.get("bundle") or entry.get("bundle_url")),
                    "unidentified attestation",
                )
                count += 1
        return count

    def confirm_unpromoted(self, bundle):
        meta, _, _, receipt = bundle
        self.verify(*bundle, promoted=False)
        require(self.receipt_count(receipt) == 1, "promotion present or ambiguous")
        # Never retire an in-flight, successful, inaccessible or ambiguous run.
        runs = self.api(
            "actions/workflows/promote.yml/runs?event=release&per_page=100&head_sha="
            + meta["commit"]
        )
        rows = runs["workflow_runs"]
        require(
            type(runs["total_count"]) is int
            and runs["total_count"] == len(rows)
            and all(
                r["head_sha"] == meta["commit"]
                and r["event"] == "release"
                and r["status"] == "completed"
                and r["conclusion"] in ("failure", "cancelled", "skipped", "timed_out")
                for r in rows
            ),
            "promotion activity requires investigation",
        )
        # Read the exact prepared commit, never the moving main branch.
        policy = parse_json(
            run(
                "gh",
                "api",
                "--hostname",
                "github.com",
                "-H",
                "Accept: application/vnd.github.raw+json",
                "repos/"
                + REPO
                + "/contents/review/compatibility.json?ref="
                + meta["commit"],
            )
        )
        check_compatibility(policy, meta["version"], meta["previous"])
        require(self.receipt_count(receipt) == 1, "promotion changed during review")

    def pending(self, current, quarantine=(), skipped=None):
        # Pick the next stable version, never ignore a missing intermediate release.
        candidates = []
        skipped = skipped or {}
        seen_ids, seen_versions = set(), set()
        for page in range(1, 11):
            rows = self.api("releases?per_page=100&page=" + str(page))
            for row in rows:
                tag = row["tag_name"]
                if not row["draft"] and not row["prerelease"] and tag.startswith("v"):
                    try:
                        v = version(tag[1:])
                    except Refuse:
                        continue
                    rid = row["id"]
                    require(
                        type(rid) is int
                        and rid > 0
                        and rid not in seen_ids
                        and v not in seen_versions,
                        "ambiguous release queue",
                    )
                    seen_ids.add(rid)
                    seen_versions.add(v)
                    if str(rid) in skipped:
                        require(
                            skipped[str(rid)]["version"] == tag[1:],
                            "skipped tag changed",
                        )
                        continue
                    require(
                        not any(r["version"] == tag[1:] for r in skipped.values()),
                        "skipped release ID changed",
                    )
                    if v > version(current) and rid not in quarantine:
                        candidates.append((v, rid))
            if len(rows) < 100:
                break
        else:
            raise Refuse("pagination exceeds safety limit")
        return min(candidates)[1] if candidates else None


def production_receipt():
    from release_check import check_approved_run, OWNER_ID

    env = os.environ
    require(
        env.get("GITHUB_REPOSITORY") == REPO
        and env.get("GITHUB_REPOSITORY_ID")
        == env.get("EXPECTED_REPOSITORY_ID")
        == str(REPOSITORY_ID)
        and env.get("GITHUB_EVENT_NAME") == "release"
        and env.get("GITHUB_REF_PROTECTED") == "true"
        and env.get("GITHUB_ACTOR")
        == env.get("GITHUB_TRIGGERING_ACTOR")
        == REPO.split("/")[0],
        "wrong event, actor, or protection",
    )
    event = parse_json(Path(env["GITHUB_EVENT_PATH"]).read_bytes())
    release = event["release"]
    require(
        event["action"] == "published"
        and release["draft"] is False
        and release["prerelease"] is False
        and event["repository"]["full_name"] == REPO
        and event["repository"]["id"] == REPOSITORY_ID
        and event.get("sender", {}).get("id") == OWNER_ID
        and event["repository"].get("owner", {}).get("id") == OWNER_ID,
        "not an owner-published stable release",
    )
    gh = Github()
    args = gh.fetch(release["id"])
    meta = args[0]
    require(
        meta["commit"] == env["GITHUB_SHA"]
        and env["GITHUB_REF"] == "refs/tags/v" + meta["version"]
        and release["tag_name"] == "v" + meta["version"],
        "event/commit mismatch",
    )
    require(
        check_approved_run(lambda path: gh.api(path.lstrip("/")), meta["commit"]),
        "both trusted main CI jobs must have passed",
    )
    gh.verify(*args, promoted=False)
    count = gh.receipt_count(args[-1])
    if count > 1:
        # A rerun can accept an already verified promotion, never blindly sign again.
        gh.verify(*args)
        sign = False
    else:
        require(count == 1, "missing preparation proof")
        Path(env["RUNNER_TEMP"], "promotion.json").write_bytes(args[-1])
        sign = True
    with Path(env["GITHUB_OUTPUT"]).open("a") as stream:
        stream.write("sign=" + str(sign).lower() + "\n")


def check_compatibility(policy, v, previous):
    require(
        policy["previous"] == previous
        and policy["migration"] == "none"
        and policy["data"] == 1
        and policy["content"] == 1
        and policy["rules"] == 3
        and policy["protocol"] == "1.4"
        and isinstance(policy["sameContractClients"], list)
        and v in policy["sameContractClients"]
        and previous in policy["sameContractClients"]
        and version(previous) < version(v),
        "a reviewed protocol or data migration is required",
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
    check_compatibility(compatibility, v, previous)
    # This job never receives the private publisher's credential.
    from push_image import records
    from registry import digest, index_bytes

    root = Path(os.environ["RUNNER_TEMP"], "verified")
    native = records(root, commit)
    checked = (root / "index/oci.json").read_bytes()
    require(checked == index_bytes(native), "registry index mismatch")
    index = digest(checked)
    images = {}
    bom = {}
    for arch, row in native.items():
        require(row["package"] == sha(pkg), "build mismatch")
        images[arch] = row["digest"]
        filename = "sbom-" + arch + ".json"
        data = (root / arch / filename).read_bytes()
        (output / filename).write_bytes(data)
        bom[arch] = sha(data)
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
    # A metadata-only read cannot detect a wrong download or a concurrent swap.
    fetched = gh._fetch(rid, draft=True)
    require(fetched[-1] == record, "draft bytes or asset IDs changed")
    (target / "draft-assets.json").write_bytes(record)


def verify_candidate(release_id, expected_commit, *, draft):
    """Owner's read-only check before publication or after the second attestation."""
    require(re.fullmatch(COMMIT, expected_commit), "invalid reviewed commit")
    gh = Github()
    repo = gh.api("")
    require(
        repo["id"] == REPOSITORY_ID
        and repo["full_name"] == REPO
        and repo["visibility"] == "public",
        "unexpected repository",
    )
    args = gh._fetch(release_id, draft=draft)
    local = Path(__file__).resolve().parents[1] / "platform/package.json"
    require(
        args[0]["commit"] == expected_commit
        and args[0]["version"] == parse_json(local.read_bytes())["version"],
        "wrong candidate commit or version",
    )
    if draft:
        from release_check import authorized_environment

        require(
            authorized_environment(lambda path: gh.api(path.lstrip("/")), "production"),
            "automatic production environment not ready",
        )
    gh.verify(*args, promoted=not draft)
    return sha(args[-1])


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] in ("verify-draft", "verify-published"):
        receipt = verify_candidate(
            int(sys.argv[2]), sys.argv[3], draft=sys.argv[1] == "verify-draft"
        )
        print("Verified five assets and release evidence", receipt)
    elif len(sys.argv) == 2:
        {"draft": draft_receipt, "receipt": production_receipt, "assemble": assemble}[
            sys.argv[1]
        ]()
    else:
        sys.exit("expected an explicit release operation")
