"""Short, synthetic policy and state-transition regressions. No remote access."""

from __future__ import annotations
import copy
from http.client import HTTPMessage
import json
import os
import sys
from urllib.error import HTTPError
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import controller
from contract import CONTRACT, STORAGE, Refuse, canonical, release_record, sha
import host as adapter
import original
from test_release import (
    Hub,
    Machine,
    IMAGE,
    OLD,
    RAW,
    V,
    fixture,
    settled_fixture,
    supporting,
)


def witness(**changes):
    return {
        "Policy": "disabled",
        "ABI": "original-volumes-v1",
        "Contract": CONTRACT,
        "Install": "b" * 64,
        "Commit": "2" * 64,
        "Format": 1,
        "Claimed": True,
        "Sequence": 2,
        **changes,
    }


class Releases(Hub):
    def __init__(self):
        super().__init__()
        self.change = {}

    def fetch(self, rid):
        meta, _, blob, receipt = super().fetch(rid)
        meta.update(storage=STORAGE)
        meta.update(self.change.get(rid, {}))
        return meta, canonical(meta), blob, receipt

    def pending(self, current, quarantine=(), skipped=None):
        return None if current == V else 101


class OriginalMachine(Machine):
    no_backup = True

    def __init__(self):
        super().__init__()
        self.broken.update({"evidence", "drill", "checkpoint", "start-" + OLD})
        self.answer = lambda image, live: witness()

        self.history = {2: "2" * 64, 3: "7" * 64}
        self.anchors = []

    def preflight(self, old, new, *, adopt=False):
        self.event("adopt-preflight" if adopt else "preflight")

    def original(self, image, *, live, anchor=None):
        self.event(("live-" if live else "stopped-") + image)
        row = dict(self.answer(image, live))
        if anchor is not None:
            self.anchors.append(anchor)
            row.setdefault(
                "Anchor", {"Sequence": anchor, "Hash": self.history.get(anchor, "")}
            )
        return row


class ForwardOnly(unittest.TestCase):
    def setUp(self):
        self.api = Releases()
        self.host = OriginalMachine()
        self.state = settled_fixture(self.host)
        del self.state["backup_sha256"], self.state["drill_sha256"]
        self.state.update(
            backup_mode="disabled",
            volume_check={
                "receipt": self.state["active"]["receipt"],
                "proof": witness(),
            },
        )
        self.saved = []

    def save(self, row):
        self.saved.append(copy.deepcopy(row))

    def poll(self):
        return controller.poll(self.api, self.host, self.state, self.save)

    def adopt(self):
        self.host.store.catalog = []
        self.state = {"phase": "adopt"}
        return controller.reconcile(
            self.api, self.host, self.state, self.save, 101, adopt=True
        )

    def untouched(self):
        self.assertFalse(
            any(
                v == "isolate" or v.startswith(("stop-", "start-", "store-publish"))
                for v in self.host.calls
            )
        )
        self.assertEqual(self.host.store.calls, 0)

    def test_claimed_adoption_restart_and_store_retry(self):
        self.host.store.lost = True
        self.host.store.updates = False
        with self.assertRaises(Refuse):
            self.adopt()
        self.assertEqual(self.saved[-1]["phase"], "publishing")
        self.host.store.updates = True
        self.state = copy.deepcopy(self.saved[-1])
        self.poll()
        self.poll()
        self.assertEqual(self.host.store.calls, 1)
        self.assertEqual(self.state["phase"], "settled")
        self.assertIn("adopt-preflight", self.host.calls)
        self.assertEqual(self.state["backup_mode"], "disabled")
        self.assertFalse(
            any(v.startswith(("stop-", "start-", "isolate")) for v in self.host.calls)
        )
        self.assertNotIn("backup_sha256", self.state)
        self.assertNotIn("drill_sha256", self.state)

    def test_unclaimed_or_unknown_first_install_never_published(self):
        for bad in [
            witness(Claimed=False),
            witness(Sequence=0),
            witness(Format=True),
            witness(ABI="unknown"),
            {},
        ]:
            self.host.answer = lambda *_: bad
            with self.assertRaises(Refuse):
                self.adopt()
            self.untouched()
            self.assertEqual(self.saved, [])

    def test_signed_policy_and_direct_chain_required_before_stop(self):
        for old, changes in [
            (False, {"previous": "0.4.0"}),
            (False, {"storage": None}),
            (True, {"storage": None}),
            (False, {"storage": {**STORAGE, "migration": "required"}}),
            (False, {"storage": {**STORAGE, "data": True}}),
            (False, {"storage": {**STORAGE, "inspection": "next"}}),
            (True, {"images": {"amd64": IMAGE}}),
        ]:
            with self.subTest(old=old, changes=changes):
                self.setUp()
                self.api.change[90 if old else 101] = changes
                with self.assertRaises(Refuse):
                    self.poll()
                self.untouched()

    def test_commit_regression_fork_or_unknown_image_before_isolation(self):
        for proof in [
            witness(Sequence=1),
            witness(Install="9" * 64),
            witness(Commit="1" * 64),
            witness(Format=2),
            witness(Sequence=3),
            witness(Claimed=False),
        ]:
            self.setUp()
            self.host.answer = lambda d, live: proof if d == IMAGE else witness()
            with self.assertRaises(Refuse):
                self.poll()
            self.untouched()
            self.assertEqual(self.state["active"]["image"], OLD)

    def test_verified_transition_reopen_before_store_then_fresh_poll(self):
        self.host.answer = lambda d, live: witness(Sequence=3, Commit="7" * 64)
        self.poll()
        calls = self.host.calls
        self.assertEqual(
            [s["phase"] for s in self.saved],
            [
                "verifying",
                "verifying",  # persist the advanced, proven witness before market I/O
                "settled",
                "switching",
                "volumes-verified",
                "opening",
                "healthy",
                "publishing",
                "settled",
            ],
        )
        for image in (OLD, IMAGE):
            self.assertLess(calls.index("live-" + image), calls.index("isolate"))
            self.assertLess(calls.index("stop-" + OLD), calls.index("stopped-" + image))
            self.assertLess(
                calls.index("stopped-" + image), calls.index("start-" + IMAGE)
            )
            self.assertIn(
                "live-" + image,
                calls[calls.index("start-" + IMAGE) : calls.index("reopen")],
            )
        self.assertLess(calls.index("reopen"), calls.index("business-" + IMAGE))
        self.assertLess(calls.index("business-" + IMAGE), calls.index("store-publish"))
        self.assertEqual(self.state["volume_check"]["proof"]["Sequence"], 3)
        self.assertEqual(
            self.state["volume_check"]["receipt"], self.state["active"]["receipt"]
        )
        self.state = copy.deepcopy(self.saved[-1])
        self.poll()
        self.assertEqual(self.host.store.calls, 1)
        self.assertNotIn("checkpoint", calls)

    def test_fork_on_reopen_or_before_publish_is_durably_isolated(self):
        for failure in (
            "same",
            "higher",
            "identity",
            "rewind",
            "missing",
            "wrong_position",
            "bool",
            "malformed",
            "before_upload",
        ):
            with self.subTest(failure=failure):
                self.setUp()
                reads = []

                def answer(image, live):
                    if "reopen" not in self.host.calls:
                        return witness()
                    reads.append(image)
                    if failure == "before_upload" and len(reads) < 3:
                        return witness()
                    if failure in ("same", "before_upload"):
                        return witness(Commit="a" * 64)
                    if failure == "identity":
                        return witness(Install="1" * 64)
                    if failure == "rewind":
                        return witness(Sequence=1)
                    if failure == "malformed":
                        return witness(Claimed=False)
                    return witness(
                        Sequence=3,
                        Commit="7" * 64,
                        Anchor={
                            "higher": {"Sequence": 2, "Hash": "0" * 64},
                            "missing": None,
                            "bool": {"Sequence": True, "Hash": "2" * 64},
                            "wrong_position": {"Sequence": 1, "Hash": "2" * 64},
                        }[failure],
                    )

                self.host.answer = answer
                with self.assertRaises(Refuse):
                    self.poll()
                self.assertEqual(self.host.calls[-1], "isolate")
                self.assertEqual(self.host.store.calls, 0)
                self.assertEqual(self.saved[-1]["phase"], "isolated")
                self.assertEqual(self.saved[-1]["volume_check"]["proof"], witness())
                self.state = json.loads(canonical(self.saved[-1]))
                self.host.answer = lambda *_: witness()
                before = self.api.checks
                with self.assertRaises(Refuse):
                    self.poll()
                self.assertEqual(self.api.checks, before)
                self.assertEqual(self.host.store.calls, 0)
                self.assertNotIn("store-publish", self.host.calls)
                self.assertEqual(self.state["phase"], "isolated")

    def test_later_verified_business_writes_advance_the_floor(self):
        self.host.answer = lambda *_: (
            witness(Sequence=3, Commit="7" * 64)
            if "reopen" in self.host.calls
            else witness()
        )
        self.poll()
        self.assertEqual(
            self.state["volume_check"]["proof"], witness(Sequence=3, Commit="7" * 64)
        )
        self.assertIn(2, self.host.anchors)
        self.assertIn(3, self.host.anchors)
        self.assertEqual(self.host.store.calls, 1)
        self.state = copy.deepcopy(self.saved[-1])
        self.host.history[3] = "d" * 64
        self.host.answer = lambda *_: witness(Sequence=5, Commit="9" * 64)
        with self.assertRaises(Refuse):
            self.poll()
        self.assertEqual(self.state["phase"], "isolated")
        self.assertEqual(self.host.calls[-1], "isolate")
        self.assertEqual(self.host.store.calls, 1)

    def test_contradiction_during_regular_poll_persists_even_if_proxy_fails(self):
        self.host.answer = lambda *_: witness(Commit="e" * 64)
        self.host.broken.add("isolate")
        with self.assertRaises(Refuse):
            self.poll()
        self.assertEqual(self.saved[-1]["phase"], "isolated")
        self.assertNotIn("store-verify", self.host.calls)
        self.assertNotIn("stop-" + OLD, self.host.calls)
        self.assertEqual(self.host.store.calls, 0)

    def test_unknown_writes_or_start_failure_stay_isolated(self):
        for failure in (
            "stop-" + OLD,
            "stopped-" + IMAGE,
            "start-" + IMAGE,
            "healthy-" + IMAGE,
            "business-" + IMAGE,
            "reopen",
            "unexpected-write",
        ):
            with self.subTest(failure=failure):
                self.setUp()
                self.host.broken.add(failure)
                if failure == "unexpected-write":
                    self.host.answer = lambda *a: (
                        witness(Sequence=3)
                        if "start-" + IMAGE in self.host.calls
                        else witness()
                    )
                with self.assertRaises(Refuse):
                    self.poll()
                self.assertEqual(self.saved[-1]["phase"], "isolated")
                self.assertEqual(self.host.calls[-1], "isolate")
                self.assertNotIn("start-" + OLD, self.host.calls)
                self.assertEqual(self.host.store.calls, 0)
                self.state = copy.deepcopy(self.saved[-1])
                with self.assertRaises(Refuse):
                    self.poll()
                self.assertEqual(self.host.calls[-1], "isolate")
                for op in (
                    "resume-target",
                    "restore-previous",
                    "bind-first-point",
                    "ack-rollback",
                ):
                    with self.assertRaises(Refuse):
                        controller.recover(None, self.host, self.state, self.save, op)

    def test_gate_race_and_interruption_before_reopen(self):
        self.host.answer = lambda *a: (
            witness(Sequence=3) if "isolate" in self.host.calls else witness()
        )
        with self.assertRaises(Refuse):
            self.poll()
        self.assertNotIn("stop-" + OLD, self.host.calls)
        self.assertEqual(self.state["phase"], "isolated")
        self.setUp()
        self.poll()
        for snapshot in self.saved:
            if snapshot["phase"] in ("opening", "volumes-verified", "switching"):
                self.state = copy.deepcopy(snapshot)
                with self.assertRaises(Refuse):
                    self.poll()
                self.assertEqual(self.host.calls[-1], "isolate")

    def test_missing_configuration_mixed_evidence_and_withdrawn_predecessor(self):
        for key in ("volume_check", "backup_mode"):
            state = self.state.copy()
            del state[key]
            with self.assertRaises(Refuse):
                controller.poll(self.api, self.host, state, self.save)
        with self.assertRaises(Refuse):
            controller.poll(self.api, Machine(), self.state, self.save)
        with self.assertRaises(Refuse):
            original.persisted(self.host, dict(self.state, backup_sha256="a" * 64))
        self.assertEqual(self.saved, [])
        self.assertEqual(self.host.calls, [])
        receipt = self.state["active"]["receipt"]
        self.state.update(
            phase="withdrawn",
            withdrawn_releases={
                receipt: {
                    "identity": self.state["store_seen"][receipt],
                    "store_previous": None,
                }
            },
        )
        self.api.change[90] = {"storage": None}
        with self.assertRaises(Refuse):
            self.poll()
        self.untouched()

    def test_interrupted_opening_is_closed_before_any_online_lookup(self):
        from test_observation import Observation

        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            cfg = root / "host.json"
            cfg.write_bytes(canonical({"repository_id": 77, "backup_mode": "disabled"}))
            self.state.update(phase="opening", repository_id=77)
            controller.atomic(root / "state.json", self.state)
            stat = Observation.local_stat(root)
            with (
                patch.object(controller, "STATE", root),
                patch.object(controller, "SETTINGS", cfg),
                patch.object(controller, "Host", return_value=self.host),
                patch.object(
                    controller, "Github", side_effect=AssertionError("provider lookup")
                ),
                patch.object(controller.os, "geteuid", return_value=0),
                patch.object(controller.os, "umask"),
                patch.object(Path, "stat", autospec=True, side_effect=stat),
                patch.object(Path, "lstat", autospec=True, side_effect=stat),
                patch.object(sys, "argv", ["controller.py", "--require-no-backup"]),
            ):
                with self.assertRaisesRegex(Refuse, "interrupted forward"):
                    controller.main()
            self.assertEqual(self.host.calls, ["isolate"])
            self.assertEqual(json.loads((root / "state.json").read_bytes()), self.state)

    def test_first_plan_requires_explicit_configuration_before_pull(self):
        from test_observation import Observation

        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            cfg = root / "host.json"
            cfg.write_bytes(canonical({"repository_id": 77}))
            self.api.api = Mock(return_value={"id": 77})
            self.host.prepare_first = Mock()
            stat = Observation.local_stat(root)
            with (
                patch.object(controller, "STATE", root),
                patch.object(controller, "SETTINGS", cfg),
                patch.object(controller, "GATE", root / "maintenance"),
                patch.object(controller, "Host", return_value=self.host),
                patch.object(controller, "Github", return_value=self.api),
                patch.object(controller.os, "geteuid", return_value=0),
                patch.object(controller.os, "umask"),
                patch.object(Path, "stat", autospec=True, side_effect=stat),
                patch("builtins.print"),
            ):
                with patch.object(
                    sys, "argv", ["controller.py", "--prepare-first", "101"]
                ):
                    with self.assertRaises(Refuse):
                        controller.main()
                self.host.prepare_first.assert_not_called()
                cfg.write_bytes(
                    canonical({"repository_id": 77, "backup_mode": "disabled"})
                )
                for verb in ("--plan-first", "--prepare-first"):
                    with patch.object(
                        sys,
                        "argv",
                        ["controller.py", "--require-no-backup", verb, "101"],
                    ):
                        controller.main()
                self.host.prepare_first.assert_called_once_with(IMAGE)
                self.assertFalse((root / "state.json").exists())

    def test_release_record_rejects_changed_storage_and_accepts_legacy(self):
        release, raw = fixture()
        for storage in (STORAGE, None, {"migration": "required"}):
            meta = json.loads(raw)
            if storage is not None:
                meta["storage"] = storage
            data = canonical(meta)
            assets = {"release.json": data, "package.zip": RAW, **supporting(data)}
            for asset in release["assets"]:
                payload = assets[asset["name"]]
                asset.update(size=len(payload), digest="sha256:" + sha(payload))
            if storage not in (STORAGE, None):
                with self.assertRaises(Refuse):
                    release_record(release, meta["commit"], data, RAW, supporting(data))
            else:
                self.assertEqual(
                    release_record(
                        release, meta["commit"], data, RAW, supporting(data)
                    )[0],
                    meta,
                )


class RuntimePolicy(unittest.TestCase):
    def setUp(self):
        self.config = dict(
            backup_mode="disabled",
            registry_host="registry.example.org",
            public_url="https://lantern.example.org/",
            proxy_ip="192.0.2.4",
            hermes_container="synthetic",
        )
        self.host = adapter.Host(self.config)

    def test_restricted_inspectors_and_no_backup_actions(self):
        with patch("host.local", return_value=canonical(witness())) as proc:
            for live in (True, False):
                self.assertEqual(self.host.original(IMAGE, live=live), witness())
                args = proc.call_args.args[0]
                self.assertEqual(args.count("--mount"), 2)
                self.assertEqual(
                    args[-1], "-verify-live" if live else "-verify-stopped"
                )
                self.assertIn("--network=none", args)
                self.assertIn("--read-only", args)
                self.assertIn("--pull=never", args)
                self.assertEqual(
                    sum(
                        s.endswith(
                            ",readonly,bind-propagation=rprivate,bind-recursive=readonly"
                        )
                        for s in args
                    ),
                    2,
                )
                self.assertFalse(any("/backups" in s or "/mnt/" in s for s in args))
        for op in (
            lambda: self.host.evidence("e" * 64),
            lambda: self.host.rehearse(OLD, IMAGE, "e" * 64),
            lambda: self.host.checkpoint(IMAGE),
        ):
            with self.assertRaises(Refuse):
                op()
        for bad in ("", "none", False, None):
            with self.assertRaises(Refuse):
                adapter.Host({**self.config, "backup_mode": bad})

    def test_empty_first_install_rechecks_capacity_and_never_writes_volumes(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            self.host.volume_paths = Mock(return_value=(p,))
            self.host.rollback_capable = Mock()
            with (
                patch("host.check_memory") as mem,
                patch("host.local") as call,
                patch(
                    "host.shutil.disk_usage", return_value=Mock(free=4096 * adapter.MIB)
                ),
            ):
                self.host.prepare_first(IMAGE)
                self.assertEqual(mem.call_count, 2)
                self.assertTrue(all(c.args == (None,) for c in mem.call_args_list))
                self.assertEqual(call.call_count, 1)
                self.assertIn("pull", call.call_args.args[0])
                self.assertEqual(list(p.iterdir()), [])
                (p / "existing").touch()
                with self.assertRaises(Refuse):
                    self.host.prepare_first(IMAGE)
                self.assertEqual(call.call_count, 1)

    def test_adoption_credits_no_writer_before_or_after_pull(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "platform.db").touch()
            (root / "journal.db").touch()
            self.host.assert_running = Mock(return_value=55)
            self.host.volume_paths = Mock(return_value=(root,))
            self.host.image = Mock()
            self.host.rollback_capable = Mock()
            with (
                patch.multiple(adapter, DATA=root, GUARD=root),
                patch(
                    "host.shutil.disk_usage", return_value=Mock(free=4096 * adapter.MIB)
                ),
            ):
                for adopt, old, want in [
                    (True, IMAGE, None),
                    (False, IMAGE, None),
                    (False, OLD, 55),
                ]:
                    with self.subTest(adopt=adopt, old=old):
                        with (
                            patch("host.local", return_value=b"1") as local,
                            patch("host.check_memory") as memory,
                        ):
                            self.host.preflight(old, IMAGE, adopt=adopt)
                            self.assertEqual(
                                [c.args for c in memory.call_args_list],
                                [(want,), (want,)],
                            )
                            self.assertEqual(
                                sum("pull" in c.args[0] for c in local.call_args_list),
                                1,
                            )
                for capacities in ((415,), (416, 415), (416, 416)):
                    attempts = []

                    def sample(pid):
                        self.assertIsNone(pid)
                        n = capacities[len(attempts)]
                        attempts.append(n)
                        if not adapter.memory_headroom(n * adapter.MIB, None)[1]:
                            raise Refuse("insufficient memory headroom")

                    with (
                        patch("host.local", return_value=b"1") as local,
                        patch("host.check_memory", side_effect=sample),
                    ):
                        if min(capacities) < 416:
                            with self.assertRaises(Refuse):
                                self.host.preflight(IMAGE, IMAGE, adopt=True)
                        else:
                            self.host.preflight(IMAGE, IMAGE, adopt=True)
                        self.assertEqual(tuple(attempts), capacities)
                        self.assertEqual(
                            sum("pull" in c.args[0] for c in local.call_args_list),
                            int(len(capacities) == 2),
                        )

    def test_stop_requires_a_fresh_drained_response_under_the_gate(self):
        with tempfile.TemporaryDirectory() as root:
            marker = Path(root) / "maintenance"
            self.host.compose = Mock(return_value=b"")
            self.host.assert_running = Mock()
            with patch("host.GATE", marker), patch.object(self.host, "get") as get:
                with self.assertRaises(Refuse):
                    self.host.stop(IMAGE)
                marker.write_bytes(b"maintenance")
                get.return_value = b"not drained"
                with self.assertRaises(Refuse):
                    self.host.stop(IMAGE)
                self.host.compose.assert_not_called()
                get.return_value = b"ready"
                self.host.stop(IMAGE)
                self.assertIn("stop", self.host.compose.call_args_list[0].args)
                get.assert_called_with("readyz", admission="closed")

    def test_admission_header_and_marker_are_both_required_at_stop(self):
        self.host.assert_running = Mock(return_value=77)
        self.host.compose = Mock(return_value=b"")
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d) / "maintenance"
            marker.write_bytes(b"maintenance")
            with patch("host.GATE", marker):
                for admissions in (
                    [],
                    ["open"],
                    ["closed", "open"],
                    ["closed", "closed"],
                ):
                    headers = HTTPMessage()
                    for value in admissions:
                        headers.add_header("X-Lantern-Admission", value)
                    headers.add_header("X-Lantern-Backup-Mode", "disabled")
                    headers.add_header("X-Lantern-Contract", CONTRACT)
                    headers.add_header("Cache-Control", "no-store")
                    with patch.object(self.host.opener, "open") as opening:
                        r = opening.return_value.__enter__.return_value
                        r.status = 200
                        r.headers = headers
                        r.read.return_value = b"ready"
                        with self.assertRaises(Refuse):
                            self.host.stop(IMAGE)
                with patch.object(
                    self.host,
                    "get",
                    side_effect=lambda *a, **k: marker.unlink() or b"ready",
                ):
                    with self.assertRaises(Refuse):
                        self.host.stop(IMAGE)
                self.host.compose.assert_not_called()

    def test_original_uses_an_exact_readonly_decision_position(self):
        with patch("host.local", return_value=canonical(witness())) as call:
            self.host.original(IMAGE, live=True, anchor=17)
            self.assertEqual(
                call.call_args.args[0][-3:], ["-verify-live", "-witness-sequence", "17"]
            )
            for invalid in (False, 0, -1, 1 << 63, "17"):
                with self.assertRaises(Refuse):
                    self.host.original(IMAGE, live=False, anchor=invalid)
            self.assertEqual(call.call_count, 1)

    def test_nonroot_gateway_can_read_only_the_plain_marker(self):
        with tempfile.TemporaryDirectory() as root:
            file = Path(root).resolve() / "maintenance"
            with patch("host.GATE", file):
                self.host.get = Mock(
                    side_effect=HTTPError(
                        "https://test.invalid/",
                        503,
                        "closed",
                        {"X-Lantern-Maintenance": "closed"},
                        None,
                    )
                )
                previous = os.umask(0o077)
                try:
                    self.host.isolate()
                finally:
                    os.umask(previous)
                self.assertEqual(file.read_bytes(), b"maintenance")
                self.assertEqual(file.stat().st_mode & 0o777, 0o644)
                self.host.reopen()
                self.assertFalse(file.exists())

    def test_gate_and_mode_are_mandatory_on_running_container(self):
        self.host.image = Mock(return_value="instance")
        self.host.compose = Mock(return_value=b"c" * 64)
        row = {
            "State": {"Running": True, "Pid": 7},
            "Image": "instance",
            "Config": {
                "Env": [
                    "LANTERN_BACKUP_MODE=disabled",
                    "BACKUP_DIR=",
                    "LANTERN_GATE_DIR=/run/lantern-gate",
                ]
            },
            "Mounts": [
                {
                    "Type": "bind",
                    "Source": "/srv/lantern/" + src,
                    "Destination": dst,
                    "RW": rw,
                }
                for src, dst, rw in [
                    ("data", "/data", True),
                    ("guard", "/guard", True),
                    ("gate", "/run/lantern-gate", False),
                ]
            ],
        }
        with patch("host.local", side_effect=lambda *_: canonical([row])):
            self.assertEqual(self.host.assert_running(IMAGE), 7)
            row["Mounts"][-1]["RW"] = True
            with self.assertRaises(Refuse):
                self.host.assert_running(IMAGE)
            row["Mounts"][-1]["RW"] = False
            row["Config"]["Env"].pop()
            with self.assertRaises(Refuse):
                self.host.assert_running(IMAGE)
