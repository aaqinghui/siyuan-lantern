"""An unsigned promotion must block deployment until exact, independently reviewed retirement."""

from __future__ import annotations

import copy
import json
from types import MethodType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import controller
from contract import REPOSITORY_ID, Refuse, canonical, sha
from github_release import Github
from test_release import RAW, V
import test_withdrawal as f


class SkipTests(TestCase):
    def setUp(self):
        c = f.ListingTests()
        c.setUp()
        self.addCleanup(c.doCleanups)
        c.client.versions = [c.target, f.row(f.PREVIOUS)]
        c.host.checkpoint = lambda _: "1" * 64
        c.apply(adopt=True)
        c.host.calls.clear()
        self.c = c
        self.saved = []
        self.initial = copy.deepcopy(c.state)
        c.save = lambda state: self.saved.append(copy.deepcopy(state))
        real = c.api.fetch
        with patch.object(f, "HIGH", f.AFTER):
            blob = f.higher_zip()
        c.client.packages[f.AFTER] = blob
        self.next_previous = V
        self.rows = [
            {"id": 102, "tag_name": "v" + f.HIGH, "draft": False, "prerelease": False},
            {"id": 103, "tag_name": "v" + f.AFTER, "draft": False, "prerelease": False},
        ]
        self.workflow = {
            "id": 474570291,
            "path": ".github/workflows/promote.yml",
            "state": "disabled_manually",
            "updated_at": "2026-12-30T17:00:00Z",
        }
        self.attempts = {}
        self.runs = {"total_count": 0, "workflow_runs": []}
        self.policy = {
            "previous": V,
            "data": 1,
            "content": 1,
            "rules": 3,
            "migration": "none",
            "protocol": "1.4",
            "sameContractClients": [V, f.HIGH],
        }
        self.attestations = [
            {
                "attestations": [
                    {"repository_id": REPOSITORY_ID, "bundle": {"valid": True}}
                ]
            }
        ]

        def fetch(rid):
            if rid != 103:
                return real(rid)
            meta, *_ = real(102)
            meta = {
                **meta,
                "version": f.AFTER,
                "previous": self.next_previous,
                "commit": "9" * 40,
                "sha256": sha(blob),
                "images": {**meta["images"], "amd64": "sha256:" + "9" * 64},
            }
            return (
                meta,
                canonical(meta),
                blob,
                canonical({"release": rid, "package": sha(blob)}),
            )

        def verify(meta, *args, promoted=True):
            if promoted and meta["version"] == f.HIGH:
                raise Refuse("promotion not verified")

        def api(path):
            if path.startswith("releases?"):
                return self.rows
            if path == "actions/workflows/promote.yml":
                return self.workflow.copy()
            if path.startswith("actions/runs/"):
                return self.attempts[path]
            if path.startswith("actions/workflows/promote.yml/runs"):
                return self.runs
            raise AssertionError("unexpected external request")

        def run(*args):
            if "--slurp" in args:
                return canonical(self.attestations)
            if "contents/review/compatibility.json?ref=" in args[-1]:
                return canonical(self.policy)
            raise AssertionError("unexpected provider request")

        c.api.fetch = fetch
        c.api.verify = Mock(side_effect=verify)
        c.api.api = api
        for method in (
            "pending",
            "confirm_unpromoted",
            "receipt_count",
            "promotion_freeze",
            "promotion_runs",
            "check_attempts",
            "recheck_unpromoted",
        ):
            setattr(c.api, method, MethodType(getattr(Github, method), c.api))
        provider = patch("github_release.run", side_effect=run)
        self.provider = provider.start()
        self.addCleanup(provider.stop)

    def plan(self, rid=102):
        c = self.c
        return controller.skip_plan(c.api, c.host, c.state, rid)

    def review(self, plan=None, *, now=101, **change):
        c = self.c
        row = {
            "approved_at": 100,
            "exclusive_until": 600,
            "evidence_sha256": "c" * 64,
            **(self.plan() if plan is None else plan),
            **change,
        }
        view = Mock()
        view.lstat.return_value = SimpleNamespace(st_mode=0o100600, st_uid=0)
        view.read_bytes.return_value = canonical(row)
        controller.skip_reviewed(c.api, c.host, c.state, c.save, view, now=now)

    def restart(self):
        self.c.state = json.loads(canonical(self.saved[-1]))

    def assert_untouched(self):
        self.assertFalse(self.c.client.uploaded)
        for name in ("isolate", "preflight", "stop-known", "drill", "store-publish"):
            self.assertNotIn(name, self.c.host.calls)

    def poll(self):
        c = self.c
        return controller.poll(c.api, c.host, c.state, c.save)

    def test_no_auto_skip_exact_review_restart_and_higher_once(self):
        c = self.c
        for _ in range(2):
            with self.assertRaisesRegex(Refuse, "promotion not verified"):
                self.poll()
            self.restart()
            self.assertNotIn("unpromoted_skips", c.state)
        with self.assertRaisesRegex(Refuse, "earlier stable"):
            c.apply(103)
        self.assert_untouched()
        plan = self.plan()
        before = copy.deepcopy(c.state)
        self.saved.clear()
        c.host.calls.clear()
        self.review(plan)
        self.assertEqual(len(self.saved), 1)
        self.restart()
        self.assertEqual(
            c.state["unpromoted_skips"]["102"]["receipt_sha256"],
            sha(c.api.fetch(102)[-1]),
        )
        self.assertEqual(
            {k: v for k, v in c.state.items() if k != "unpromoted_skips"}, before
        )
        self.assertFalse(any(x.startswith("store-") for x in c.host.calls))
        self.assert_untouched()
        with self.assertRaises(Refuse):
            self.review(plan)
        with self.assertRaisesRegex(Refuse, "quarantined"):
            c.apply(102)
        self.next_previous = f.HIGH
        with self.assertRaisesRegex(Refuse, "missing transition"):
            self.poll()
        self.assert_untouched()
        self.next_previous = V
        self.poll()
        self.restart()
        self.poll()
        self.assertEqual(c.client.uploaded, [f.AFTER])
        self.assertEqual(c.state["active"]["release"], 103)
        self.assertEqual(c.state["prior"]["release"], 101)
        binding = c.state["store_targets"][c.state["active"]["receipt"]]
        self.assertEqual(binding["service_previous"], V)
        self.assertEqual(binding["store_previous"], {"version": V, "sha256": sha(RAW)})
        self.assertIn("102", c.state["unpromoted_skips"])

    def test_untrusted_approval_has_no_persistence_or_publication(self):
        snapshot = self.plan()
        for bad in (
            {"release_id": 103},
            {"version": f.AFTER},
            {"previous": "0.5.1"},
            {"receipt_sha256": "a" * 64},
            {"commit": "9" * 40},
            {"active_receipt": "c" * 64},
            {"evidence_sha256": "short"},
            {"approved_at": -500},
            {"approved_at": 102},
            {"state_sha256": "0" * 64},
            {"unexpected": "field"},
        ):
            with self.subTest(bad=bad), self.assertRaises(Refuse):
                self.review(snapshot, **bad)
        self.assertFalse(self.saved)
        self.assertEqual(self.c.state, self.initial)
        self.assert_untouched()

    def test_unresolved_previously_seen_attempted_or_rolled_back_never_eligible(self):
        c = self.c
        for phase in (
            "publishing",
            "switching",
            "verifying",
            "recovering",
            "rolled-back",
            "isolated",
        ):
            c.state["phase"] = phase
            with self.assertRaises(Refuse):
                self.plan()
        for field in ("store_targets", "store_seen"):
            c.state = copy.deepcopy(self.initial)
            c.state[field]["a" * 64] = {
                "release": 102,
                "version": f.HIGH,
                "commit": "8" * 40,
            }
            with self.assertRaises(Refuse):
                self.plan()
        c.state = copy.deepcopy(self.initial)
        c.state["quarantined"] = [102]
        with self.assertRaises(Refuse):
            self.plan()
        self.assertFalse(self.saved)
        self.assert_untouched()

    def test_migration_or_bad_access_is_not_missing_promotion(self):
        plan = self.plan()
        for field, value in (
            ("migration", "required"),
            ("data", 2),
            ("previous", "0.5.1"),
            ("rules", 4),
            ("sameContractClients", [f.HIGH]),
        ):
            with patch.dict(self.policy, {field: value}), self.assertRaises(Refuse):
                self.review(plan)
        for exc in (TimeoutError(), Refuse("provider denied access")):
            with (
                patch("github_release.run", side_effect=exc),
                self.assertRaises(type(exc)),
            ):
                self.review(plan)
        with (
            patch.object(self.c.api, "verify", side_effect=Refuse("invalid proof")),
            self.assertRaises(Refuse),
        ):
            self.review(plan)
        self.assertFalse(self.saved)
        self.assert_untouched()

    def test_all_receipt_pages_and_inflight_jobs_must_be_unambiguous(self):
        plan = self.plan()
        one = copy.deepcopy(self.attestations[0])
        for pages in (
            [],
            [one, one],
            [{"attestations": []}],
            [{}],
            [{"attestations": [{"bundle_url": "synthetic", "repository_id": 77}]}],
        ):
            self.attestations = pages
            with self.assertRaises(Refuse):
                self.review(plan)
        self.attestations = [one]
        for status, conclusion in (
            ("in_progress", None),
            ("completed", "success"),
            ("queued", None),
        ):
            self.runs = {
                "total_count": 1,
                "workflow_runs": [
                    dict(
                        id=8,
                        run_attempt=1,
                        workflow_id=474570291,
                        head_sha="8" * 40,
                        event="release",
                        status=status,
                        conclusion=conclusion,
                    )
                ],
            }
            with self.assertRaises(Refuse):
                self.review(plan)
        self.runs = {"total_count": 2, "workflow_runs": []}
        with self.assertRaises(Refuse):
            self.review(plan)
        self.assertFalse(self.saved)
        self.assert_untouched()

    def test_new_promotion_during_review_and_replaced_release_ids_are_blocked(self):
        plan = self.plan()
        with (
            patch.object(self.c.api, "receipt_count", side_effect=[1, 2]),
            self.assertRaises(Refuse),
        ):
            self.review(plan)
        self.assertFalse(self.saved)
        self.review(plan)
        self.restart()
        self.rows[0]["id"] = 104
        with self.assertRaisesRegex(Refuse, "ID changed"):
            self.poll()
        self.assert_untouched()

    def _activity(self, status="in_progress", conclusion=None, attempts=1):
        self.runs = {
            "total_count": 1,
            "workflow_runs": [
                {
                    "id": 10,
                    "workflow_id": 474570291,
                    "run_attempt": attempts,
                    "head_sha": "8" * 40,
                    "event": "release",
                    "status": status,
                    "conclusion": conclusion,
                }
            ],
        }

    def _unchanged(self):
        self.assertFalse(self.saved)
        self.assertEqual(self.c.state, self.initial)
        self.assert_untouched()

    def test_rerun_started_during_second_or_last_proof_read_rejects_without_write(self):
        plan = self.plan()
        for trigger in (2, 3, 4):
            self.runs = {"total_count": 0, "workflow_runs": []}
            counts = []

            def count(receipt, when=trigger):
                counts.append(sha(receipt))
                if len(counts) == when:
                    self._activity()
                return 1

            with (
                patch.object(self.c.api, "receipt_count", side_effect=count),
                self.assertRaises(Refuse),
            ):
                self.review(plan)
            self.assertEqual(len(counts), trigger)
            self._unchanged()

    def test_late_proof_on_either_final_read_is_zero_write(self):
        plan = self.plan()
        for counts in ([1, 1, 2], [1, 1, 1, 2], [1, 1, 1, TimeoutError()]):
            with (
                patch.object(self.c.api, "receipt_count", side_effect=counts),
                self.assertRaises((Refuse, TimeoutError)),
            ):
                self.review(plan)
            self._unchanged()

    def test_final_queue_query_is_not_the_commit_point(self):
        plan = self.plan()
        original = self.c.api.pending
        for inject in ("proof", "run", "reenabled"):
            with self.subTest(inject=inject):
                called = []

                def pending(*args, change=inject):
                    called.append(True)
                    if len(called) == 2:
                        if change == "run":
                            self._activity()
                        elif change == "proof":
                            self.attestations.append(
                                copy.deepcopy(self.attestations[0])
                            )
                        else:
                            self.workflow["state"] = "active"
                    return original(*args)

                with (
                    patch.object(self.c.api, "pending", side_effect=pending),
                    self.assertRaises(Refuse),
                ):
                    self.review(plan)
                self.assertEqual(len(called), 2)
                self._unchanged()
                self.runs = {"total_count": 0, "workflow_runs": []}
                self.attestations = self.attestations[:1]
                self.workflow["state"] = "disabled_manually"

    def test_workflow_must_stay_manually_disabled_under_exclusive_change_control(self):
        plan = self.plan()
        for values in (
            {"state": "active"},
            {"state": "disabled_inactivity"},
            {"state": "disabled_fork"},
            {"id": 123},
            {"path": "other.yml"},
            {"updated_at": "different"},
        ):
            with patch.dict(self.workflow, values), self.assertRaises(Refuse):
                self.review(plan)
        for until in (None, False, 101, 130, 701):
            with self.assertRaises(Refuse):
                self.review(plan, exclusive_until=until)
        with (
            patch("controller.time.time", side_effect=[101, 571]),
            self.assertRaises(Refuse),
        ):
            self.review(plan, now=None)
        with (
            patch.object(self.c.api, "promotion_freeze", side_effect=TimeoutError()),
            self.assertRaises(TimeoutError),
        ):
            self.review(plan)
        old = self.c.api.promotion_freeze
        calls = []

        def unlock():
            calls.append(True)
            if len(calls) == 4:
                self.workflow["state"] = "active"
            return old()

        with (
            patch.object(self.c.api, "promotion_freeze", side_effect=unlock),
            self.assertRaises(Refuse),
        ):
            self.review(plan)
        self.assertEqual(len(calls), 4)
        self._unchanged()

    def test_all_attempts_have_to_prove_signer_never_started(self):
        self._activity("completed", "failure", attempts=2)
        for attempt in (1, 2):
            self.attempts[f"actions/runs/10/attempts/{attempt}/jobs?per_page=100"] = {
                "total_count": 1,
                "jobs": [
                    {
                        "run_id": 10,
                        "run_attempt": attempt,
                        "head_sha": "8" * 40,
                        "name": "authorize",
                        "status": "completed",
                        "conclusion": "failure",
                        "steps": [
                            {"name": "Run actions/attest@sha", "conclusion": "skipped"}
                        ],
                    }
                ],
            }
        plan = self.plan()
        first = self.attempts["actions/runs/10/attempts/1/jobs?per_page=100"]["jobs"][0]
        for conclusion in ("failure", "cancelled", "success", None):
            first["steps"][0]["conclusion"] = conclusion
            with self.assertRaises(Refuse):
                self.review(plan)
        with patch.dict(first, steps=[]), self.assertRaises(Refuse):
            self.review(plan)
        self._unchanged()
        first["steps"][0]["conclusion"] = "skipped"
        self.review(plan)
        self.assertEqual(len(self.saved), 1)
        self.assertEqual(
            self.saved[0]["unpromoted_skips"]["102"]["freeze"], plan["freeze"]
        )
        self.assert_untouched()

    def test_terminal_run_set_changed_after_approval_is_not_reused(self):
        plan = self.plan()
        self._activity("completed", "skipped")
        self.attempts["actions/runs/10/attempts/1/jobs?per_page=100"] = {
            "total_count": 1,
            "jobs": [
                {
                    "run_id": 10,
                    "run_attempt": 1,
                    "head_sha": "8" * 40,
                    "name": "authorize",
                    "status": "completed",
                    "conclusion": "skipped",
                    "steps": [],
                }
            ],
        }
        with self.assertRaises(Refuse):
            self.review(plan)
        self._unchanged()

    def test_restart_rejects_a_journal_missing_the_owner_freeze(self):
        self.review()
        self.restart()
        valid = copy.deepcopy(self.c.state)
        for field in ("freeze", "exclusive_until"):
            self.c.state = copy.deepcopy(valid)
            del self.c.state["unpromoted_skips"]["102"][field]
            self.saved.clear()
            with self.assertRaisesRegex(Refuse, "invalid release exclusion"):
                self.poll()
            self.assertFalse(self.saved)
            self.assert_untouched()

    def test_recovery_rows_are_one_table(self):
        from pathlib import Path

        text = (Path(__file__).resolve().parent / "README.md").read_text()
        table = text.split("| 动作 | 条件和处理 |", 1)[1].split("\n\n", 1)[0]
        for operation in (
            "restore-previous",
            "skip-unpromoted",
            "ack-rollback",
            "resume-target",
            "bind-first-point",
            "ack-withdrawal",
            "retry-store",
        ):
            prefix = "| `" + operation + "` |"
            self.assertEqual(text.count(prefix), 1)
            self.assertIn(prefix, table)
