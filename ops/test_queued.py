"""State-machine regressions, with fresh in-memory releases and a file-backed store journal."""

import copy
import json
from unittest import TestCase
from unittest.mock import Mock, patch
import controller
from contract import Refuse, canonical, sha
import test_withdrawal as f
from test_release import RAW, V, PREVIOUS

OLD_POINT = "a" * 64
NEW_POINT = "c" * 64


class Queued(TestCase):
    def setup_release(self):
        case = f.ListingTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.client.versions = [case.target, f.row(PREVIOUS)]
        case.host.checkpoint = lambda _: OLD_POINT
        case.apply(adopt=True)
        case.host.calls.clear()
        case.host.checkpoint = lambda _: NEW_POINT
        case.api.pending = Mock(return_value=102)
        return case

    def poll(self, case):
        return controller.poll(case.api, case.host, case.state, case.save)

    def restart(self, case):
        case.state = json.loads(canonical(case.saved))

    def test_queued_upgrade_cannot_hide_current_store_drift(self):
        for mode in ("reverted", "wrong-digest", "empty"):
            with self.subTest(mode=mode):
                c = self.setup_release()
                c.client.versions = {
                    "reverted": [f.row(PREVIOUS)],
                    "wrong-digest": [f.row(V, "4" * 64, len(RAW))],
                    "empty": [],
                }[mode]
                # Even a valid permission for the future package cannot bypass a broken current listing.
                c.client.first_listing = lambda *_: True
                with self.assertRaises(Refuse):
                    self.poll(c)
                self.restart(c)
                self.assertEqual(c.state["phase"], "verifying")
                self.assertEqual(c.state["active"]["version"], V)
                self.assertEqual(c.client.uploaded, [])
                self.assertNotIn("isolate", c.host.calls)
                c.api.pending.assert_not_called()
                with self.assertRaises(Refuse):
                    self.poll(c)
                self.assertEqual(c.client.uploaded, [])
                if mode == "wrong-digest":
                    with self.assertRaises(Refuse):
                        c.withdraw(f.PREV)
                    c.client.versions = [f.row(PREVIOUS)]
                c.withdraw(None if mode == "empty" else f.PREV)
                self.restart(c)
                self.poll(c)
                self.assertEqual(c.state["active"]["version"], f.HIGH)
                self.assertEqual(c.client.uploaded, [f.HIGH])
                self.assertEqual(c.state["phase"], "settled")

    def test_catalog_can_change_between_current_check_and_candidate_preflight(self):
        for fallback in ([f.row(V, "b" * 64, len(RAW))], [], [f.row(PREVIOUS)]):
            with self.subTest(fallback=fallback):
                c = self.setup_release()

                def queued(*args, client=c.client, rows=fallback):
                    client.versions = rows
                    return 102

                c.api.pending = queued
                with self.assertRaises(Refuse):
                    self.poll(c)
                self.assertEqual(c.client.uploaded, [])
                self.assertEqual(c.saved["phase"], "verifying")
                self.assertNotIn(sha(c.api.fetch(102)[-1]), c.saved["store_targets"])
                self.assertNotIn("isolate", c.host.calls)
                if fallback and fallback[0]["version"] == V:
                    with self.assertRaises(Refuse):
                        c.withdraw(f.PREV)
                    continue
                # Confirm the actual post-race catalog, restart and try the same
                # release ID. A failed read-only preflight never owned a predecessor.
                self.restart(c)
                reviewed = f.PREV if fallback else None
                c.withdraw(reviewed)
                self.restart(c)
                c.api.pending = Mock(return_value=102)
                if reviewed is None:
                    # A withdrawal review is not permission for a first listing.
                    c.client.first_listing = lambda *_: False
                    with self.assertRaisesRegex(Refuse, "first-listing"):
                        self.poll(c)
                    self.restart(c)
                    self.assertEqual(c.state["phase"], "withdrawn")
                    self.assertNotIn(
                        sha(c.api.fetch(102)[-1]), c.state["store_targets"]
                    )
                    self.assertEqual(c.client.uploaded, [])
                    self.assertNotIn("isolate", c.host.calls)
                    c.client.first_listing = lambda *_: True
                self.poll(c)
                self.restart(c)
                self.assertEqual(c.state["phase"], "settled")
                self.assertEqual(
                    c.state["store_targets"][c.state["active"]["receipt"]][
                        "store_previous"
                    ],
                    reviewed,
                )
                self.assertEqual(c.client.uploaded, [f.HIGH])
                c.api.pending = Mock(return_value=None)
                self.poll(c)
                self.assertEqual(c.client.uploaded, [f.HIGH])

    def test_seen_preflight_keeps_write_ban_but_never_pins_candidate(self):
        c = self.setup_release()
        key = sha(c.api.fetch(102)[-1])

        def race(*args):
            c.client.versions = [c.future, c.target]
            return 102

        c.api.pending = race
        with self.assertRaises(Refuse):
            self.poll(c)
        self.restart(c)
        self.assertIn(key, c.state["store_seen"])
        self.assertNotIn(key, c.state["store_targets"])
        self.assertNotIn("isolate", c.host.calls)
        c.client.versions = [f.row(PREVIOUS)]
        c.withdraw(f.PREV)
        self.restart(c)
        c.api.pending = Mock(return_value=102)
        with self.assertRaises(Refuse):
            self.poll(c)
        self.assertEqual(c.state["phase"], "withdrawn")
        self.assertIn(key, c.state["store_seen"])
        self.assertNotIn(key, c.state["store_targets"])
        self.assertEqual(c.client.uploaded, [])

    def test_candidate_binding_appears_in_same_saved_transition_as_switching(self):
        c = self.setup_release()
        key = sha(c.api.fetch(102)[-1])
        history = []

        def save(state):
            history.append(copy.deepcopy(state))

        c.save = save
        self.poll(c)
        first = next(
            i for i, s in enumerate(history) if key in s.get("store_targets", {})
        )
        self.assertEqual(history[first]["phase"], "switching")
        self.assertEqual(history[first]["pending"]["receipt"], key)
        self.assertEqual(
            history[first]["store_targets"][key]["store_previous"],
            {"version": V, "sha256": sha(RAW)},
        )
        self.assertFalse(
            any(key in s.get("store_targets", {}) for s in history[:first])
        )

    def test_checkpoint_or_drill_failure_restores_current_evidence(self):
        for fault in ("checkpoint", "drill"):
            with self.subTest(fault=fault):
                c = self.setup_release()
                if fault == "checkpoint":
                    c.host.checkpoint = Mock(side_effect=Refuse("checkpoint"))
                else:
                    c.host.broken.add("drill")
                with self.assertRaises(Refuse):
                    self.poll(c)
                self.restart(c)
                self.assertEqual(c.state["phase"], "rolled-back")
                self.assertEqual(c.client.uploaded, [])
                c.host.broken.clear()
                controller.recover(None, c.host, c.state, c.save, "ack-rollback")
                self.restart(c)
                c.api.pending = Mock(return_value=None)
                self.poll(c)
                self.assertEqual(c.state["phase"], "settled")
                self.assertEqual(c.state["backup_sha256"], OLD_POINT)
                self.assertEqual(c.state["drill_sha256"], OLD_POINT)
                self.assertEqual(c.state["quarantined"], [102])
                self.assertEqual(c.client.uploaded, [])
                self.publish_correction(c)

    def publish_correction(self, c):
        prior_fetch = c.api.fetch
        with patch.object(f, "HIGH", f.AFTER):
            blob = f.higher_zip()
            c.client.packages[f.AFTER] = blob

        def fetch(rid):
            if rid != 103:
                return prior_fetch(rid)
            m, _, _, _ = prior_fetch(102)
            m = {
                **m,
                "version": f.AFTER,
                "sha256": sha(blob),
                "commit": "9" * 40,
                "images": {**m["images"], "amd64": "sha256:" + "9" * 64},
            }
            return (
                m,
                canonical(m),
                blob,
                canonical({"release": 103, "package": sha(blob)}),
            )

        c.api.fetch = fetch
        c.api.pending = Mock(return_value=103)
        c.host.checkpoint = lambda _: "e" * 64
        self.poll(c)
        c.api.pending.assert_called_once_with(V, [102])
        self.restart(c)
        c.api.pending = Mock(return_value=None)
        self.poll(c)
        self.assertEqual(c.client.uploaded, [f.AFTER])
        self.assertEqual(c.state["active"]["release"], 103)
        self.assertEqual(c.state["backup_sha256"], "e" * 64)
        self.assertEqual(c.state["drill_sha256"], "e" * 64)

    def test_direct_selection_and_current_provider_outage_cannot_skip_verification(
        self,
    ):
        c = self.setup_release()
        fetched = []

        def unavailable(rid):
            fetched.append(rid)
            raise TimeoutError()

        with (
            patch.object(c.api, "fetch", side_effect=unavailable),
            self.assertRaises(TimeoutError),
        ):
            c.apply(102)
        self.assertEqual(fetched, [101])
        self.assertEqual(c.saved["phase"], "verifying")
        self.assertEqual(c.host.calls, [])
        self.restart(c)
        c.client.versions = []
        with self.assertRaises(Refuse):
            c.apply(102)
        self.assertEqual(c.client.uploaded, [])
        c.client.versions = [c.target]
        self.poll(c)
        self.assertEqual(c.state["phase"], "settled")
        self.assertEqual(c.state["active"]["release"], 101)

    def test_normal_upgrade_requires_bound_predecessor_at_every_write(self):
        c = self.setup_release()
        seen = []
        original = c.host.market

        def change_after_preflight(meta, raw, mode):
            if meta["version"] == f.HIGH:
                seen.append((mode, meta["store_previous"]))
                if mode == "publish":
                    c.client.versions = [f.row(V, "b" * 64, len(RAW))]
            return original(meta, raw, mode)

        c.host.market = change_after_preflight
        with self.assertRaises(Refuse):
            self.poll(c)
        self.assertEqual(c.client.uploaded, [])
        self.assertEqual(c.saved["phase"], "publishing")
        base = {"version": V, "sha256": sha(RAW)}
        self.assertEqual(seen, [("preflight", base), ("publish", base)])
        self.restart(c)
        self.assertEqual(
            c.state["store_targets"][c.state["active"]["receipt"]]["store_previous"],
            base,
        )
        with self.assertRaises(Refuse):
            self.poll(c)
        self.assertEqual(c.client.uploaded, [])

    def test_predecessor_blob_replacement_after_current_check_is_blocked(self):
        c = self.setup_release()

        def change(*args):
            c.client.packages[V] = b"untrusted"
            return 102

        c.api.pending = change
        with self.assertRaises(Refuse):
            self.poll(c)
        self.assertEqual(c.saved["phase"], "verifying")
        self.assertEqual(c.client.uploaded, [])
        self.assertNotIn("isolate", c.host.calls)

    def test_unbound_permission_cannot_authorize_an_ordinary_upgrade(self):
        c = self.setup_release()
        meta, _, blob, receipt = c.api.fetch(102)
        meta.update(release_id=102, receipt_sha256=sha(receipt))
        for rows in ([c.target], []):
            c.client.versions = rows
            with self.assertRaises(Refuse):
                c.host.market(meta, blob, "publish")
        self.assertEqual(c.client.uploaded, [])

    def test_pending_checkpoint_does_not_replace_active_and_is_not_reused(self):
        class Crash(BaseException):
            pass

        for stage in ("switching", "checkpoint", "drilled", "switch-verified"):
            with self.subTest(stage=stage):
                c = self.setup_release()
                old = copy.deepcopy(c.state["active"])

                def save(s):
                    c.saved = copy.deepcopy(s)
                    if s["phase"] == stage:
                        raise Crash()

                c.save = save
                with self.assertRaises(Crash):
                    self.poll(c)
                self.restart(c)
                self.assertEqual(
                    c.state["rollback_recovery"]["receipt"], old["receipt"]
                )
                self.assertEqual(
                    c.state["rollback_recovery"]["backup_sha256"], OLD_POINT
                )
                self.assertEqual(
                    c.state["candidate_recovery"]["receipt"],
                    c.state["pending"]["receipt"],
                )
                self.assertEqual(
                    c.state["backup_sha256"],
                    NEW_POINT if stage == "switch-verified" else OLD_POINT,
                )
                c.save = lambda s: setattr(c, "saved", copy.deepcopy(s))
                if stage == "switching":
                    prior = list(c.host.calls)
                    with self.assertRaises(Refuse):
                        controller.recover(
                            c.api, c.host, c.state, c.save, "resume-target"
                        )
                    self.assertEqual(c.host.calls, prior)
                controller.recover(None, c.host, c.state, c.save, "restore-previous")
                self.restart(c)
                controller.recover(None, c.host, c.state, c.save, "ack-rollback")
                self.restart(c)
                self.assertEqual(c.state["active"], old)
                self.assertEqual(c.state["backup_sha256"], OLD_POINT)
                self.assertEqual(c.state["drill_sha256"], OLD_POINT)
                c.api.pending = Mock(return_value=None)
                self.poll(c)
                self.assertEqual(c.state["phase"], "settled")
                self.assertFalse(c.client.uploaded)

    def test_wrong_owner_or_missing_old_point_blocks_ack(self):
        for bad in (
            None,
            {
                "receipt": "0" * 64,
                "backup_sha256": OLD_POINT,
                "drill_sha256": OLD_POINT,
            },
        ):
            c = self.setup_release()
            c.host.broken.add("drill")
            with self.assertRaises(Refuse):
                self.poll(c)
            self.restart(c)
            c.state["rollback_recovery"] = bad
            with self.assertRaises(Refuse):
                controller.recover(None, c.host, c.state, c.save, "ack-rollback")
            self.assertEqual(c.state["phase"], "rolled-back")
            self.assertEqual(c.client.uploaded, [])

    def test_repeated_failed_release_id_remains_quarantined(self):
        c = self.setup_release()
        c.host.broken.add("drill")
        with self.assertRaises(Refuse):
            self.poll(c)
        c.host.broken.clear()
        controller.recover(None, c.host, c.state, c.save, "ack-rollback")
        with self.assertRaises(Refuse):
            c.apply(102)
        self.assertEqual(c.state["active"]["version"], V)
        self.assertEqual(c.client.uploaded, [])
