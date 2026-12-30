"""Offline release simulation, with synthetic GitHub objects and zero external requests."""

from __future__ import annotations
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from contract import (
    REPO,
    checksums,
    PLUGIN,
    CONTRACT,
    Refuse,
    canonical,
    sha,
    check_zip,
    release_record,
    require,
)
from controller import reconcile, atomic
from gate import approvals, SCOPES
from github_release import Github, production_receipt
from host import archive_point
from market import publish, Hermes

ROOT = Path(__file__).resolve().parents[1]
RAW = (ROOT / "platform/package.zip").read_bytes()
V = json.loads((ROOT / "platform/package.json").read_text())["version"]
PREVIOUS = json.loads((ROOT / "review/compatibility.json").read_text())["previous"]
SHA = "a" * 40
OLD = "sha256:" + "f" * 64
IMAGE = "sha256:" + "b" * 64


def supporting(data):
    extra = {"sbom-" + a + ".json": canonical({"arch": a}) for a in ("amd64", "arm64")}
    extra["SHA256SUMS"] = checksums({"release.json": data, "package.zip": RAW, **extra})
    return extra


def fixture():
    meta = dict(
        repository=REPO,
        commit=SHA,
        version=V,
        plugin=PLUGIN,
        sha256=sha(RAW),
        images={"amd64": IMAGE, "arm64": "sha256:" + "c" * 64},
        contract=CONTRACT,
        data=1,
        index="sha256:" + "d" * 64,
        previous=PREVIOUS,
        sbom={a: sha(canonical({"arch": a})) for a in ("amd64", "arm64")},
    )
    data = canonical(meta)
    release = dict(
        tag_name="v" + V,
        published_at="synthetic",
        immutable=True,
        draft=False,
        prerelease=False,
        id=101,
        assets=[
            dict(id=i, state="uploaded", name=k, digest="sha256:" + sha(b), size=len(b))
            for i, (k, b) in enumerate(
                [
                    ("package.zip", RAW),
                    ("release.json", data),
                    *supporting(data).items(),
                ],
                10,
            )
        ],
    )
    return release, data


def prior_fixture():
    # A real, distinct synthetic predecessor, including its own receipt and ZIP.
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(RAW)) as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            data = src.read(item)
            if item.filename == "plugin.json":
                data = canonical({**json.loads(data), "version": PREVIOUS})
            dst.writestr(item, data)
    blob = out.getvalue()
    _, raw = fixture()
    meta = {
        **json.loads(raw),
        "version": PREVIOUS,
        "previous": "0.5.0",
        "sha256": sha(blob),
        "images": {"amd64": OLD, "arm64": "sha256:" + "9" * 64},
        "commit": "6" * 40,
    }
    receipt = canonical({"id": 90, "version": PREVIOUS, "sha256": sha(blob)})
    return meta, canonical(meta), blob, receipt


def settled_fixture(host):
    meta, _, blob, receipt = prior_fixture()
    identity = {
        "version": PREVIOUS,
        "release": 90,
        "package": sha(blob),
        "commit": meta["commit"],
    }
    key = sha(receipt)
    host.store.catalog = [(PREVIOUS, sha(blob), "/previous")]
    return {
        "phase": "settled",
        "active": dict(
            version=PREVIOUS,
            image=OLD,
            contract=CONTRACT,
            data=1,
            release=90,
            receipt=key,
        ),
        "backup_sha256": "1" * 64,
        "drill_sha256": "1" * 64,
        "store_seen": {key: identity},
        "store_targets": {key: {**identity, "service_previous": "0.5.0"}},
    }


class Hub:
    def __init__(self):
        self.checks = 0
        self.changed = False

    def pending(self, current, quarantine=(), skipped=None):
        return {PREVIOUS: 101, V: 102}.get(current)

    def fetch(self, rid):
        if rid == 90:
            return prior_fixture()
        release, data = fixture()
        release["id"] = rid
        if self.changed and self.checks > 2:
            release["assets"][0]["id"] += 1
        meta, receipt = release_record(release, SHA, data, RAW, supporting(data))
        return meta, data, RAW, receipt

    def verify(self, *args):
        self.checks += 1


class SyntheticMarket:
    def __init__(self):
        self.catalog = []
        self.calls = 0
        self.lost = False
        self.unreachable = False
        self.corrupt = False
        self.updates = True

    def rows(self, which, previous=None):
        if which == "updates":
            require(previous in ("0.5.0", PREVIOUS), "previous version")
            if not self.updates and self.calls:
                return []
        return self.catalog.copy()

    def first_listing(self, v, digest):
        return v == V and digest == sha(RAW)

    def upload(self, data):
        self.calls += 1
        require(data == RAW, "wrong ZIP")
        if not self.unreachable:
            self.catalog = [(V, sha(data), "/download")]
        if self.lost or self.unreachable:
            raise subprocess.TimeoutExpired("simulation", 1)
        return 0

    def request(self, path, limit):
        if path == "/previous":
            return prior_fixture()[2]
        require(path == "/download", "wrong URL")
        return b"changed" if self.corrupt else RAW


class Machine:
    def __init__(self):
        self.calls = []
        self.broken = set()
        self.store = SyntheticMarket()

    def event(self, step):
        self.calls.append(step)
        if step in self.broken:
            raise Refuse("injected failure")

    def healthy(self, d):
        self.event("healthy-" + d)

    def market(self, m, p, op):
        self.event("store-" + op)
        return publish(self.store, m, p, op)

    def preflight(self, old, new):
        self.event("preflight")

    def evidence(self, ref):
        self.event("evidence")

    def rehearse(self, old, new, ref):
        self.event("drill")
        return ref

    def stop_known(self, allowed):
        self.event("stop-known")

    def rollback_capable(self, d):
        self.event("rollback-capable-" + d)

    def business(self, d):
        self.event("business-" + d)

    def isolate(self):
        self.event("isolate")

    def stop(self, d):
        self.event("stop-" + d)

    def inspect(self, d):
        self.event("inspect-" + d)

    def start(self, d):
        self.event("start-" + d)

    def reopen(self):
        self.event("reopen")

    def checkpoint(self, d):
        self.event("checkpoint")
        return "2" * 64


class Simulation(unittest.TestCase):
    def setUp(self):
        self.gh = Hub()
        self.host = Machine()
        self.state = settled_fixture(self.host)
        self.phases = []

    def apply(self, **opts):
        return reconcile(
            self.gh,
            self.host,
            self.state,
            lambda s: self.phases.append(s["phase"]),
            101,
            **opts,
        )

    def test_clean_rollout_and_replay(self):
        self.apply()
        self.assertEqual(
            self.phases,
            [
                "verifying",
                "settled",
                "switching",
                "checkpoint",
                "drilled",
                "switch-verified",
                "healthy",
                "publishing",
                "settled",
            ],
        )
        actions = self.host.calls
        self.assertLess(actions.index("checkpoint"), actions.index("start-" + IMAGE))
        self.assertLess(
            actions.index("healthy-" + IMAGE), actions.index("store-publish")
        )
        before = actions.copy()
        self.apply()
        self.assertEqual(actions[: len(before)], before)
        self.assertNotIn("store-publish", actions[len(before) :])
        self.assertEqual(actions[-1], "store-verify")
        self.assertEqual(self.host.store.calls, 1)

    def test_higher_version_never_moves_backwards(self):
        self.apply()
        before = self.host.calls.count("checkpoint")
        reconcile(self.gh, self.host, self.state, lambda s: None, 90)
        self.assertEqual(self.state["active"]["version"], V)
        self.assertEqual(self.host.calls.count("checkpoint"), before)
        self.assertEqual(self.host.store.calls, 1)

    def test_wrong_predecessor_and_replaced_release(self):
        self.state["active"]["version"] = "0.0.1"
        with self.assertRaises(Refuse):
            self.apply()
        self.assertFalse(self.host.calls)
        self.state["active"]["version"] = V
        with self.assertRaises(Refuse):
            self.apply()

    def test_no_backup_no_switch(self):
        self.host.broken.add("checkpoint")
        with self.assertRaises(Refuse):
            self.apply()
        self.assertNotIn("start-" + IMAGE, self.host.calls)
        self.assertIn("start-" + OLD, self.host.calls)
        self.assertEqual(self.state["phase"], "rolled-back")
        with self.assertRaises(Refuse):
            self.apply()

    def test_failed_health_returns_to_original_digest(self):
        self.host.broken.add("healthy-" + IMAGE)
        with self.assertRaises(Refuse):
            self.apply()
        self.assertEqual(
            self.host.calls[-5:],
            [
                "inspect-" + OLD,
                "start-" + OLD,
                "healthy-" + OLD,
                "reopen",
                "business-" + OLD,
            ],
        )
        self.assertNotIn("store-publish", self.host.calls)
        self.assertEqual(self.state["active"]["image"], OLD)

    def test_unclean_old_data_keeps_gate_closed(self):
        self.host.broken.add("inspect-" + OLD)
        with self.assertRaises(Refuse):
            self.apply()
        self.assertNotIn("reopen", self.host.calls)
        self.assertEqual(self.state["phase"], "isolated")

    def test_no_resources_no_stop(self):
        self.host.broken.add("preflight")
        with self.assertRaises(Refuse):
            self.apply()
        self.assertNotIn("isolate", self.host.calls)

    def test_release_changed_during_switch(self):
        self.gh.changed = True
        with self.assertRaises(Refuse):
            self.apply()
        self.assertEqual(self.state["phase"], "healthy")
        self.assertEqual(self.host.store.calls, 0)

    def test_unknown_market_outcome_does_not_repost(self):
        self.host.store.unreachable = True
        with self.assertRaises(Refuse):
            self.apply()
        with self.assertRaises(Refuse):
            self.apply()
        self.assertEqual(self.host.store.calls, 1)
        self.assertEqual(self.state["phase"], "publishing")
        self.host.store.unreachable = False
        with self.assertRaises(Refuse):
            self.apply(retry_store=True)
        self.state["last_review"] = {
            "action": "retry-store",
            "attempt": self.state["upload_attempt"],
        }
        self.apply(retry_store=True)
        self.assertEqual(self.host.calls.count("checkpoint"), 1)
        self.assertEqual(self.host.store.calls, 2)

    def test_lost_response_and_index_delay(self):
        self.host.store.lost = True
        self.host.store.updates = False
        with self.assertRaises(Refuse):
            self.apply()
        self.host.store.updates = True
        self.apply()
        self.assertEqual(self.host.store.calls, 1)
        self.assertEqual(self.state["phase"], "settled")

    def test_catalog_conflict_corrupt_download_and_future_version(self):
        for data in [
            [(V, "4" * 64, "/download")],
            [("99.0.0", sha(RAW), "/download")],
            [(V, sha(RAW), "/download")] * 2,
        ]:
            self.host.store.catalog = data
            with self.assertRaises(Refuse):
                self.apply()
        self.host.store.catalog = [(V, sha(RAW), "/download")]
        self.host.store.corrupt = True
        with self.assertRaises(Refuse):
            self.apply()
        self.assertNotIn("isolate", self.host.calls)

    def test_first_adoption_never_initializes_storage(self):
        self.state = {"phase": "adopt"}
        self.host.store.catalog = []
        self.apply(adopt=True)
        self.assertEqual(self.host.calls.count("checkpoint"), 1)
        self.assertIn("drill", self.host.calls)
        self.assertLess(
            self.host.calls.index("reopen"), self.host.calls.index("business-" + IMAGE)
        )
        self.assertLess(
            self.host.calls.index("business-" + IMAGE),
            self.host.calls.index("store-publish"),
        )
        with self.assertRaises(Refuse):
            self.apply(adopt=True)

    def test_unsigned_release_never_reaches_host(self):
        with patch.object(self.gh, "verify", side_effect=Refuse("unsigned")):
            with self.assertRaises(Refuse):
                self.apply()
        self.assertEqual(self.host.calls, [])


class Contracts(unittest.TestCase):
    def test_attestation_scope_and_source(self):
        args = Hub().fetch(101)
        with patch("github_release.run", return_value=b"") as commands:
            Github().verify(*args)
        self.assertEqual(commands.call_count, 4)
        for call in commands.call_args_list:
            self.assertIn("--deny-self-hosted-runners", call.args)
            self.assertIn("refs/tags/v" + V, call.args)
            self.assertIn(SHA, call.args)
        self.assertIn(REPO + "/.github/workflows/promote.yml", commands.call_args.args)

    def test_reject_prerelease_draft_edit_mutable_and_digest(self):
        for item in (
            {"draft": True},
            {"prerelease": True},
            {"immutable": False},
            {"published_at": None},
            {"tag_name": "v1.0.0-rc.1"},
            {"id": None},
            {"tag_name": "v01.2.3"},
        ):
            r, b = fixture()
            r.update(item)
            with self.assertRaises(Refuse):
                release_record(r, SHA, b, RAW, supporting(b))
        r, b = fixture()
        with self.assertRaises(Refuse):
            release_record(r, SHA, b, RAW + b"x", supporting(b))
        with self.assertRaises(Refuse):
            release_record(r, "c" * 40, b, RAW, supporting(b))
        r["assets"] *= 2
        with self.assertRaises(Refuse):
            release_record(r, SHA, b, RAW, supporting(b))

    def test_production_trigger_cannot_be_pr_or_draft(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "event")
            r, b = fixture()
            env = dict(
                GITHUB_REPOSITORY=REPO,
                GITHUB_EVENT_PATH=str(p),
                RUNNER_TEMP=d,
                EXPECTED_REPOSITORY_ID="77",
                GITHUB_SHA=SHA,
                GITHUB_REF="refs/tags/v" + V,
            )
            for typ, action, prerelease, draft in (
                ("pull_request", "published", False, False),
                ("release", "published", True, False),
                ("release", "published", False, True),
                ("release", "edited", False, False),
            ):
                r.update(prerelease=prerelease, draft=draft)
                p.write_bytes(
                    canonical(
                        {
                            "release": r,
                            "action": action,
                            "repository": {"full_name": REPO, "id": 77},
                        }
                    )
                )
                with (
                    patch.dict(os.environ, {**env, "GITHUB_EVENT_NAME": typ}),
                    patch("github_release.Github") as provider,
                ):
                    with self.assertRaises(Refuse):
                        production_receipt()
                    provider.assert_not_called()
            self.assertFalse(Path(d, "promotion.json").exists())

    def test_repacked_traversal_or_extra_file(self):
        with self.assertRaises(Refuse):
            check_zip(RAW, V, "0" * 64)
        for name in (
            "../x",
            "index.js.map",
            "kernel.js",
            "node_modules/deps",
            "x\\y",
            ".env",
        ):
            buf = io.BytesIO(RAW)
            with zipfile.ZipFile(buf, "a") as z:
                z.writestr(name, "sample")
            data = buf.getvalue()
            with self.assertRaises(Refuse):
                check_zip(data, V, sha(data))

    def test_pending_authorization_and_each_separate_scope(self):
        rights = dict(
            owner="Fixture",
            author="Fixture",
            license="synthetic",
            license_sha256=sha(b"t" * 100),
            contributions_sha256="a" * 64,
            approvals={s: None for s in SCOPES},
        )
        for scope in SCOPES:
            with self.assertRaises(Refuse):
                approvals(scope, rights, "2" * 64, {"author": "Fixture"}, b"t" * 100)
        rights["approvals"]["plugin"] = {
            "files_sha256": "2" * 64,
            "evidence_sha256": "3" * 64,
        }
        approvals("plugin", rights, "2" * 64, {"author": "Fixture"}, b"t" * 100)
        for scope in ("source", "store", "service", "distribution"):
            with self.assertRaises(Refuse):
                approvals(scope, rights, "2" * 64, {"author": "Fixture"}, b"t" * 100)
        with self.assertRaises(Refuse):
            approvals("plugin", rights, "4" * 64, {"author": "Fixture"}, b"t" * 100)

    def test_persistent_state_and_verified_copy(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            q = p / "archive"
            q.mkdir()
            f = p / "test.lamp"
            f.write_bytes(os.urandom(1024))
            key = archive_point(f, q)
            self.assertEqual(key, archive_point(f, q))
            (q / (key + ".lamp")).write_bytes(b"corruption")
            with self.assertRaises(Refuse):
                archive_point(f, q)
            atomic(p / "state.json", {"phase": "publishing"})
            self.assertEqual(
                json.loads((p / "state.json").read_text()), {"phase": "publishing"}
            )

    def test_catalog_adapter_uses_fixed_helper_and_verifies_origin(self):
        client = Hermes(
            {"origin": "https://example.invalid", "read_credential": "/nonexistent"}
        )
        latest = {"version": V, "sha256": sha(RAW), "size": len(RAW)}
        with patch.object(
            client,
            "request",
            return_value=canonical(
                {"plugins": [{"name": PLUGIN, "latest": latest, "versions": [latest]}]}
            ),
        ):
            self.assertEqual(
                client.rows("catalog"),
                [
                    (
                        V,
                        sha(RAW),
                        "/api/v1/plugins/" + PLUGIN + "/versions/" + V + "/download",
                        len(RAW),
                    )
                ],
            )
        with self.assertRaises(Refuse):
            client.request("https://other.invalid/d", 100)
        with patch("market.subprocess.run") as runner:
            client.upload(RAW)
            cmd = runner.call_args.args[0]
            self.assertEqual(
                cmd[:3], ["/bin/bash", "/opt/data/scripts/market-publish.sh", "--zip"]
            )
            self.assertEqual(runner.call_args.kwargs["env"]["REPO"], REPO)
            self.assertNotIn("--latest", cmd)
