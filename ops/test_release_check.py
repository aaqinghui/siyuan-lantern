"""Exercise the exact standalone owner profile without making GitHub requests."""

import copy
import json
from unittest import TestCase
from unittest.mock import patch

from contract import REPO, REPOSITORY_ID, Refuse
from release_check import (
    check,
    CONTEXTS,
    ENVIRONMENTS,
    OWNER_ID,
    environment_ok,
    rules_ok,
)
from test_release import ROOT, SHA, V


class Preflight(TestCase):
    def setUp(self):
        profile = json.loads((ROOT / "ops/github-profile.json").read_bytes())
        self.rules = profile["rulesets"]
        self.env = {
            "deployment_branch_policy": profile["environment"][
                "deployment_branch_policy"
            ],
            "protection_rules": [
                {
                    "type": "required_reviewers",
                    "prevent_self_review": profile["environment"][
                        "prevent_self_review"
                    ],
                    "reviewers": [{"type": "User", "reviewer": {"id": OWNER_ID}}],
                }
            ],
        }
        self.policy = {"total_count": 1, "branch_policies": [profile["tag_policy"]]}
        self.assertEqual(tuple(profile["environments"]), ENVIRONMENTS)
        self.assertEqual(
            profile["environment"]["reviewers"], [{"type": "User", "id": OWNER_ID}]
        )

    def test_production_only_is_automatic_when_empty_and_tag_bound(self):
        prod = {**self.env, "protection_rules": [{"type": "branch_policy"}]}
        self.assertTrue(
            environment_ok(prod, self.policy, automatic=True, secret_count=0)
        )
        for count in (None, 1, False, -1):
            self.assertFalse(
                environment_ok(prod, self.policy, automatic=True, secret_count=count)
            )
        self.assertFalse(environment_ok(prod, self.policy))
        for rule in ("required_reviewers", "wait_timer", "custom"):
            blocked = {**prod, "protection_rules": [{"type": rule}]}
            self.assertFalse(
                environment_ok(blocked, self.policy, automatic=True, secret_count=0)
            )
        branches = {
            "total_count": 1,
            "branch_policies": [{"name": "v*", "type": "branch"}],
        }
        self.assertFalse(environment_ok(prod, branches, automatic=True, secret_count=0))

    def test_unresolved_discussions_must_block_main(self):
        for enabled in (False, None):
            rules = copy.deepcopy(self.rules)
            params = rules[0]["rules"][2]["parameters"]
            if enabled is None:
                params.pop("required_review_thread_resolution")
            else:
                params["required_review_thread_resolution"] = enabled
            self.assertFalse(rules_ok(rules))

    def test_sole_owner_needs_approval_without_self_review_lockout(self):
        self.assertTrue(environment_ok(self.env, self.policy))
        for changed in (
            dict(prevent_self_review=True),
            dict(reviewers=[]),
            dict(reviewers=[{"type": "User", "reviewer": {"id": 10}}]),
        ):
            view = copy.deepcopy(self.env)
            view["protection_rules"][0].update(changed)
            self.assertFalse(environment_ok(view, self.policy))
        for rule in (
            {"type": "branch", "name": "v*"},
            {"name": "v*"},
            {"type": "tag", "name": "*"},
        ):
            self.assertFalse(
                environment_ok(self.env, {"total_count": 1, "branch_policies": [rule]})
            )
        self.assertFalse(
            environment_ok({**self.env, "can_admins_bypass": True}, self.policy)
        )

    def test_tag_creator_must_not_bypass_update_or_deletion(self):
        self.assertTrue(rules_ok(self.rules))
        for change in (
            "creator",
            "mutable",
            "approvals",
            "ci",
            "other-app",
            "missing-lock",
        ):
            rows = copy.deepcopy(self.rules)
            if change == "creator":
                rows[2]["bypass_actors"][0]["actor_id"] = 42
            elif change == "mutable":
                rows[1]["bypass_actors"] = rows[2]["bypass_actors"]
            elif change == "approvals":
                rows[0]["rules"][2]["parameters"]["required_approving_review_count"] = 1
            elif change == "ci":
                rows[0]["rules"][3]["parameters"]["required_status_checks"].pop()
            elif change == "other-app":
                rows[0]["rules"][3]["parameters"]["required_status_checks"][0][
                    "integration_id"
                ] = 42
            else:
                rows.pop(1)
            self.assertFalse(rules_ok(rows))

    def test_read_only_check_pins_review_commit_both_jobs_and_unused_tag(self):
        def data(path):
            if path == "":
                return {
                    "owner": {"id": OWNER_ID, "type": "User"},
                    "id": REPOSITORY_ID,
                    "full_name": REPO,
                    "visibility": "public",
                    "default_branch": "main",
                    "permissions": {"admin": True},
                    "archived": False,
                    "disabled": False,
                }
            if path == "/branches/main":
                return {"commit": {"sha": SHA}}
            if path.startswith("/rulesets?"):
                return [{"id": i} for i in range(1, 4)]
            if path.startswith("/rulesets/"):
                return self.rules[int(path[-1]) - 1]
            if path.startswith("/environments/"):
                if path.endswith("/deployment-branch-policies"):
                    return self.policy
                if path == "/environments/production/secrets?per_page=1":
                    return {"total_count": 0}
                if path == "/environments/production":
                    return {**self.env, "protection_rules": [{"type": "branch_policy"}]}
                return self.env
            if path == "/actions/permissions":
                return {"enabled": True, "allowed_actions": "all"}
            if path == "/actions/permissions/workflow":
                return {"default_workflow_permissions": "read"}
            if path == "/actions/workflows":
                return {
                    "workflows": [
                        {"path": ".github/workflows/" + w + ".yml", "state": "active"}
                        for w in ("check", "prepare", "promote")
                    ]
                }
            if path.startswith("/actions/workflows/check.yml/runs?"):
                return {
                    "workflow_runs": [
                        {
                            "run_number": 1,
                            "id": 101,
                            "head_sha": SHA,
                            "path": ".github/workflows/check.yml",
                            "head_branch": "main",
                            "event": "push",
                            "conclusion": "success",
                        }
                    ]
                }
            if path == "/actions/runs/101/jobs":
                return {
                    "jobs": [
                        {
                            "name": n,
                            "conclusion": "success",
                            "head_sha": SHA,
                            "labels": [
                                "ubuntu-24.04" if "amd64" in n else "ubuntu-24.04-arm"
                            ],
                            "steps": [
                                {
                                    "name": "Run bash ops/check.sh",
                                    "conclusion": "success",
                                },
                                {
                                    "name": 'Run bash ops/native.sh "amd64"'
                                    if "amd64" in n
                                    else 'Run bash ops/native.sh "arm64"',
                                    "conclusion": "success",
                                },
                            ],
                        }
                        for n in CONTEXTS
                    ]
                }
            if path == "/immutable-releases":
                return {"enabled": True}
            if path == "/git/matching-refs/tags/v" + V:
                return []
            if path == "/actions/variables/LANTERN_REPOSITORY_ID":
                return {"value": str(REPOSITORY_ID)}
            raise AssertionError("unexpected endpoint")

        with patch("release_check.source_match", return_value=True):
            self.assertEqual(set(check(SHA, data).values()), {"pass"})

            def altered(path):
                if path.startswith("/git/matching-refs"):
                    return [{"ref": "refs/tags/v" + V}]
                if path.startswith("/environments/"):
                    raise Refuse("not visible")
                if path == "/actions/runs/101/jobs":
                    return {"jobs": data(path)["jobs"][:1]}
                return data(path)

            result = check(SHA, altered)
            self.assertEqual(result["version_tag_unused"], "blocked")
            self.assertEqual(result["main_ci"], "blocked")
            for key in ENVIRONMENTS:
                self.assertEqual(result[key], "unverified")
