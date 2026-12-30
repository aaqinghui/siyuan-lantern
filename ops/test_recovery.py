"""Offline interruptions, explicit review, malformed visibility and immutable asset checks."""

import copy
from types import SimpleNamespace
import stat
from unittest import TestCase
from unittest.mock import patch, Mock
from contract import canonical, sha, Refuse, release_record, PLUGIN
from controller import reconcile, recover, accept_review
from host import Host
from market import publish, Hermes
from test_release import (
    settled_fixture,
    fixture,
    supporting,
    Hub,
    Machine,
    V,
    RAW,
    PREVIOUS,
    OLD,
    IMAGE,
    SHA,
)
from test_revision import Visibility


class Interrupted(BaseException):
    pass


class Recovery(TestCase):
    def setUp(self):
        self.hub = Hub()
        self.host = Machine()
        self.state = settled_fixture(self.host)
        self.history = []

    def save(self, state):
        self.history.append(copy.deepcopy(state))

    def stop_at(self, phase):
        def interrupt(state):
            self.save(state)
            if state["phase"] == phase:
                raise Interrupted()

        with self.assertRaises(Interrupted):
            reconcile(self.hub, self.host, self.state, interrupt, 101)
        with self.assertRaises(Refuse):
            reconcile(self.hub, self.host, self.state, self.save, 101)
        self.assertEqual(self.host.store.calls, 0)

    def approve(self, action):
        path = Mock()
        path.lstat.return_value = SimpleNamespace(
            st_uid=0, st_mode=stat.S_IFREG | 0o600
        )
        review = dict(
            action=action,
            state_sha256=sha(canonical(self.state)),
            evidence_sha256="5" * 64,
            approved_at=100,
        )
        path.read_bytes.return_value = canonical(review)
        for name, t in ((action, 701), ("invalid", 100)):
            with self.assertRaises(Refuse):
                accept_review(path, self.state, name, self.save, now=t)
        accept_review(path, self.state, action, self.save, now=102)
        with self.assertRaises(Refuse):
            accept_review(path, self.state, action, self.save, now=102)
        return recover(self.hub, self.host, self.state, self.save, action)

    def test_crash_before_checkpoint_requires_old_program_first(self):
        self.stop_at("switching")
        with self.assertRaises(Refuse):
            self.approve("resume-target")
        self.approve("restore-previous")
        self.assertEqual(self.state["phase"], "rolled-back")
        self.approve("ack-rollback")
        self.assertEqual(self.state["phase"], "settled")
        self.assertEqual(self.state["quarantined"], [101])
        self.assertEqual(self.host.store.calls, 0)

    def test_resume_checkpoint_and_gate_after_interruption(self):
        for phase in ("checkpoint", "drilled", "switch-verified"):
            with self.subTest(phase=phase):
                self.setUp()
                self.stop_at(phase)
                self.approve("resume-target")
                self.assertEqual(self.state["phase"], "healthy")
                self.assertEqual(self.host.store.calls, 0)
                reconcile(self.hub, self.host, self.state, self.save, 101)
                self.assertEqual(self.host.store.calls, 1)
                self.assertLess(
                    self.host.calls.index("reopen"),
                    self.host.calls.index("business-" + IMAGE),
                )

    def test_incompatible_rollback_keeps_service_isolated(self):
        self.host.broken.update({"healthy-" + IMAGE, "rollback-capable-" + OLD})
        with self.assertRaises(Refuse):
            reconcile(self.hub, self.host, self.state, self.save, 101)
        self.assertNotIn("reopen", self.host.calls)
        self.assertNotIn("start-" + OLD, self.host.calls)
        self.assertEqual(self.state["phase"], "isolated")
        with self.assertRaises(Refuse):
            self.approve("restore-previous")
        self.assertNotIn("store-publish", self.host.calls)

    def test_restricted_retry_only_after_independent_review(self):
        self.host.store.unreachable = True
        with self.assertRaises(Refuse):
            reconcile(self.hub, self.host, self.state, self.save, 101)
        self.assertEqual(self.host.store.calls, 1)
        with self.assertRaises(Refuse):
            recover(self.hub, self.host, self.state, self.save, "retry-store")
        self.assertEqual(self.host.store.calls, 1)
        self.host.store.unreachable = False
        self.approve("retry-store")
        self.assertEqual(self.host.store.calls, 2)
        self.assertEqual(self.host.calls.count("checkpoint"), 1)

    def test_no_upload_after_post_open_or_archive_failure(self):
        for step in ("business-" + IMAGE, "drill", "evidence"):
            with self.subTest(step=step):
                self.setUp()
                self.host.broken.add(step)
                self.host.store.catalog = []
                with self.assertRaises(Refuse):
                    reconcile(
                        self.hub, self.host, {"phase": "adopt"}, self.save, 101, True
                    )
                self.assertEqual(self.host.store.calls, 0)
                if step.startswith("business"):
                    self.assertEqual(self.host.calls[-1], "isolate")

    def test_bad_gateway_cannot_claim_business_ready(self):
        system = object.__new__(Host)
        system.assert_running = lambda d: None
        system.get = lambda *args, **kwargs: b'{"Major":1}'
        with self.assertRaises(Refuse):
            system.business(IMAGE)

    def test_unknown_upload_survives_crash_without_resubmission(self):
        self.host.store.unreachable = True
        with self.assertRaises(Refuse):
            reconcile(self.hub, self.host, self.state, self.save, 101)
        for _ in range(2):
            with self.assertRaises(Refuse):
                reconcile(
                    self.hub, self.host, copy.deepcopy(self.state), self.save, 101
                )
        self.assertEqual(self.host.store.calls, 1)


class UntrustedBoundary(TestCase):
    def test_duplicate_asset_ids_extra_and_recomputed_wrong_manifest(self):
        release, data = fixture()
        parts = supporting(data)
        changed = copy.deepcopy(release)
        changed["assets"][1]["id"] = changed["assets"][0]["id"]
        with self.assertRaises(Refuse):
            release_record(changed, SHA, data, RAW, parts)
        changed = copy.deepcopy(release)
        changed["assets"].append(changed["assets"][0])
        with self.assertRaises(Refuse):
            release_record(changed, SHA, data, RAW, parts)
        changed = copy.deepcopy(release)
        parts["SHA256SUMS"] = b"fake\n"
        row = next(a for a in changed["assets"] if a["name"] == "SHA256SUMS")
        row.update(
            size=len(parts["SHA256SUMS"]), digest="sha256:" + sha(parts["SHA256SUMS"])
        )
        with self.assertRaises(Refuse):
            release_record(changed, SHA, data, RAW, parts)

    def test_pagination_visibility_and_malformed_result_are_zero_write(self):
        market = Hermes(
            {"origin": "https://example.invalid", "read_credential": "/nonexistent"}
        )
        v = {"version": V, "sha256": sha(RAW), "size": len(RAW)}
        good = {"name": PLUGIN, "latest": v, "versions": [v]}
        current = {
            "name": PLUGIN,
            "status": "update",
            "installed": PREVIOUS,
            "latest": v,
        }
        cases = [
            ({"plugins": [], "next": "cursor"}, {"results": []}),
            ({"plugins": []}, {"results": [current], "total": 2}),
            ({"plugins": [good, good]}, {"results": [current]}),
            ({"plugins": [{**good, "versions": [v, v]}]}, {"results": [current]}),
            ({"plugins": []}, {"results": [{**current, "status": "delisted"}]}),
            (
                {"plugins": []},
                {
                    "results": [
                        {"name": PLUGIN, "status": "unavailable", "installed": PREVIOUS}
                    ]
                },
            ),
            ({"plugins": []}, {"results": []}),
            ({"plugins": []}, {"results": [current, current]}),
            ({"plugins": [good]}, {"results": [{**current, "status": "current"}]}),
        ]
        for cat, updates in cases:
            with (
                patch.object(
                    market,
                    "request",
                    side_effect=lambda path, *_: canonical(
                        cat if path.endswith("catalog") else updates
                    ),
                ),
                patch.object(market, "upload") as post,
            ):
                with self.assertRaises(Refuse):
                    publish(market, Hub().fetch(101)[0], RAW, "publish")
                post.assert_not_called()

    def test_sighting_cannot_disappear_into_first_listing(self):
        row = (V, sha(RAW), "/download")
        store = Visibility([], [row])
        with patch.object(store, "rows", side_effect=[[], [row], [], []]):
            with self.assertRaises(Refuse):
                publish(store, Hub().fetch(101)[0], RAW, "publish")
        self.assertEqual(store.calls, 0)
