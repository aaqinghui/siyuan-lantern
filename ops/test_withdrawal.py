"""Exercise permanent store withdrawal without any external access or real credentials."""

from __future__ import annotations
import copy
import io
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch
import zipfile
from contract import PLUGIN, Refuse, canonical, sha
from controller import reconcile, recover, accept_review
from market import Observations, Hermes, publish
from test_release import Hub, Machine, V, PREVIOUS, RAW, prior_fixture
import controller


def following(version):
    major, minor, patch_version = version.split(".")
    return f"{major}.{minor}.{int(patch_version) + 1}"


HIGH = following(V)
AFTER = following(HIGH)
PRIOR_BLOB = prior_fixture()[2]
PREV = {"version": PREVIOUS, "sha256": sha(PRIOR_BLOB)}


def row(version, digest=PREV["sha256"], size=len(PRIOR_BLOB)):
    return dict(version=version, sha256=digest, size=size)


def higher_zip():
    target = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(RAW)) as src, zipfile.ZipFile(target, "w") as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename == "plugin.json":
                data = canonical({**json.loads(data), "version": HIGH})
            dst.writestr(info, data)
    return target.getvalue()


class Releases(Hub):
    def fetch(self, rid):
        if rid == 101:
            return super().fetch(rid)
        assert rid == 102
        meta, _, _, _ = super().fetch(101)
        data = higher_zip()
        meta = {
            **meta,
            "previous": V,
            "version": HIGH,
            "sha256": sha(data),
            "commit": "8" * 40,
            "images": {**meta["images"], "amd64": "sha256:" + "8" * 64},
        }
        return (
            meta,
            canonical(meta),
            data,
            canonical({"release": rid, "package": sha(data)}),
        )


class Store(Hermes):
    def __init__(self):
        super().__init__(
            {"origin": "https://example.invalid", "read_credential": "/nonexistent"}
        )
        self.versions = []
        self.uploaded = []
        self.requests = []
        self.packages = {V: RAW, HIGH: higher_zip(), PREVIOUS: PRIOR_BLOB}
        self.lost = False

    def first_listing(self, v, digest):
        return True

    def request(self, path, limit, method="GET", body=None):
        if path.endswith("/catalog"):
            items = (
                []
                if not self.versions
                else [
                    dict(name=PLUGIN, latest=self.versions[0], versions=self.versions)
                ]
            )
            return canonical({"plugins": items})
        if path.endswith("/updates"):
            installed = json.loads(body)["installed"][0]["version"]
            self.requests.append(installed)
            item = dict(name=PLUGIN, installed=installed, status="unavailable")
            if self.versions:
                item.update(
                    latest=self.versions[0],
                    status="current"
                    if installed == self.versions[0]["version"]
                    else "update",
                )
            return canonical({"results": [item]})
        return self.packages[path.split("/")[-2]]

    def upload(self, raw):
        v = json.loads(zipfile.ZipFile(io.BytesIO(raw)).read("plugin.json"))["version"]
        self.uploaded.append(v)
        if not self.lost:
            self.versions.insert(0, row(v, sha(raw), len(raw)))
        return 0


class ListingTests(TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name).resolve()
        self.api = Releases()
        self.host = Machine()
        self.client = Store()
        self.target = row(V, sha(RAW), len(RAW))
        self.future = row(HIGH, sha(higher_zip()), len(higher_zip()))
        self.meta, _, _, receipt = self.api.fetch(101)
        self.meta.update(release_id=101, receipt_sha256=sha(receipt))

        def market(meta, payload, op):
            self.host.event("store-" + op)
            return publish(
                self.client, meta, payload, op, Observations(self.root, meta)
            )

        self.host.market = market
        self.state = {"phase": "adopt"}

    def save(self, data):
        self.saved = copy.deepcopy(data)

    def apply(self, rid=101, adopt=False):
        return reconcile(self.api, self.host, self.state, self.save, rid, adopt=adopt)

    def withdraw(self, base):
        view = Mock()
        view.lstat.return_value = type("Info", (), {"st_mode": 0o100600, "st_uid": 0})()
        view.read_bytes.return_value = canonical(
            {
                "action": "ack-withdrawal",
                "approved_at": 50,
                "state_sha256": sha(canonical(self.state)),
                "evidence_sha256": "d" * 64,
                "store_previous": base,
            }
        )
        accept_review(view, self.state, "ack-withdrawal", self.save, now=51)
        return recover(None, self.host, self.state, self.save, "ack-withdrawal")

    def test_only_history_survives_restart_and_regression(self):
        self.client.versions = [self.future, self.target, row(PREVIOUS)]
        with self.assertRaises(Refuse):
            self.host.market(self.meta, RAW, "preflight")
        self.client = Store()
        self.client.versions = [row(PREVIOUS)]
        with self.assertRaises(Refuse):
            self.host.market(self.meta, RAW, "publish")
        self.assertEqual(self.client.uploaded, [])
        self.assertTrue(Observations(self.root, self.meta).seen())

    def test_replacement_once_after_reviewed_withdrawal(self):
        self.client.versions = [self.target, row(PREVIOUS)]
        self.apply(adopt=True)
        self.client.versions = [row(PREVIOUS)]
        with self.assertRaises(Refuse):
            self.apply()
        self.assertEqual(self.state["phase"], "verifying")
        self.withdraw(PREV)
        self.assertEqual(self.state["phase"], "withdrawn")
        self.assertEqual(self.state["active"]["version"], V)
        self.assertEqual(self.client.uploaded, [])
        self.state = copy.deepcopy(self.saved)
        self.apply(102)
        self.apply(102)
        self.apply(101)
        self.assertEqual(self.state["phase"], "settled")
        self.assertEqual(self.client.uploaded, [HIGH])
        self.assertEqual(self.client.requests[-1], PREVIOUS)
        self.assertEqual(self.state["active"]["version"], HIGH)
        self.assertTrue(Observations(self.root, self.meta).seen())

    def test_unknown_publication_can_be_retired_without_blind_retry(self):
        self.client.versions = []
        self.client.lost = True
        with self.assertRaises(Refuse):
            self.apply(adopt=True)
        self.assertEqual(self.state["phase"], "publishing")
        self.client.versions = [row(PREVIOUS)]
        self.withdraw(PREV)
        self.client = Store()
        self.client.versions = [row(PREVIOUS)]
        with self.assertRaises(Refuse):
            self.host.market(self.meta, RAW, "publish")
        self.apply(102)
        self.apply(102)
        self.assertEqual(self.client.uploaded, [HIGH])

    def test_settled_poll_revalidates_even_when_no_new_release(self):
        self.client.versions = [self.target, row(PREVIOUS)]
        self.apply(adopt=True)
        self.client.versions = [row(PREVIOUS)]
        self.api.pending = Mock(return_value=None)
        with self.assertRaises(Refuse):
            controller.poll(self.api, self.host, self.state, self.save)
        self.assertEqual(self.state["phase"], "verifying")
        self.assertNotIn("store-publish", self.host.calls)

    def test_history_exact_observation_precedes_unavailable_updates(self):
        self.client.versions = [self.future, self.target, row(PREVIOUS)]
        original = self.client.request

        def segment(path, *args, **kwargs):
            if path.endswith("/updates"):
                raise TimeoutError()
            return original(path, *args, **kwargs)

        with (
            patch.object(self.client, "request", side_effect=segment),
            self.assertRaises(TimeoutError),
        ):
            self.host.market(self.meta, RAW, "preflight")
        self.assertTrue(Observations(self.root, self.meta).seen())
        self.client = Store()
        with self.assertRaises(Refuse):
            self.host.market(self.meta, RAW, "publish")
        self.assertEqual(self.client.uploaded, [])

    def test_rejected_history_is_not_a_grant_or_a_receipt(self):
        for malformed in (
            [self.future, self.target, self.target],
            [self.future, row(PREVIOUS), self.target],
        ):
            self.client.versions = malformed
            with self.assertRaises(Refuse):
                self.host.market(self.meta, RAW, "publish")
            self.assertFalse(Observations(self.root, self.meta).seen())
            self.assertEqual(self.client.uploaded, [])

    def test_no_automatic_ack_or_reissue_while_newer_is_waiting(self):
        self.client.versions = [self.target, row(PREVIOUS)]
        self.apply(adopt=True)
        self.client.versions = [row(PREVIOUS)]
        self.api.pending = Mock(return_value=None)
        with self.assertRaises(Refuse):
            controller.poll(self.api, self.host, self.state, self.save)
        self.api.pending = Mock(return_value=102)
        with self.assertRaises(Refuse):
            controller.poll(self.api, self.host, self.state, self.save)
        self.api.pending.assert_not_called()
        with self.assertRaises(Refuse):
            recover(None, self.host, self.state, self.save, "ack-withdrawal")
        with self.assertRaises(Refuse):
            self.withdraw({"version": PREVIOUS, "sha256": "c" * 64})
        self.assertEqual(self.state["phase"], "verifying")
        self.assertEqual(self.client.uploaded, [])
        self.withdraw(PREV)
        self.api.pending = Mock(return_value=None)
        self.assertIn(
            "blocked", controller.poll(self.api, self.host, self.state, self.save)
        )
        self.api.pending = Mock(return_value=102)
        controller.poll(self.api, self.host, self.state, self.save)
        self.api.pending = Mock(return_value=None)
        controller.poll(self.api, self.host, self.state, self.save)
        self.assertEqual(self.client.uploaded, [HIGH])

    def test_visible_release_cannot_be_acknowledged_or_reappear_after_ack(self):
        self.client.versions = [self.target, row(PREVIOUS)]
        self.apply(adopt=True)
        self.client.versions = [row(PREVIOUS)]
        with self.assertRaises(Refuse):
            self.apply()
        self.client.versions = [self.target, row(PREVIOUS)]
        with self.assertRaises(Refuse):
            self.withdraw(PREV)
        self.client.versions = [row(PREVIOUS)]
        self.withdraw(PREV)
        self.client.versions = [self.target, row(PREVIOUS)]
        with self.assertRaises(Refuse):
            self.apply(102)
        self.assertEqual(self.client.uploaded, [])
        self.assertEqual(self.state["phase"], "withdrawn")

    def test_null_store_base_requires_independent_new_first_listing(self):
        self.client.versions = [self.target]
        self.apply(adopt=True)
        self.client.versions = []
        with self.assertRaises(Refuse):
            self.apply()
        self.withdraw(None)
        with (
            patch.object(self.client, "first_listing", return_value=False),
            self.assertRaises(Refuse),
        ):
            self.apply(102)
        self.assertEqual(self.client.uploaded, [])
        self.apply(102)
        self.apply(102)
        self.assertEqual(self.client.uploaded, [HIGH])

    def test_service_rollback_after_withdrawal_preserves_marker_and_phase(self):
        self.client.versions = [self.target, row(PREVIOUS)]
        self.apply(adopt=True)
        self.client.versions = [row(PREVIOUS)]
        with self.assertRaises(Refuse):
            self.apply()
        self.withdraw(PREV)
        self.host.broken.add("healthy-sha256:" + "8" * 64)
        with self.assertRaises(Refuse):
            self.apply(102)
        self.assertEqual(self.state["phase"], "rolled-back")
        recover(None, self.host, self.state, self.save, "ack-rollback")
        self.assertEqual(self.state["phase"], "withdrawn")
        self.assertTrue(Observations(self.root, self.meta).seen())
        self.assertEqual(self.client.uploaded, [])

    def test_ack_requires_matching_history_and_explicit_prior(self):
        self.client.versions = [self.target, row(PREVIOUS)]
        self.apply(adopt=True)
        self.client.versions = [row(PREVIOUS)]
        with self.assertRaises(Refuse):
            self.apply()
        for invalid in [
            None,
            {"version": V, "sha256": sha(RAW)},
            {"version": PREVIOUS, "sha256": "e" * 64},
        ]:
            with self.subTest(base=invalid):
                with self.assertRaises(Refuse):
                    self.withdraw(invalid)
                self.assertEqual(self.state["phase"], "verifying")
                self.assertEqual(self.client.uploaded, [])
        self.withdraw(PREV)
        self.assertIn(self.meta["receipt_sha256"], self.state["store_seen"])
        self.assertIn(self.meta["receipt_sha256"], self.state["withdrawn_releases"])
        with self.assertRaises(Refuse):
            recover(None, self.host, self.state, self.save, "ack-withdrawal")
        self.assertEqual(self.client.uploaded, [])

    def test_retirement_cannot_authorize_another_service_predecessor(self):
        self.client.versions = [self.target, row(PREVIOUS)]
        self.apply(adopt=True)
        self.client.versions = [row(PREVIOUS)]
        with self.assertRaises(Refuse):
            self.apply()
        self.withdraw(PREV)
        m, b, p, r = self.api.fetch(102)
        with patch.object(
            self.api, "fetch", return_value=({**m, "previous": PREVIOUS}, b, p, r)
        ):
            with self.assertRaises(Refuse):
                self.apply(102)
        self.assertEqual(self.state["phase"], "withdrawn")
        self.assertNotIn("store-publish", self.host.calls)
        self.assertEqual(self.client.uploaded, [])

    def test_reappearance_in_history_after_higher_release_blocks_write(self):
        self.client.versions = [self.target, row(PREVIOUS)]
        self.apply(adopt=True)
        self.client.versions = [row(PREVIOUS)]
        with self.assertRaises(Refuse):
            self.apply()
        self.withdraw(PREV)
        self.apply(102)
        self.client.versions = [self.future, self.target, row(PREVIOUS)]
        with self.assertRaises(Refuse):
            self.apply(102)
        self.assertEqual(self.state["phase"], "verifying")
        self.assertEqual(self.client.uploaded, [HIGH])
