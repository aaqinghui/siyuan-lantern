"""The initial repository protection report must not write settings."""

from __future__ import annotations

import base64
import copy
import subprocess
from unittest import TestCase
from unittest.mock import patch

from contract import REPO, REPOSITORY_ID, PROMOTE_WORKFLOW_ID, Refuse, canonical
from protection_plan import ACTIONS_APP, CHECK_ID, initial_plan
from release_check import OWNER_ID, ROOT, get
from test_release import SHA


class ProtectionPlanTests(TestCase):
    def setUp(self):
        self.calls = []
        self.runs = [
            {
                "head_sha": SHA,
                "head_branch": "main",
                "event": "push",
                "status": "completed",
                "conclusion": "success",
                "workflow_id": CHECK_ID,
                "id": 44,
                "run_number": 7,
                "run_attempt": 1,
                "check_suite_id": 48,
                "repository": {"id": REPOSITORY_ID},
                "path": ".github/workflows/check.yml",
            }
        ]
        self.jobs = []
        self.checks = []
        for n, (arch, runner) in enumerate(
            (("amd64", "ubuntu-24.04"), ("arm64", "ubuntu-24.04-arm")), 10
        ):
            context = f"verify ({arch}, {runner})"
            check_url = f"https://api.github.com/repos/{REPO}/check-runs/{n}"
            job_url = f"https://github.com/{REPO}/actions/runs/44/job/{n}"
            self.jobs.append(
                {
                    "id": n,
                    "run_id": 44,
                    "run_attempt": 1,
                    "name": context,
                    "head_sha": SHA,
                    "labels": [runner],
                    "conclusion": "success",
                    "check_run_url": check_url,
                    "html_url": job_url,
                    "steps": [
                        {"name": "Run bash ops/check.sh", "conclusion": "success"},
                        {
                            "name": f'Run bash ops/native.sh "{arch}"',
                            "conclusion": "success",
                        },
                    ],
                }
            )
            self.checks.append(
                {
                    "id": n,
                    "name": context,
                    "head_sha": SHA,
                    "status": "completed",
                    "conclusion": "success",
                    "app": {"id": ACTIONS_APP, "slug": "github-actions"},
                    "check_suite": {"id": 48},
                    "url": check_url,
                    "details_url": job_url,
                }
            )
        self.repo = {
            "full_name": REPO,
            "id": REPOSITORY_ID,
            "owner": {"id": OWNER_ID, "type": "User"},
            "default_branch": "main",
            "visibility": "public",
            "disabled": False,
            "archived": False,
            "permissions": {"admin": True},
            "allow_merge_commit": False,
            "allow_squash_merge": True,
            "allow_rebase_merge": False,
        }
        self.data = {
            "": self.repo,
            "/branches/main": {"commit": {"sha": SHA}, "protected": False},
            "/actions/permissions": {"enabled": True, "allowed_actions": "all"},
            "/actions/permissions/workflow": {"default_workflow_permissions": "read"},
            "/actions/workflows/check.yml": {
                "id": CHECK_ID,
                "path": ".github/workflows/check.yml",
                "state": "active",
            },
            "/actions/workflows/promote.yml": {
                "id": PROMOTE_WORKFLOW_ID,
                "path": ".github/workflows/promote.yml",
                "state": "active",
            },
            "/actions/workflows/check.yml/runs?branch=main&event=push&head_sha="
            + SHA: {"workflow_runs": self.runs},
            "/actions/workflows/check.yml/runs?event=pull_request&per_page=1": {
                "total_count": 0
            },
            "/actions/runs/44/jobs": {"jobs": self.jobs},
            "/commits/" + SHA + "/check-runs?filter=latest&per_page=100": {
                "total_count": 2,
                "check_runs": self.checks,
            },
            "/commits/" + SHA + "/status?per_page=100": {
                "sha": SHA,
                "total_count": 0,
                "statuses": [],
            },
            "/rulesets?includes_parents=true&per_page=100": [],
            "/rules/branches/main": [],
            "/environments?per_page=100": {"total_count": 0, "environments": []},
            "/immutable-releases": {"enabled": False, "enforced_by_owner": False},
            "/actions/variables?per_page=100": {"total_count": 0, "variables": []},
        }
        for name in (".github/workflows/check.yml", "ops/github-profile.json"):
            self.data["/contents/" + name + "?ref=" + SHA] = {
                "type": "file",
                "encoding": "base64",
                "path": name,
                "content": base64.b64encode((ROOT / name).read_bytes()).decode(),
            }

    def api(self, path):
        self.calls.append(path)
        return copy.deepcopy(self.data[path])

    def test_exact_initial_delta_and_get_only_calls(self):
        def reply(argv, **kw):
            self.assertEqual(
                argv[:7],
                ["gh", "api", "--hostname", "github.com", "--method", "GET", "-H"],
            )
            self.assertEqual(len(argv), 9)
            self.assertTrue(argv[-1].startswith("repos/" + REPO))
            return subprocess.CompletedProcess(
                argv, 0, canonical(self.api(argv[-1][len("repos/" + REPO) :]))
            )

        with patch("release_check.subprocess.run", side_effect=reply):
            plan = initial_plan(SHA, get)
        changes = plan["proposed_only"]
        self.assertEqual(len(changes), 10)
        self.assertEqual(len({item["resource"] for item in changes}), 10)
        self.assertEqual(
            [c["after"]["name"] for c in changes[:3]],
            ["lantern-main-v1", "lantern-tag-lock-v1", "lantern-tag-create-v1"],
        )
        self.assertEqual(
            changes[0]["after"]["rules"][2]["parameters"][
                "required_approving_review_count"
            ],
            0,
        )
        self.assertEqual(plan["current"]["observed_pull_request_runs"], 0)
        self.assertFalse(plan["current"]["release_switch_present"])
        self.assertEqual(
            {c["integration_id"] for c in plan["check_sources"]["contexts"]}, {15368}
        )
        self.assertTrue(all("secrets" not in path for path in self.calls))

    def test_wrong_application_unrelated_run_named_status_and_ambiguous_check(self):
        wrong = [
            (self.checks[0], {"app": {"id": 7, "slug": "github-actions"}}),
            (self.checks[0], {"app": {"id": ACTIONS_APP, "slug": "foreign"}}),
            (self.checks[0], {"check_suite": {"id": 47}}),
            (self.checks[0], {"head_sha": "b" * 40}),
            (self.checks[0], {"details_url": "https://example.invalid"}),
            (self.runs[0], {"workflow_id": 999}),
            (self.jobs[0], {"run_attempt": 2}),
            (self.jobs[0], {"run_id": 43}),
            (self.jobs[0], {"check_run_url": "https://example.invalid"}),
            (
                self.data["/commits/" + SHA + "/status?per_page=100"],
                {"total_count": 1, "statuses": [{"context": self.jobs[0]["name"]}]},
            ),
            (
                self.data["/commits/" + SHA + "/check-runs?filter=latest&per_page=100"],
                {"total_count": 3, "check_runs": self.checks + [self.checks[0]]},
            ),
        ]
        for obj, values in wrong:
            with patch.dict(obj, values), self.assertRaises(Refuse):
                initial_plan(SHA, self.api)

    def test_refuse_to_overlay_unknown_existing_settings_or_a_moving_branch(self):
        for key, value in (
            ("/branches/main", {"commit": {"sha": SHA}, "protected": True}),
            ("/environments?per_page=100", {"total_count": 1, "environments": [{}]}),
            ("/rulesets?includes_parents=true&per_page=100", [{"id": 99}]),
            ("/rules/branches/main", [{"type": "deletion"}]),
            (
                "/actions/variables?per_page=100",
                {"total_count": 1, "variables": [{"name": "LANTERN_REPOSITORY_ID"}]},
            ),
        ):
            with patch.dict(self.data, {key: value}), self.assertRaises(Refuse):
                initial_plan(SHA, self.api)
        with patch.dict(self.repo, allow_squash_merge=False), self.assertRaises(Refuse):
            initial_plan(SHA, self.api)
        self.calls.clear()

        def changed(path):
            if path == "/branches/main" and path in self.calls:
                return {"commit": {"sha": "b" * 40}}
            return self.api(path)

        with self.assertRaises(Refuse):
            initial_plan(SHA, changed)
