"""Regressions for irreversible store decisions, offline recovery and lost checkpoints."""

from __future__ import annotations
import copy
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch, Mock
import controller
from market import publish, Observations
from contract import Refuse, canonical, sha, CONTRACT
from controller import reconcile, recover, atomic
from test_release import Machine, Hub, PREVIOUS, RAW, V, OLD, IMAGE


class Breakpoint(BaseException):
    pass


def original():
    return {
        "version": PREVIOUS,
        "image": OLD,
        "data": 1,
        "contract": CONTRACT,
        "release": 90,
        "receipt": "2" * 64,
    }


class Observation(TestCase):
    def test_seen_at_adoption_never_republishes_even_after_restart(self):
        for new in (
            [],
            [(PREVIOUS, "8" * 64, "/download")],
            [(V, "9" * 64, "/download")],
        ):
            for permit in (True, False):
                for interrupt in (None, "switching", "switch-verified", "healthy"):
                    with self.subTest(permit=permit, new=new, interrupt=interrupt):
                        machine = Machine()
                        hub = Hub()
                        machine.store.catalog = [(V, sha(RAW), "/download")]
                        machine.store.first_listing = lambda v, h: permit
                        state = {"phase": "adopt"}
                        history = []

                        def save(s):
                            history.append(copy.deepcopy(s))
                            if s["phase"] == "switching":
                                machine.store.catalog = new.copy()
                            if s["phase"] == interrupt:
                                raise Breakpoint()

                        try:
                            reconcile(hub, machine, state, save, 101, adopt=True)
                        except (Refuse, Breakpoint):
                            pass
                        self.assertEqual(machine.store.calls, 0)
                        self.assertNotEqual(state["phase"], "settled")
                        if interrupt:
                            # A new adapter/host process has no in-memory observation history.
                            restarted = Machine()
                            restarted.store.catalog = new.copy()
                            restarted.store.first_listing = lambda v, h: permit
                            state = json.loads(canonical(history[-1]))
                            if state["phase"] != "healthy":
                                if interrupt == "switching":
                                    with self.assertRaises(Refuse):
                                        recover(
                                            hub,
                                            restarted,
                                            state,
                                            lambda s: None,
                                            "resume-target",
                                        )
                                    self.assertEqual(restarted.calls, [])
                                    state["last_review"] = {
                                        "action": "bind-first-point",
                                        "point_sha256": "7" * 64,
                                    }
                                    recover(
                                        None,
                                        restarted,
                                        state,
                                        lambda row: None,
                                        "bind-first-point",
                                    )
                                recover(
                                    hub,
                                    restarted,
                                    state,
                                    lambda row: None,
                                    "resume-target",
                                )
                            with self.assertRaises(Refuse):
                                reconcile(hub, restarted, state, lambda row: None, 101)
                            self.assertEqual(restarted.store.calls, 0)
                            self.assertNotIn("store-publish", restarted.calls)
                            self.assertNotEqual(state["phase"], "settled")

    def test_settled_replay_detects_withdrawal_without_reupload(self):
        machine = Machine()
        hub = Hub()
        state = {"phase": "adopt"}
        machine.store.catalog = [(V, sha(RAW), "/download")]
        reconcile(hub, machine, state, lambda s: None, 101, adopt=True)
        self.assertEqual(state["phase"], "settled")
        machine.store.catalog = []
        with self.assertRaises(Refuse):
            reconcile(hub, machine, state, lambda s: None, 101)
        self.assertNotEqual(state["phase"], "settled")
        self.assertEqual(machine.store.calls, 0)

    def test_no_side_effects_before_resume_evidence(self):
        hub = Hub()
        args = hub.fetch(101)
        for ref in (None, "bad", "3" * 64):
            state = {
                "phase": "switching",
                "active": original(),
                "rollback": original(),
                "backup_sha256": "a" * 64,
                "drill_sha256": "a" * 64,
                "candidate_recovery": {
                    "receipt": sha(args[-1]),
                    "backup_sha256": ref,
                    "drill_sha256": None,
                },
                "pending": {
                    "release": 101,
                    "image": IMAGE,
                    "receipt": sha(args[-1]),
                    "contract": CONTRACT,
                    "data": 1,
                    "version": V,
                },
            }
            machine = Machine()
            machine.broken.add("evidence")
            saved = []
            with self.assertRaises(Refuse):
                recover(hub, machine, state, saved.append, "resume-target")
            self.assertEqual(saved, [])
            self.assertTrue(
                all(call == "evidence" for call in machine.calls), machine.calls
            )

    def test_cli_offline_restore_and_ack(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            root.chmod(0o700)
            cfg = root / "host.json"
            state_path = root / "state.json"
            cfg.write_bytes(canonical({"repository_id": 77}))
            pending = {
                "release": 101,
                "image": IMAGE,
                "receipt": sha(Hub().fetch(101)[-1]),
                "contract": CONTRACT,
                "data": 1,
                "version": V,
            }
            state = {
                "phase": "switching",
                "active": original(),
                "pending": pending,
                "rollback": original(),
                "repository_id": 77,
                "rollback_recovery": {
                    "receipt": original()["receipt"],
                    "backup_sha256": "1" * 64,
                    "drill_sha256": "1" * 64,
                },
            }
            atomic(state_path, state)
            host = Machine()

            def approved(path, s, op, save, **ignored):
                s["last_review"] = {"action": op, "bound_state": sha(canonical(s))}
                save(s)

            with (
                patch.object(controller, "STATE", root),
                patch.object(controller, "SETTINGS", cfg),
                patch.object(controller, "Host", return_value=host),
                patch.object(
                    controller, "Github", side_effect=AssertionError("network used")
                ),
                patch.object(controller, "accept_review", side_effect=approved),
                patch.object(controller.os, "geteuid", return_value=0),
                patch.object(
                    Path, "stat", autospec=True, side_effect=self.local_stat(root)
                ),
                patch.object(
                    Path, "lstat", autospec=True, side_effect=self.local_stat(root)
                ),
            ):
                for action in ("restore-previous", "ack-rollback"):
                    with patch.object(
                        sys, "argv", ["controller.py", "--recover", action]
                    ):
                        controller.main()
            restored = json.loads(state_path.read_bytes())
            self.assertEqual(restored["phase"], "settled")
            self.assertEqual(restored["quarantined"], [101])
            self.assertEqual(host.store.calls, 0)

    @staticmethod
    def local_stat(root):
        stat = Path.stat

        def local(path, *a, **k):
            st = stat(path, *a, **k)
            if path == root or path == root / "state.json":
                from types import SimpleNamespace

                return SimpleNamespace(st_uid=os.geteuid(), st_mode=st.st_mode)
            return st

        return local


class HermesReceipts(TestCase):
    def test_witness_is_durable_with_and_without_first_listing_permission(self):
        m, _, _, receipt = Hub().fetch(101)
        meta = {**m, "release_id": 101, "receipt_sha256": sha(receipt)}
        current = (V, sha(RAW), "/download")
        for permit in (True, False):
            for later in (
                [],
                [(PREVIOUS, "4" * 64, "/download")],
                [(V, "5" * 64, "/download")],
            ):
                with (
                    self.subTest(permit=permit, later=later),
                    tempfile.TemporaryDirectory() as d,
                ):
                    directory = Path(d).resolve()
                    first = Machine().store
                    first.catalog = [current]
                    self.assertEqual(
                        publish(
                            first, meta, RAW, "preflight", Observations(directory, meta)
                        ),
                        "verified",
                    )
                    new = Machine().store
                    new.catalog = later.copy()
                    new.first_listing = lambda *_: permit
                    for mode in ("preflight", "publish", "verify"):
                        with self.assertRaises(Refuse):
                            publish(new, meta, RAW, mode, Observations(directory, meta))
                    self.assertEqual(new.calls, 0)
                    changed = {**meta, "release_id": 222}
                    with self.assertRaises(Refuse):
                        publish(
                            new,
                            changed,
                            RAW,
                            "publish",
                            Observations(directory, changed),
                        )
                    self.assertEqual(new.calls, 0)

    def test_one_sided_visibility_survives_lost_response(self):
        m, _, _, receipt = Hub().fetch(101)
        meta = {**m, "release_id": 101, "receipt_sha256": sha(receipt)}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            client = Machine().store
            client.catalog = [(V, sha(RAW), "/download")]
            with patch.object(
                client, "rows", side_effect=[client.catalog, TimeoutError()]
            ):
                with self.assertRaises(TimeoutError):
                    publish(client, meta, RAW, "preflight", Observations(root, meta))
            missing = Machine().store
            with self.assertRaises(Refuse):
                publish(missing, meta, RAW, "publish", Observations(root, meta))
            self.assertEqual(missing.calls, 0)

    def test_no_review_consumed_on_missing_point(self):
        # Test the real CLI branch, before it can connect to GitHub or consume approval.
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            state = {
                "phase": "switching",
                "repository_id": 77,
                "rollback_recovery": {
                    "receipt": original()["receipt"],
                    "backup_sha256": "1" * 64,
                    "drill_sha256": "1" * 64,
                },
                "active": original(),
                "rollback": original(),
                "pending": {
                    "release": 101,
                    "image": IMAGE,
                    "receipt": "7" * 64,
                    "version": V,
                    "contract": CONTRACT,
                    "data": 1,
                },
            }
            atomic(root / "state.json", state)
            before = (root / "state.json").read_bytes()
            cfg = root / "host.json"
            cfg.write_bytes(canonical({"repository_id": 77}))
            machine = Machine()
            with (
                patch.object(controller, "STATE", root),
                patch.object(controller, "SETTINGS", cfg),
                patch.object(controller, "Host", return_value=machine),
                patch.object(
                    controller, "Github", side_effect=AssertionError("network used")
                ),
                patch.object(
                    controller,
                    "accept_review",
                    side_effect=AssertionError("approval consumed"),
                ),
                patch.object(controller.os, "geteuid", return_value=0),
                patch.object(
                    Path,
                    "stat",
                    autospec=True,
                    side_effect=Observation.local_stat(root),
                ),
                patch.object(
                    Path,
                    "lstat",
                    autospec=True,
                    side_effect=Observation.local_stat(root),
                ),
                patch.object(
                    sys, "argv", ["controller.py", "--recover", "resume-target"]
                ),
            ):
                with self.assertRaisesRegex(Refuse, "missing pre-switch"):
                    controller.main()
            self.assertEqual((root / "state.json").read_bytes(), before)
            self.assertEqual(
                {p.name for p in root.iterdir()}, {"state.json", "host.json"}
            )
            self.assertEqual(machine.calls, [])

    def test_offline_release_identity_and_contract_must_match(self):
        previous = original()
        current = {
            "version": V,
            "image": IMAGE,
            "release": 101,
            "receipt": "7" * 64,
            "contract": CONTRACT,
            "data": 1,
        }
        for bad in (
            {"data": 2},
            {"contract": "other"},
            {"image": "mutable"},
            {"receipt": "bad"},
            {"version": V},
        ):
            old = {**previous, **bad}
            state = {
                "phase": "switching",
                "rollback": old,
                "active": old,
                "pending": current,
            }
            host = Machine()
            with self.assertRaises(Refuse):
                recover(None, host, state, lambda s: None, "restore-previous")
            self.assertEqual(host.calls, [])

    def test_approved_binding_is_read_only_until_explicit_resume(self):
        from types import SimpleNamespace
        import stat

        m = Machine()
        state = {
            "phase": "switching",
            "rollback": None,
            "pending": original(),
            "candidate_recovery": {
                "receipt": original()["receipt"],
                "backup_sha256": None,
                "drill_sha256": None,
            },
            "backup_sha256": None,
        }
        info = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=0)
        path = Mock()
        path.lstat.return_value = info
        approval = {
            "action": "bind-first-point",
            "state_sha256": sha(canonical(state)),
            "approved_at": 100,
            "point_sha256": "7" * 64,
            "evidence_sha256": "6" * 64,
        }
        path.read_bytes.return_value = canonical(approval)
        controller.accept_review(
            path, state, "bind-first-point", lambda s: None, now=102, host=m
        )
        recover(None, m, state, lambda s: None, "bind-first-point")
        self.assertEqual(state["candidate_recovery"]["backup_sha256"], "7" * 64)
        self.assertTrue(all(x == "evidence" for x in m.calls))
