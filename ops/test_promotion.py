"""Owner release, exact CI, proof and replay boundaries. No external requests."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch

from contract import REPO, REPOSITORY_ID, Refuse, canonical
from github_release import production_receipt
from release_check import OWNER_ID
from test_release import ROOT, V, SHA
from workflow_policy import event_profile, parse, promotion, workflow


class Promotion(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "output"
        self.event = {
            "action": "published",
            "release": {
                "id": 100,
                "tag_name": "v" + V,
                "draft": False,
                "prerelease": False,
            },
            "repository": {
                "id": REPOSITORY_ID,
                "full_name": REPO,
                "owner": {"id": OWNER_ID},
            },
            "sender": {"id": OWNER_ID},
        }
        self.env = {
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_REPOSITORY_ID": str(REPOSITORY_ID),
            "EXPECTED_REPOSITORY_ID": str(REPOSITORY_ID),
            "GITHUB_EVENT_NAME": "release",
            "GITHUB_REF_PROTECTED": "true",
            "GITHUB_ACTOR": "aaqinghui",
            "GITHUB_TRIGGERING_ACTOR": "aaqinghui",
            "GITHUB_REF": "refs/tags/v" + V,
            "GITHUB_SHA": SHA,
            "RUNNER_TEMP": str(self.root),
            "GITHUB_OUTPUT": str(self.out),
            "GITHUB_EVENT_PATH": str(self.root / "event.json"),
        }
        self.provider = Mock()
        self.provider.fetch.return_value = (
            {"version": V, "commit": SHA},
            b"manifest",
            b"zip",
            b"receipt",
        )
        self.provider.receipt_count.return_value = 1

    def invoke(self, passed=True):
        Path(self.env["GITHUB_EVENT_PATH"]).write_bytes(canonical(self.event))
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch("github_release.Github", return_value=self.provider),
            patch("release_check.check_approved_run", return_value=passed),
        ):
            production_receipt()

    def test_only_published_once_and_no_new_approval_or_deployment_credential(self):
        promotion(workflow("promote.yml"))
        profile = json.loads((ROOT / "ops/github-profile.json").read_bytes())
        event_profile(profile)
        self.assertEqual(profile["production_environment"]["reviewers"], [])
        self.assertEqual(profile["production_environment"]["wait_timer"], 0)
        self.assertEqual(
            profile["production_environment"]["deployment_branch_policy"],
            profile["environment"]["deployment_branch_policy"],
        )
        self.invoke()
        self.assertEqual((self.root / "promotion.json").read_bytes(), b"receipt")
        self.assertEqual(self.out.read_text(), "sign=true\n")
        self.provider.verify.assert_called_once_with(
            *self.provider.fetch.return_value, promoted=False
        )
        self.provider.receipt_count.return_value = 2
        (self.root / "promotion.json").unlink()
        self.invoke()
        self.assertFalse((self.root / "promotion.json").exists())
        self.provider.verify.assert_called_with(*self.provider.fetch.return_value)
        self.assertEqual(self.out.read_text(), "sign=true\nsign=false\n")

    def test_untrusted_source_and_duplicate_event_are_never_promoted(self):
        for field, val in (
            ("GITHUB_REF_PROTECTED", "false"),
            ("GITHUB_REF", "refs/heads/main"),
            ("GITHUB_ACTOR", "someone"),
            ("GITHUB_TRIGGERING_ACTOR", "someone"),
            ("GITHUB_SHA", "8" * 40),
            ("GITHUB_REPOSITORY", "test/fork"),
            ("GITHUB_EVENT_NAME", "pull_request"),
            ("EXPECTED_REPOSITORY_ID", "0"),
        ):
            with patch.dict(self.env, {field: val}), self.assertRaises(Refuse):
                self.invoke()
        for val in ("released", "prereleased", "edited"):
            with patch.dict(self.event, action=val), self.assertRaises(Refuse):
                self.invoke()
        with patch.dict(self.event["sender"], id=1), self.assertRaises(Refuse):
            self.invoke()
        for field in ("prerelease", "draft"):
            with (
                patch.dict(self.event["release"], {field: True}),
                self.assertRaises(Refuse),
            ):
                self.invoke()
        with self.assertRaises(Refuse):
            self.invoke(passed=False)
        self.provider.verify.assert_not_called()
        self.assertFalse(self.out.exists())
        self.assertFalse((self.root / "promotion.json").exists())

    def test_missing_bad_or_ambiguous_proofs_fail_closed(self):
        self.provider.receipt_count.return_value = 0
        with self.assertRaises(Refuse):
            self.invoke()
        self.provider.receipt_count.return_value = 1
        self.provider.verify.side_effect = Refuse("invalid preparation")
        with self.assertRaises(Refuse):
            self.invoke()
        self.provider.receipt_count.return_value = 2
        self.provider.verify.side_effect = [None, Refuse("unrelated second signature")]
        with self.assertRaises(Refuse):
            self.invoke()
        self.assertFalse(self.out.exists())
        self.assertFalse((self.root / "promotion.json").exists())

    def test_promotion_keeps_credentials_inside_the_fixed_delivery_step(self):
        good = workflow("promote.yml")
        mutations = {
            "second event": lambda d, a, s: d["on"]["release"]["types"].append(
                "released"
            ),
            "manual promotion": lambda d, a, s: d["on"].update(workflow_dispatch=""),
            "workflow secret": lambda d, a, s: d.update(
                env={"VALUE": "${{ secrets.OTHER }}"}
            ),
            "production secret": lambda d, a, s: a["steps"][1]["env"].update(
                KEY="${{ secrets.LANTERN_EVENT_PASSWORD }}"
            ),
            "indirect access": lambda d, a, s: a.update(
                env={"V": "${{ secrets['OTHER'] }}"}
            ),
            "production write": lambda d, a, s: a["permissions"].update(
                contents="write"
            ),
            "package access": lambda d, a, s: s["permissions"].update(packages="read"),
            "OIDC grant": lambda d, a, s: s["permissions"].update(
                {"id-token": "write"}
            ),
            "different job": lambda d, a, s: d["jobs"].update(copy=s),
            "unprotected tag": lambda d, a, s: s.update(
                {"if": s["if"].replace("github.ref_protected", "true")}
            ),
            "bypass": lambda d, a, s: s.update({"if": s["if"] + " || always()"}),
            "no prior job": lambda d, a, s: s.update(needs="check"),
            "shared environment": lambda d, a, s: s.update(environment="production"),
            "image writer": lambda d, a, s: s["steps"][-1]["env"].update(
                EVENT_PASSWORD="${{ secrets.LANTERN_OCI_PASSWORD }}"
            ),
            "extra credential": lambda d, a, s: s["steps"][-1]["env"].update(
                EXTRA="${{ secrets.OTHER }}"
            ),
            "earlier exposure": lambda d, a, s: s["steps"][0].update(
                env=s["steps"][-1]["env"]
            ),
            "different executable": lambda d, a, s: s["steps"][-1].update(run="other"),
            "job-wide exposure": lambda d, a, s: s.update(env=s["steps"][-1]["env"]),
            "mutable artifact": lambda d, a, s: s["steps"][1]["with"].update(
                {"artifact-ids": "other"}
            ),
            "weaker production condition": lambda d, a, s: a.update({"if": "always()"}),
        }
        for name, change in mutations.items():
            doc = copy.deepcopy(good)
            change(doc, doc["jobs"]["authorize"], doc["jobs"]["deliver"])
            with self.subTest(name=name), self.assertRaises(Refuse):
                promotion(doc)

    def test_reject_ambiguous_yaml(self):
        for raw in ("a: 1\na: 2", "a: &alias 1\nb: *alias", "a: 1\n---\na: 2"):
            with self.subTest(raw=raw), self.assertRaises(Refuse):
                parse(raw)

    def test_delivery_profile_rejects_branches_and_unrelated_credentials(self):
        profile = json.loads((ROOT / "ops/github-profile.json").read_bytes())
        for change in (
            {"environment": "private-package"},
            {"secret_names": ["LANTERN_OCI_HOST", "LANTERN_OCI_PASSWORD"]},
            {"tag_policy": {"type": "branch", "name": "v*"}},
            {"tag_policy": {"type": "tag", "name": "*"}},
            {"can_admins_bypass": True},
        ):
            altered = copy.deepcopy(profile)
            altered["event_delivery"].update(change)
            with self.subTest(change=change), self.assertRaises(Refuse):
                event_profile(altered)
