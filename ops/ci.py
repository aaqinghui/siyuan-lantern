"""Read only GitHub's own run/job metadata. Never import a PR artifact."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import COMMIT, REPOSITORY_ID, Refuse, require

CHECK_ID = 474570289
OWNER_ID = 152708106
HOSTS = {"amd64": "ubuntu-24.04", "arm64": "ubuntu-24.04-arm"}
CONTEXTS = {f"verify ({arch}, {host})" for arch, host in HOSTS.items()}
MAIN = "/actions/workflows/check.yml/runs?branch=main&event=push&head_sha="
PR = "/actions/workflows/check.yml/runs?event=pull_request&head_sha="


# Only the immediate predecessor in an authenticated event may use the old jobs.
PREVIOUS_053 = "39f569ab3ba1110aa7a1c2af8bb5c30b74007768"
RUN_053 = 52940749851
TREE_053 = "a4225f8d7e5c89b12c62a067f6e0b4843c658e30"


def evidence(api, commit, base=None, *, predecessor=None):
    """Require one complete latest attempt. A failed newer run supersedes success."""
    require(re.fullmatch(COMMIT, commit), "invalid commit")
    result = api((PR if base else MAIN) + commit)
    rows = result["workflow_runs"]
    require(rows and len(rows) == result["total_count"], "incomplete run list")
    run = max(rows, key=lambda item: item["run_number"])
    require(
        run["workflow_id"] == CHECK_ID
        and run["path"] == ".github/workflows/check.yml"
        and run["repository"]["id"] == run["head_repository"]["id"] == REPOSITORY_ID
        and run["actor"]["id"] == run["triggering_actor"]["id"] == OWNER_ID
        and run["head_sha"] == commit
        and run["event"] == ("pull_request" if base else "push")
        and run["status"] == "completed" and run["conclusion"] == "success"
        and type(run["id"]) is int and run["id"] > 0
        and type(run["run_attempt"]) is int and run["run_attempt"] > 0,
        "untrusted or unfinished CI run",
    )
    if base:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(
            run["created_at"].replace("Z", "+00:00")
        )
        require(
            run["display_title"] == "CI main " + base
            and timedelta() <= age <= timedelta(days=7),
            "different or expired PR base",
        )
    else:
        require(run["head_branch"] == "main", "wrong push branch")

    response = api(f"/actions/runs/{run['id']}/jobs")
    jobs = response["jobs"]
    require(len(jobs) == response["total_count"], "incomplete job listing")
    active = {job["name"]: job for job in jobs if job["conclusion"] != "skipped"}
    require(
        len(active) == sum(j["conclusion"] != "skipped" for j in jobs),
        "duplicate CI job",
    )
    for job in active.values():
        require(
            job["run_id"] == run["id"] and job["run_attempt"] == run["run_attempt"]
            and job["head_sha"] == commit and job["status"] == "completed"
            and job["conclusion"] == "success",
            "stale or unsuccessful CI job",
        )

    def passed(name, host, step):
        job = active.get(name)
        require(
            job and job["labels"] == [host]
            and [s["conclusion"] for s in job["steps"] if s["name"] == step]
            == ["success"],
            "required CI job or step did not pass",
        )

    if predecessor == "0.5.3":
        require(
            base is None and commit == PREVIOUS_053 and run["id"] == RUN_053
            and run["head_commit"]["id"] == commit
            and run["head_commit"]["tree_id"] == TREE_053
            and len(jobs) == 2 and set(active) == CONTEXTS,
            "unrecognized v0.5.3 predecessor",
        )
        for arch, host in HOSTS.items():
            name = f"verify ({arch}, {host})"
            commands = ["Run bash ops/check.sh", f'Run bash ops/native.sh "{arch}"']
            for command in commands:
                passed(name, host, command)
            steps = active[name]["steps"]
            require(
                all(s["conclusion"] == "success" for s in steps)
                and [s["name"] for s in steps if s["name"].startswith("Run bash ")] == commands,
                "unexpected predecessor checks",
            )
        return run

    expected = set(CONTEXTS)
    for arch, host in HOSTS.items():
        passed(f"verify ({arch}, {host})", host, "Require verified tree")
    reuse = False
    if not base:
        expected.add("evidence")
        passed("evidence", HOSTS["amd64"], "Verify merge parents and reviewed PR")
        proof = [s["conclusion"] for s in active["evidence"]["steps"]
                 if s["name"] == "Record same tree"]
        require(proof in (["success"], ["skipped"]), "ambiguous reuse decision")
        reuse = proof == ["success"]
    if not reuse:
        expected.add("test common")
        passed("test common", HOSTS["amd64"], "Common suite")
        if base:
            passed("test common", HOSTS["amd64"], "Confirm tested PR tree")
        for arch, host in HOSTS.items():
            expected.add("test " + arch)
            passed("test " + arch, host, "Native image and smoke")
        for kind, host in {"common": HOSTS["amd64"], **HOSTS}.items():
            passed("test " + kind, host, "Verify checkout and execution inputs")
    require(set(active) == expected, "unexpected CI jobs")
    return run


def git(*args):
    return subprocess.check_output(["git", *args], text=True, timeout=15).strip()


def matching_pr(api, commit):
    # An up-to-date PR is a fast-forward from the exact base. Its GitHub test
    # merge, the reviewed head and the final two-parent merge have one tree.
    require(git("rev-parse", "HEAD") == commit, "wrong checkout")
    parents = git("show", "-s", "--format=%P", "HEAD").split()
    if len(parents) != 2:
        return False
    base, head = parents
    if (
        git("merge-base", base, head) != base
        or git("rev-parse", "HEAD^{tree}") != git("rev-parse", head + "^{tree}")
    ):
        return False
    run = evidence(api, head, base)
    print(f"Matched PR run {run['id']} attempt {run['run_attempt']} to {commit}")
    return True


def check_approved_run(api, commit):
    try:
        evidence(api, commit)
        return True
    except Refuse:
        return False


if __name__ == "__main__":
    from release_check import get

    commit = os.environ["GITHUB_SHA"]
    # The exact checkout binds permissions, toolchain declarations and all dependency locks.
    from gate import source
    from protection_plan import CHECK_SHA, TOOLS_SHA
    from contract import sha
    require(git("rev-parse", "HEAD") == commit and not git("status", "--porcelain")
            and sha(Path(".github/workflows/check.yml").read_bytes()) == CHECK_SHA
            and sha(Path(".github/actions/dependencies/action.yml").read_bytes()) == TOOLS_SHA,
            "unreviewed CI configuration")
    source()
    if sys.argv[1:] == ["merge"]:
        try:
            reuse = matching_pr(get, commit)
        except (Refuse, KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError):
            reuse = False
        if not reuse:
            print("No complete trusted match. Running one common and two native jobs.")
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            print("reuse=" + str(reuse).lower(), file=out)
    elif sys.argv[1:] == ["main"]:
        evidence(get, commit)
    else:
        sys.exit("expected merge or main")
