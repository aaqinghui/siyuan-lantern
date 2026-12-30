"""Read-only operator check for the documented single-owner release profile."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import COMMIT, REPO, REPOSITORY_ID, Refuse, parse_json, require, version
from gate import ROOT, discover, source

OWNER_ID = 152708106
CONTEXTS = {"verify (amd64, ubuntu-24.04)", "verify (arm64, ubuntu-24.04-arm)"}
ENVIRONMENTS = ("private-package", "release-draft", "production")


def get(path):
    # Read-only settings and metadata, no secret values or registry requests.
    p = subprocess.run(
        [
            "gh",
            "api",
            "--hostname",
            "github.com",
            "--method",
            "GET",
            "-H",
            "X-GitHub-Api-Version: 2026-03-10",
            "repos/" + REPO + path,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=25,
    )
    require(p.returncode == 0, "setting absent or inaccessible")
    return parse_json(p.stdout)


def source_match(api, commit):
    v, _ = source()
    version(v)
    names = set(discover()) | {"review/files.json", "review/rights.json"}
    t = api("/git/trees/" + commit + "?recursive=1")
    rows = [r for r in t["tree"] if r["type"] != "tree"]
    if t["truncated"] or len(rows) != len(names) or {r["path"] for r in rows} != names:
        return False
    for row in rows:
        raw = (ROOT / row["path"]).read_bytes()
        # SHA-1 here is only Git's object naming convention.
        git_blob = b"blob " + str(len(raw)).encode() + b"\0" + raw
        if (
            row["type"] != "blob"
            or row["mode"] != "100644"
            or row["sha"] != hashlib.sha1(git_blob, usedforsecurity=False).hexdigest()
        ):
            return False
    return True


def environment_ok(view, policy, *, automatic=False, secret_count=None):
    protection = view["protection_rules"]
    if automatic:
        # The tag policy is the only gate in the credential-free production
        # environment. Approval stays on the private build and public draft.
        if (
            type(secret_count) is not int
            or secret_count != 0
            or any(rule["type"] != "branch_policy" for rule in protection)
        ):
            return False
    else:
        rules = [r for r in protection if r["type"] == "required_reviewers"]
        if len(rules) != 1 or rules[0].get("prevent_self_review") is not False:
            return False
        people = rules[0]["reviewers"]
        if not (
            len(people) == 1
            and people[0]["type"] == "User"
            and people[0]["reviewer"]["id"] == OWNER_ID
        ):
            return False
    policies = policy["branch_policies"]
    return (
        view["deployment_branch_policy"]
        == {
            "protected_branches": False,
            "custom_branch_policies": True,
        }
        and policy["total_count"] == len(policies) == 1
        and policies[0].get("type") == "tag"
        and policies[0]["name"] == "v*"
        and view.get("can_admins_bypass") is not True
    )


def authorized_environment(api, name):
    path = "/environments/" + name
    view = api(path)
    policy = api(path + "/deployment-branch-policies")
    if name == "production":
        # This API returns metadata only. Do not request, print or store secret values.
        count = api(path + "/secrets?per_page=1")["total_count"]
        return environment_ok(view, policy, automatic=True, secret_count=count)
    return environment_ok(view, policy)


def rules_ok(rulesets):
    # Deliberately recognize just the documented profile. An unrecognized,
    # inherited or partially visible policy needs independent inspection.
    required = {"main", "create", "lock"}
    found = set()
    for row in rulesets:
        if row["enforcement"] != "active" or row["target"] not in ("branch", "tag"):
            continue
        condition = row["conditions"]["ref_name"]
        refs = condition["include"]
        if condition["exclude"] or len(refs) != 1:
            return False
        bypass = row["bypass_actors"]
        rules = {r["type"]: r.get("parameters", {}) for r in row["rules"]}
        if row["target"] == "branch":
            if (
                refs[0] not in ("refs/heads/main", "~DEFAULT_BRANCH")
                or bypass
                or set(rules)
                != {
                    "pull_request",
                    "required_status_checks",
                    "deletion",
                    "non_fast_forward",
                }
            ):
                return False
            pr = rules["pull_request"]
            checks = rules["required_status_checks"]
            if (
                pr["required_approving_review_count"] != 0
                or pr["require_code_owner_review"]
                or pr["require_last_push_approval"]
                or pr.get("required_reviewers")
                or pr.get("required_review_thread_resolution") is not True
                or not checks["strict_required_status_checks_policy"]
                or {
                    (r["context"], r["integration_id"])
                    for r in checks["required_status_checks"]
                }
                != {(name, 15368) for name in CONTEXTS}
            ):
                return False
            found.add("main")
        elif refs != ["refs/tags/v*"]:
            return False
        elif set(rules) == {"creation"}:
            if not (
                len(bypass) == 1
                and bypass[0]["actor_type"] == "User"
                and bypass[0]["actor_id"] == OWNER_ID
                and bypass[0]["bypass_mode"] == "always"
            ):
                return False
            found.add("create")
        elif set(rules) == {"update", "deletion"} and not bypass:
            found.add("lock")
        else:
            return False
    return found == required


def check_approved_run(api, commit):
    runs = api(
        "/actions/workflows/check.yml/runs?branch=main&event=push&head_sha=" + commit
    )
    latest = max(runs["workflow_runs"], key=lambda r: r["run_number"])
    if not (
        latest["head_sha"] == commit
        and latest["head_branch"] == "main"
        and latest["path"] == ".github/workflows/check.yml"
        and latest["event"] == "push"
        and latest["conclusion"] == "success"
        and type(latest["id"]) is int
    ):
        return False
    jobs = api("/actions/runs/" + str(latest["id"]) + "/jobs")["jobs"]
    if len(jobs) != 2 or {row["name"] for row in jobs} != CONTEXTS:
        return False
    for row in jobs:
        arch = "amd64" if "amd64" in row["name"] else "arm64"
        runner = "ubuntu-24.04" if arch == "amd64" else "ubuntu-24.04-arm"
        if (
            row["head_sha"] != commit
            or row["conclusion"] != "success"
            or row["labels"] != [runner]
        ):
            return False
        for name in ("Run bash ops/check.sh", f'Run bash ops/native.sh "{arch}"'):
            if [
                step["conclusion"] for step in row["steps"] if step["name"] == name
            ] != ["success"]:
                return False
    return True


def check(commit, api=get):
    require(re.fullmatch(COMMIT, commit), "expected full reviewed commit")
    results = {}

    def inspect(name, fn):
        try:
            results[name] = "pass" if fn() else "blocked"
        except (
            KeyError,
            TypeError,
            IndexError,
            ValueError,
            OSError,
            Refuse,
            subprocess.SubprocessError,
        ):
            results[name] = "unverified"

    def repository():
        r = api("")
        return (
            r["full_name"] == REPO
            and r["id"] == REPOSITORY_ID
            and r["owner"]["id"] == OWNER_ID
            and r["owner"]["type"] == "User"
            and r["visibility"] == "public"
            and r["default_branch"] == "main"
            and r["permissions"]["admin"]
            and not r["archived"]
            and not r["disabled"]
        )

    def rules():
        rows = api("/rulesets?includes_parents=true&per_page=100")
        if len(rows) >= 100 or not all(type(r["id"]) is int for r in rows):
            return False
        return rules_ok([api("/rulesets/" + str(r["id"])) for r in rows])

    def workflows():
        flags = api("/actions/permissions")
        entries = api("/actions/workflows")
        return (
            flags["enabled"]
            and flags["allowed_actions"] in ("all", "selected")
            and (
                flags["allowed_actions"] == "all"
                or api("/actions/permissions/selected-actions")["github_owned_allowed"]
            )
            and api("/actions/permissions/workflow")["default_workflow_permissions"]
            == "read"
            and {r["path"] for r in entries["workflows"] if r["state"] == "active"}
            >= {
                ".github/workflows/" + n + ".yml"
                for n in ("check", "prepare", "promote")
            }
        )

    def unused_tag():
        tag = "v" + version_name()
        refs = api("/git/matching-refs/tags/" + tag)
        return not any(r["ref"] == "refs/tags/" + tag for r in refs)

    def version_name():
        v = parse_json((ROOT / "platform/package.json").read_bytes())["version"]
        version(v)
        return v

    inspect("repository", repository)
    inspect("main_head", lambda: api("/branches/main")["commit"]["sha"] == commit)
    inspect("reviewed_tree", lambda: source_match(api, commit))
    inspect("main_ci", lambda: check_approved_run(api, commit))
    inspect("workflows", workflows)
    inspect("rulesets", rules)
    inspect("immutable_releases", lambda: api("/immutable-releases")["enabled"] is True)
    inspect("version_tag_unused", unused_tag)
    for env in ENVIRONMENTS:
        inspect(env, lambda name=env: authorized_environment(api, name))
    inspect(
        "release_switch",
        lambda: (
            api("/actions/variables/LANTERN_REPOSITORY_ID")["value"]
            == str(REPOSITORY_ID)
        ),
    )
    return results


if __name__ == "__main__":
    if len(sys.argv) != 2 or not re.fullmatch(COMMIT, sys.argv[1]):
        sys.exit("usage: release_check.py REVIEWED_MAIN_SHA")
    result = check(sys.argv[1])
    print(json.dumps(result, indent=2))
    sys.exit(0 if all(v == "pass" for v in result.values()) else 1)
