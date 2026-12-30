"""Read-only, initial protection plan for an explicitly reviewed main SHA."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import (
    COMMIT,
    PROMOTE_WORKFLOW_ID,
    REPO,
    REPOSITORY_ID,
    Refuse,
    parse_json,
    require,
    sha,
)
from release_check import (
    CONTEXTS,
    ENVIRONMENTS,
    OWNER_ID,
    ROOT,
    check_approved_run,
    environment_ok,
    get,
    rules_ok,
)

ACTIONS_APP = 15368
CHECK_ID = 474570289
CHECK_SHA = "5937c634e27d80daca395c322755b73c6d295f42ec162f8a6ba5136b1b528fc2"


def check_sources(api, commit):
    # Link the required names to this exact push run, job, check suite and app.
    fetched = {}

    def lookup(path):
        if path not in fetched:
            fetched[path] = api(path)
        return fetched[path]

    require(check_approved_run(lookup, commit), "both native main checks must pass")
    path = "/actions/workflows/check.yml/runs?branch=main&event=push&head_sha=" + commit
    run = max(lookup(path)["workflow_runs"], key=lambda x: x["run_number"])
    require(
        run["workflow_id"] == CHECK_ID
        and run["status"] == "completed"
        and run["repository"]["id"] == REPOSITORY_ID,
        "unexpected workflow identity",
    )
    jobs = lookup("/actions/runs/" + str(run["id"]) + "/jobs")["jobs"]
    response = api("/commits/" + commit + "/check-runs?filter=latest&per_page=100")
    checks = response["check_runs"]
    require(len(checks) == response["total_count"], "incomplete check-run listing")
    legacy = api("/commits/" + commit + "/status?per_page=100")
    require(
        legacy["sha"] == commit
        and legacy["total_count"] == len(legacy["statuses"])
        and not any(item["context"] in CONTEXTS for item in legacy["statuses"]),
        "ambiguous legacy status context",
    )
    observed = []
    for job in sorted(jobs, key=lambda x: x["name"]):
        rows = [r for r in checks if r["name"] == job["name"]]
        require(len(rows) == 1, "absent or duplicate check name")
        check = rows[0]
        require(
            check["head_sha"] == commit
            and check["app"]["id"] == ACTIONS_APP
            and check["app"]["slug"] == "github-actions"
            and check["status"] == "completed"
            and check["conclusion"] == "success"
            and check["check_suite"]["id"] == run["check_suite_id"]
            and check["url"] == job["check_run_url"]
            and check["details_url"] == job["html_url"]
            and job["run_id"] == run["id"]
            and job["run_attempt"] == run["run_attempt"],
            "check does not belong to the verified Actions job",
        )
        observed.append(
            {
                "context": job["name"],
                "integration_id": check["app"]["id"],
                "app": check["app"]["slug"],
                "job": job["id"],
                "check": check["id"],
                "job_url": job["html_url"],
                "conclusion": job["conclusion"],
            }
        )
    return {
        "workflow_id": CHECK_ID,
        "run": run["id"],
        "attempt": run["run_attempt"],
        "suite": run["check_suite_id"],
        "contexts": observed,
    }


def checked_file(api, commit, name):
    row = api("/contents/" + name + "?ref=" + commit)
    require(
        row["type"] == "file" and row["encoding"] == "base64" and row["path"] == name,
        "expected a regular configuration file",
    )
    data = base64.b64decode("".join(row["content"].split()), validate=True)
    require(data == (ROOT / name).read_bytes(), "reviewed settings differ from main")
    return data


def initial_plan(commit, api=get):
    """Produce data, never mutation commands. Refuse to overlay existing policy."""
    require(re.fullmatch(COMMIT, commit), "expected full main SHA")
    info = api("")
    require(
        info["full_name"] == REPO
        and info["id"] == REPOSITORY_ID
        and info["owner"]["id"] == OWNER_ID
        and info["owner"]["type"] == "User"
        and info["default_branch"] == "main"
        and info["visibility"] == "public"
        and not info["archived"]
        and not info["disabled"]
        and info["permissions"]["admin"],
        "wrong repository or incomplete administrator view",
    )
    main = api("/branches/main")
    require(main["commit"]["sha"] == commit, "main changed")
    methods = [
        k
        for k in ("merge_commit", "squash_merge", "rebase_merge")
        if info["allow_" + k]
    ]
    require(methods, "no PR merge method enabled")
    require(
        sha(checked_file(api, commit, ".github/workflows/check.yml")) == CHECK_SHA,
        "review the PR trigger, filters and matrix again",
    )
    profile = parse_json(checked_file(api, commit, "ops/github-profile.json"))
    require(
        rules_ok(profile["rulesets"])
        and len(profile["rulesets"]) == 3
        and tuple(profile["environments"]) == ENVIRONMENTS,
        "unrecognized rules or environments",
    )
    actions = api("/actions/permissions")
    defaults = api("/actions/permissions/workflow")
    require(
        actions["enabled"]
        and actions["allowed_actions"] in ("all", "selected")
        and (
            actions["allowed_actions"] == "all"
            or api("/actions/permissions/selected-actions")["github_owned_allowed"]
        )
        and defaults["default_workflow_permissions"] == "read",
        "review the workflow permissions before proceeding",
    )
    for name, expected in (("check", CHECK_ID), ("promote", PROMOTE_WORKFLOW_ID)):
        item = api("/actions/workflows/" + name + ".yml")
        require(
            item["id"] == expected
            and item["path"] == ".github/workflows/" + name + ".yml"
            and item["state"] == "active",
            "workflow unavailable or changed",
        )
    sources = check_sources(api, commit)
    pr = api("/actions/workflows/check.yml/runs?event=pull_request&per_page=1")
    rules = api("/rulesets?includes_parents=true&per_page=100")
    effective = api("/rules/branches/main")
    envs = api("/environments?per_page=100")
    require(
        main["protected"] is False
        and rules == []
        and effective == []
        and envs["total_count"] == 0
        and envs["environments"] == [],
        "existing protection or environment requires an independent merge review",
    )
    release = api("/immutable-releases")
    require(
        release["enabled"] is False and not release["enforced_by_owner"],
        "release policy has changed",
    )
    variables = api("/actions/variables?per_page=100")
    require(
        variables["total_count"] == len(variables["variables"])
        and not any(
            r["name"] == "LANTERN_REPOSITORY_ID" for r in variables["variables"]
        ),
        "release switch must remain absent",
    )
    changes = []
    for rule in profile["rulesets"]:
        changes.append(
            {"resource": "rulesets/" + rule["name"], "before": None, "after": rule}
        )
    for env in ENVIRONMENTS:
        automatic = env == "production"
        spec = profile["production_environment" if automatic else "environment"]
        reviewer_rules = (
            []
            if automatic
            else [
                {
                    "type": "required_reviewers",
                    "prevent_self_review": spec["prevent_self_review"],
                    "reviewers": [
                        {"type": r["type"], "reviewer": {"id": r["id"]}}
                        for r in spec["reviewers"]
                    ],
                }
            ]
        )
        require(
            spec["wait_timer"] == 0
            and (not automatic or spec["reviewers"] == [])
            and environment_ok(
                {
                    "protection_rules": reviewer_rules,
                    "deployment_branch_policy": spec["deployment_branch_policy"],
                },
                {"total_count": 1, "branch_policies": [profile["tag_policy"]]},
                automatic=automatic,
                secret_count=0,
            ),
            "unsafe single-owner environment profile",
        )
        resource = "environments/" + env
        changes.extend(
            [
                {"resource": resource, "before": None, "after": spec},
                {
                    "resource": resource + "/deployment-branch-policies",
                    "before": [],
                    "after": [profile["tag_policy"]],
                },
            ]
        )
    changes.append({"resource": "immutable-releases", "before": False, "after": True})
    require(
        api("/branches/main")["commit"]["sha"] == commit,
        "main changed during inspection",
    )
    return {
        "mode": "read-only initial review, no apply operation",
        "repository": REPO,
        "repository_id": REPOSITORY_ID,
        "main": commit,
        "current": {
            "protected": False,
            "rulesets": 0,
            "environments": 0,
            "release_switch_present": False,
            "immutable_releases": False,
            "default_workflow_permissions": defaults["default_workflow_permissions"],
            "allowed_actions": actions["allowed_actions"],
            "merge_methods": methods,
            "observed_pull_request_runs": pr["total_count"],
        },
        "check_sources": sources,
        "reviewed_check_workflow_sha256": CHECK_SHA,
        "proposed_only": changes,
        "manual": [
            "verify accepted owner-only tag creation exception",
            "disable administrator bypass for environment approval",
            "verify protected pull request and merge after enabling rules",
            "provision private registry credentials only in private-package",
        ],
        "deferred": {
            "LANTERN_REPOSITORY_ID": "keep absent until release prerequisites pass"
        },
    }


if __name__ == "__main__":
    if len(sys.argv) != 2 or not re.fullmatch(COMMIT, sys.argv[1]):
        sys.exit("usage: protection_plan.py REVIEWED_MAIN_SHA")
    try:
        print(json.dumps(initial_plan(sys.argv[1]), indent=2))
    except (KeyError, TypeError, ValueError, OSError, Refuse) as exc:
        sys.exit(
            str(exc) if isinstance(exc, Refuse) else "incomplete read-only evidence"
        )
