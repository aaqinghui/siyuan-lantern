"""Simulate GitHub, immutable assets and registry records without using any account."""

import json
import os
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch
from contract import canonical, REPO, REPOSITORY_ID, Refuse, sha
from github_release import (
    Github,
    assemble,
    production_receipt,
    verify_candidate,
    draft_receipt,
)
from test_release import ROOT, RAW, V, SHA
from test_registry import SimulatedRegistry, build_fixture
from push_image import join, records, stage


class ProviderTests(TestCase):
    def test_pending_is_ordered_no_prereleases(self):
        sample = [
            dict(tag_name="v" + x, draft=False, prerelease=False, id=i + 1)
            for i, x in enumerate(
                ["1.5.1", "1.4.9", "1.4.2", "1.4.3", "1.5.6-rc.1", "1.4.1"]
            )
        ]
        sample[2]["prerelease"] = True
        hub = Github()
        with patch.object(hub, "api", return_value=sample):
            self.assertEqual(hub.pending("1.4.1"), 4)
            self.assertIsNone(hub.pending("1.6.0"))

    def test_private_index_and_stable_attestation(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            here = Path.cwd()
            os.chdir(d)
            try:
                (d / "platform/artifacts").mkdir(parents=True)
                (d / "review").mkdir()
                for f in (
                    "platform/package.json",
                    "platform/package.zip",
                    "review/compatibility.json",
                ):
                    Path(f).write_bytes((ROOT / f).read_bytes())
                env = {
                    "GITHUB_REPOSITORY": REPO,
                    "RUNNER_TEMP": str(d),
                    "GITHUB_REF": "refs/tags/v" + V,
                    "GITHUB_SHA": SHA,
                    "GITHUB_EVENT_NAME": "release",
                    "GITHUB_EVENT_PATH": str(d / "event.json"),
                    "EXPECTED_REPOSITORY_ID": str(REPOSITORY_ID),
                    "GITHUB_REPOSITORY_ID": str(REPOSITORY_ID),
                    "GITHUB_REF_PROTECTED": "true",
                    "GITHUB_ACTOR": "aaqinghui",
                    "GITHUB_TRIGGERING_ACTOR": "aaqinghui",
                    "GITHUB_OUTPUT": str(d / "out"),
                }
                with patch.dict(os.environ, env):
                    os.environ.pop("GITHUB_ACTIONS", None)
                    registry = SimulatedRegistry()
                    registry.initialize_marker(registry.host)
                    for arch in ("amd64", "arm64"):
                        build_fixture(arch)
                        cfg, layers, _ = stage(arch, SHA, d / "verified")
                        registry.publish(cfg, layers)
                    registry.join(records(d / "verified", SHA))
                    registry.writes.clear()
                    join(registry, SHA, d / "verified")
                    self.assertFalse(registry.writes)
                    assemble()
                    images = {
                        a: json.loads((d / "verified" / a / "image.json").read_bytes())[
                            "digest"
                        ]
                        for a in ("amd64", "arm64")
                    }
                    assets = {}
                    remote = {
                        "tag_name": "v" + V,
                        "id": 101,
                        "immutable": True,
                        "published_at": "fixture",
                        "draft": False,
                        "prerelease": False,
                        "assets": [],
                    }
                    for i, p in enumerate(sorted((d / "release").iterdir()), 1):
                        raw = p.read_bytes()
                        remote["assets"].append(
                            {
                                "id": i,
                                "name": p.name,
                                "state": "uploaded",
                                "digest": "sha256:" + sha(raw),
                                "size": len(raw),
                            }
                        )
                        assets[str(i)] = raw
                    Path("event.json").write_bytes(
                        canonical(
                            {
                                "action": "published",
                                "release": remote,
                                "sender": {"id": 152708106},
                                "repository": {
                                    "full_name": REPO,
                                    "id": REPOSITORY_ID,
                                    "owner": {"id": 152708106},
                                },
                            }
                        )
                    )
                    verified = []

                    def provider(*args):
                        if args[1:3] == ("release", "view"):
                            return b"101"

                        if args[-1].endswith("/environments/production"):
                            return canonical(
                                {
                                    "protection_rules": [{"type": "branch_policy"}],
                                    "deployment_branch_policy": {
                                        "protected_branches": False,
                                        "custom_branch_policies": True,
                                    },
                                }
                            )
                        if args[-1].endswith("/deployment-branch-policies"):
                            return canonical(
                                {
                                    "total_count": 1,
                                    "branch_policies": [{"type": "tag", "name": "v*"}],
                                }
                            )
                        if args[-1].endswith("/production/secrets?per_page=1"):
                            return canonical({"total_count": 0})
                        if "--slurp" in args:
                            return canonical(
                                [
                                    {
                                        "attestations": [
                                            {
                                                "repository_id": REPOSITORY_ID,
                                                "bundle_url": "https://example.invalid/bundle",
                                            }
                                        ]
                                    }
                                ]
                            )
                        if args[1] == "attestation":
                            verified.append(
                                (
                                    Path(args[3]).name,
                                    args[args.index("--signer-workflow") + 1],
                                )
                            )
                            return b""
                        if args[-1] == "repos/" + REPO:
                            return canonical(
                                {
                                    "id": REPOSITORY_ID,
                                    "full_name": REPO,
                                    "visibility": "public",
                                }
                            )
                        if "git/ref/tags/" in args[-1]:
                            return canonical({"object": {"type": "commit", "sha": SHA}})
                        if "releases/assets/" in args[-1]:
                            return assets[args[-1].rsplit("/", 1)[1]]
                        return canonical(remote)

                    with patch("github_release.run", side_effect=provider):
                        remote.update(draft=True, immutable=False, published_at=None)
                        with patch.dict(os.environ, {"GITHUB_REF_NAME": "v" + V}):
                            for asset_id, raw in assets.items():
                                assets[asset_id] = b"!" + raw[1:]
                                with self.assertRaises(Refuse):
                                    draft_receipt()
                                self.assertFalse((d / "draft-assets.json").exists())
                                assets[asset_id] = raw
                            draft_receipt()
                        with self.assertRaises(Refuse):
                            verify_candidate(101, "b" * 40, draft=True)
                        with self.assertRaises(Refuse):
                            verify_candidate(101, SHA, draft=False)
                        with self.assertRaises(Refuse):
                            verify_candidate(101, SHA, draft=True, imported=dict(
                                readback=True, commit=SHA, package="0"*64))
                        first = verify_candidate(101, SHA, draft=True)
                        self.assertEqual(len(verified), 3)
                        verified.clear()
                        remote.update(
                            draft=False, immutable=True, published_at="fixture"
                        )
                        with patch(
                            "release_check.check_approved_run", return_value=True
                        ):
                            production_receipt()
                        self.assertEqual((d / "out").read_text(), "sign=true\n")
                        self.assertEqual(
                            (d / "draft-assets.json").read_bytes(),
                            (d / "promotion.json").read_bytes(),
                        )
                        self.assertEqual(len(verified), 3)
                        hub = Github()
                        signed = hub.fetch(101)
                        hub.verify(*signed)
                        self.assertEqual(
                            (d / "promotion.json").read_bytes(), signed[-1]
                        )
                        self.assertEqual(len(verified), 7)
                        self.assertTrue(verified[-1][1].endswith("promote.yml"))
                        self.assertEqual(verify_candidate(101, SHA, draft=False), first)
                        self.assertEqual(len(verified), 11)
                        self.assertEqual(signed[2], RAW)
                        self.assertEqual(signed[0]["images"], images)
                        remote["assets"][0]["size"] += 1
                        remote["immutable"] = False
                        with self.assertRaises(Refuse):
                            hub.fetch(101)
            finally:
                os.chdir(here)
