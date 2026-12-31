"""Write-intent regressions with synthetic providers, approvals and store only."""

import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch

import controller
import original
import test_original as fixture
import test_observation
from contract import PROMOTE_WORKFLOW_ID, Refuse, canonical, sha


class ReviewedWrites(TestCase):
    def setUp(self):
        self.f = fixture.ForwardOnly()
        self.f.setUp()
        self.host = self.f.host
        self.api = self.f.api
        self.api.confirm_unpromoted = Mock(
            return_value={
                "workflow_id": PROMOTE_WORKFLOW_ID,
                "updated_at": "fixture",
                "runs_sha256": "1" * 64,
            }
        )
        self.api.recheck_unpromoted = Mock()
        self.first = fixture.witness()
        self.next = fixture.witness(Sequence=3, Commit="7" * 64)

    def approval(self):
        plan = controller.skip_plan(self.api, self.host, self.f.state, 101)
        path = Mock()
        path.lstat.return_value = SimpleNamespace(st_uid=0, st_mode=0o100600)
        path.read_bytes.return_value = canonical(
            {
                **plan,
                "approved_at": 100,
                "exclusive_until": 600,
                "evidence_sha256": "a" * 64,
            }
        )
        return path

    def review(self, path, prior=None):
        return controller.skip_reviewed(
            self.api, self.host, self.f.state, self.f.save, path, now=101, prior=prior
        )

    def restore(self):
        self.f.state = json.loads(canonical(self.f.saved[-1]))

    def check_isolated(self, expected, receipt):
        self.restore()
        state = self.f.state
        self.assertEqual(state["phase"], "isolated")
        self.assertEqual(state["active"]["receipt"], receipt)
        self.assertEqual(state["volume_check"], {"receipt": receipt, "proof": expected})
        self.assertFalse(state.get("unpromoted_skips"))
        self.assertNotIn("store-publish", self.host.calls)
        self.assertIn("isolate", self.host.calls)
        self.host.broken.clear()
        before = self.api.checks
        self.host.answer = lambda *_: expected
        with self.assertRaises(Refuse):
            self.f.poll()
        self.assertEqual(self.api.checks, before)
        self.assertEqual(self.host.calls[-1], "isolate")
        self.assertEqual(self.host.store.calls, 0)
        for operation in ("retry-store", "ack-withdrawal", "skip-unpromoted"):
            with self.assertRaises(Refuse):
                controller.check_recovery_input(
                    self.host, state, operation, self.f.save
                )

    def fork(self, high):
        if high:
            return fixture.witness(
                Sequence=4, Commit="8" * 64, Anchor={"Sequence": 2, "Hash": "d" * 64}
            )
        return fixture.witness(Commit="4" * 64)

    def test_first_adoption_conflicts_survive_restart_and_failed_gate(self):
        for high in (False, True):
            for broken in (False, True):
                with self.subTest(high=high, broken=broken):
                    self.setUp()
                    self.host.answer = Mock(side_effect=[self.first, self.fork(high)])
                    if broken:
                        self.host.broken.add("isolate")
                    with self.assertRaises(Refuse):
                        self.f.adopt()
                    self.assertEqual(
                        [s["phase"] for s in self.f.saved], ["adopting", "isolated"]
                    )
                    self.assertNotIn("start-" + fixture.IMAGE, self.host.calls)
                    self.assertNotIn("stop-" + fixture.IMAGE, self.host.calls)
                    self.check_isolated(self.first, sha(self.api.fetch(101)[-1]))
                    with self.assertRaises(Refuse):
                        controller.reconcile(
                            self.api,
                            self.host,
                            self.f.state,
                            self.f.save,
                            101,
                            adopt=True,
                        )
                    self.assertEqual(self.host.store.calls, 0)

    def test_interruption_after_first_observation_never_rebases_on_retry(self):
        self.host.broken.add("store-preflight")
        with self.assertRaises(Refuse):
            self.f.adopt()
        self.restore()
        self.assertEqual(self.f.state["phase"], "adopting")
        with self.assertRaises(Refuse):
            self.f.poll()
        self.host.broken.clear()
        with self.assertRaises(Refuse):
            controller.reconcile(
                self.api, self.host, self.f.state, self.f.save, 102, adopt=True
            )
        self.host.answer = lambda *_: self.fork(True)
        with self.assertRaises(Refuse):
            controller.reconcile(
                self.api, self.host, self.f.state, self.f.save, 101, adopt=True
            )
        self.check_isolated(self.first, sha(self.api.fetch(101)[-1]))

    def test_adoption_on_live_progress_requires_same_release_and_stable_reread(self):
        self.host.answer = Mock(side_effect=[self.first, self.next])
        with self.assertRaisesRegex(Refuse, "adoption advanced"):
            self.f.adopt()
        self.restore()
        self.assertEqual(self.f.state["volume_check"]["proof"], self.next)
        self.assertNotIn("isolate", self.host.calls)
        self.assertEqual(self.host.store.calls, 0)
        self.host.answer = lambda *_: self.next
        controller.reconcile(
            self.api, self.host, self.f.state, self.f.save, 101, adopt=True
        )
        self.f.poll()
        self.assertEqual(self.f.state["phase"], "settled")
        self.assertEqual(self.host.store.calls, 1)

    def test_previously_visible_adoption_remains_verify_only(self):
        self.host.store.catalog = [(fixture.V, sha(fixture.RAW), "/download")]
        self.host.broken.add("business-" + fixture.IMAGE)
        state = {"phase": "adopt"}
        with self.assertRaises(Refuse):
            controller.reconcile(
                self.api, self.host, state, self.f.save, 101, adopt=True
            )
        self.restore()
        self.assertIn(self.f.state["active"]["receipt"], self.f.state["store_seen"])
        self.host.broken.clear()
        self.host.store.catalog = []
        with self.assertRaises(Refuse):
            controller.reconcile(
                self.api, self.host, self.f.state, self.f.save, 101, adopt=True
            )
        self.assertEqual(self.host.store.calls, 0)
        self.assertEqual(self.host.calls[-1], "store-verify")

    def test_skip_review_second_read_isolates_but_plan_never_writes(self):
        for high in (False, True):
            for broken in (False, True):
                with self.subTest(high=high, broken=broken):
                    self.setUp()
                    path = self.approval()
                    before = copy.deepcopy(self.f.state)
                    self.host.answer = lambda *_: self.fork(high)
                    with self.assertRaises(original.Conflict):
                        controller.skip_plan(self.api, self.host, self.f.state, 101)
                    self.assertFalse(self.f.saved)
                    self.assertEqual(self.f.state, before)
                    self.assertNotIn("isolate", self.host.calls)
                    self.host.answer = Mock(side_effect=[self.first, self.fork(high)])
                    if broken:
                        self.host.broken.add("isolate")
                    with self.assertRaises(Refuse):
                        self.review(path)
                    self.assertEqual(len(self.f.saved), 1)
                    self.check_isolated(self.first, before["active"]["receipt"])

    def test_pending_review_tracks_the_latest_trusted_in_process_witness(self):
        for op, phase in (
            ("skip-unpromoted", "settled"),
            ("retry-store", "publishing"),
            ("ack-withdrawal", "verifying"),
        ):
            with self.subTest(op=op):
                self.setUp()
                path = self.approval()
                self.f.state["phase"] = phase
                before = canonical(self.f.state)
                self.host.answer = lambda *_: self.next
                prior = controller.check_recovery_input(
                    self.host, self.f.state, op, self.f.save
                )
                self.assertEqual(canonical(self.f.state), before)
                self.assertEqual(prior["proof"], self.next)
                self.host.answer = lambda *_: fixture.witness(
                    Sequence=4, Commit="8" * 64
                )
                self.host.history[3] = "b" * 64
                with self.assertRaises(original.Conflict):
                    if op == "skip-unpromoted":
                        self.review(path, prior)
                    else:
                        controller.recover(
                            self.api,
                            self.host,
                            self.f.state,
                            self.f.save,
                            op,
                            prior=prior,
                        )
                self.assertEqual(self.host.anchors[-1], 3)
                self.check_isolated(self.next, prior["receipt"])

    def test_successful_skip_saves_one_advanced_witness_without_store_activity(self):
        path = self.approval()
        original_state = copy.deepcopy(self.f.state)
        self.host.answer = Mock(side_effect=[self.first, self.next])
        self.review(path)
        self.restore()
        self.assertEqual(len(self.f.saved), 1)
        self.assertEqual(self.f.state["active"], original_state["active"])
        self.assertEqual(self.f.state["volume_check"]["proof"], self.next)
        self.assertEqual(
            self.f.state["unpromoted_skips"]["101"]["state_sha256"],
            sha(canonical(original_state)),
        )
        self.assertNotIn("isolate", self.host.calls)
        self.assertEqual(self.host.store.calls, 0)

    def test_cli_skip_carries_the_first_read_through_reload_and_rejects_fork(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            cfg = root / "host.json"
            cfg.write_bytes(canonical({"repository_id": 77, "backup_mode": "disabled"}))
            self.api.api = Mock(return_value={"id": 77})
            self.f.state["repository_id"] = 77
            state = root / "state.json"
            controller.atomic(state, self.f.state)
            review = root / "recovery.json"
            review.write_bytes(self.approval().read_bytes())
            review.chmod(0o600)
            stat = test_observation.Observation.local_stat(root)

            def local_info(path, *args, **kwargs):
                if path == review:
                    return SimpleNamespace(st_uid=0, st_mode=0o100600)
                return stat(path, *args, **kwargs)

            # Both observed heads descend from the persisted position 2.
            # Position 4, however, contradicts the newly verified position 3.
            self.host.answer = Mock(
                side_effect=[self.next, fixture.witness(Sequence=4, Commit="8" * 64)]
            )
            self.host.history[3] = "f" * 64
            with (
                patch.object(controller, "STATE", root),
                patch.object(controller, "SETTINGS", cfg),
                patch.object(controller, "GATE", root / "maintenance"),
                patch.object(controller, "Host", return_value=self.host),
                patch.object(controller, "Github", return_value=self.api),
                patch.object(os, "geteuid", return_value=0),
                patch.object(os, "umask"),
                patch.object(Path, "stat", autospec=True, side_effect=local_info),
                patch.object(Path, "lstat", autospec=True, side_effect=local_info),
                patch.object(controller.time, "time", return_value=101),
                patch.object(
                    sys,
                    "argv",
                    [
                        "controller.py",
                        "--require-no-backup",
                        "--recover",
                        "skip-unpromoted",
                    ],
                ),
                patch("builtins.print"),
            ):
                with self.assertRaises(original.Conflict):
                    controller.main()
                held = json.loads(state.read_bytes())
                self.assertEqual(held["volume_check"]["proof"], self.next)
                self.assertEqual(held["phase"], "isolated")
                self.assertEqual(held["active"], self.f.state["active"])
                self.assertNotIn("unpromoted_skips", held)
                with self.assertRaises(Refuse):
                    controller.main()
                self.assertEqual(json.loads(state.read_bytes()), held)
                self.assertEqual(self.host.anchors[-2:], [2, 3])
                self.assertEqual(self.host.calls[-2:], ["isolate", "isolate"])
                self.assertEqual(self.host.store.calls, 0)

    def test_cli_persists_first_receipt_and_rejects_a_different_id(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            cfg = root / "host.json"
            cfg.write_bytes(canonical({"repository_id": 77, "backup_mode": "disabled"}))
            self.api.api = Mock(return_value={"id": 77})
            self.host.store.catalog = []
            self.host.broken.add("store-preflight")
            stat = test_observation.Observation.local_stat(root)

            def invoke(*args):
                with patch.object(
                    sys, "argv", ["controller.py", "--require-no-backup", *args]
                ):
                    controller.main()

            with (
                patch.object(controller, "STATE", root),
                patch.object(controller, "SETTINGS", cfg),
                patch.object(controller, "GATE", root / "maintenance"),
                patch.object(controller, "Host", return_value=self.host),
                patch.object(controller, "Github", return_value=self.api),
                patch.object(os, "geteuid", return_value=0),
                patch.object(os, "umask"),
                patch.object(Path, "stat", autospec=True, side_effect=stat),
                patch.object(Path, "lstat", autospec=True, side_effect=stat),
                patch("builtins.print"),
            ):
                with self.assertRaises(Refuse):
                    invoke("--adopt", "101")
                state = root / "state.json"
                first = state.read_bytes()
                self.assertEqual(json.loads(first)["phase"], "adopting")
                self.assertEqual(json.loads(first)["repository_id"], 77)
                self.host.broken.clear()
                with self.assertRaises(Refuse):
                    invoke("--adopt", "102")
                self.assertEqual(state.read_bytes(), first)
                self.host.answer = lambda *_: self.fork(False)
                with self.assertRaises(Refuse):
                    invoke("--adopt", "101")
                isolated = state.read_bytes()
                self.assertEqual(json.loads(isolated)["phase"], "isolated")
                self.assertEqual(
                    json.loads(isolated)["volume_check"],
                    json.loads(first)["volume_check"],
                )
                self.host.calls.clear()
                with self.assertRaises(Refuse):
                    invoke("--plan-skip", "102")
                self.assertEqual(self.host.calls, [])
                with self.assertRaises(Refuse):
                    invoke("--adopt", "101")
                self.assertEqual(state.read_bytes(), isolated)
                self.assertEqual(self.host.calls, ["isolate"])
                self.assertEqual(self.host.store.calls, 0)
