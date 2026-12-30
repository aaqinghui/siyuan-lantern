"""Simulate GitHub, immutable assets and registry records without using any account."""

import io
import os
from pathlib import Path
import runpy
import sys
import tarfile
import tempfile
from unittest import TestCase
from unittest.mock import patch
from contract import canonical, sha, REPO, Refuse
from github_release import (
    Github,
    assemble,
    production_receipt,
    private_package,
    draft_receipt,
)
from test_release import ROOT, RAW, V, SHA


class ProviderTests(TestCase):
    def test_pending_is_ordered_no_prereleases(self):
        sample = [
            dict(tag_name="v" + x, draft=False, prerelease=False, id=i)
            for i, x in enumerate(
                ["1.5.1", "1.4.9", "1.4.2", "1.4.3", "1.5.6-rc.1", "1.4.1"]
            )
        ]
        sample[2]["prerelease"] = True
        hub = Github()
        with patch.object(hub, "api", return_value=sample):
            self.assertEqual(hub.pending("1.4.1"), 3)
            self.assertIsNone(hub.pending("1.6.0"))

    def test_public_registry_blocked(self):
        row = {
            "name": "siyuan-lantern-runtime",
            "owner": {"login": "aaqinghui"},
            "visibility": "public",
        }
        with patch("github_release.run", return_value=canonical(row)):
            with self.assertRaises(Refuse):
                private_package()

    def test_both_image_id_formats_and_stable_attestation(self):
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
                    "EXPECTED_REPOSITORY_ID": "77",
                }
                images = {}
                with (
                    patch.dict(os.environ, env),
                    patch("github_release.private_package"),
                ):
                    for arch in ("arm64", "amd64"):
                        cfg = canonical({"architecture": arch})
                        digest = "sha256:" + sha(cfg)
                        image = "sha256:" + sha(("registry-" + arch).encode())
                        images[arch] = image
                        with tarfile.open(
                            "platform/artifacts/lantern-" + arch + ".tar", "w"
                        ) as t:
                            for name, data in (
                                ("config.json", cfg),
                                (
                                    "manifest.json",
                                    canonical([{"Config": "config.json"}]),
                                ),
                            ):
                                item = tarfile.TarInfo(name)
                                item.size = len(data)
                                t.addfile(item, io.BytesIO(data))
                        Path("platform/artifacts/sbom-" + arch + ".json").write_bytes(
                            canonical({"arch": arch})
                        )

                        def registry(*args):
                            if args[1:3] == ("image", "inspect"):
                                return canonical(
                                    [{"Id": digest}]
                                    if arch == "amd64"
                                    else [
                                        {
                                            "Id": image,
                                            "Descriptor": {
                                                "annotations": {"config.digest": digest}
                                            },
                                        }
                                    ]
                                )
                            if args[-1] == "--raw":
                                return canonical({"config": {"digest": digest}})
                            return canonical({"digest": image})

                        with (
                            patch("github_release.run", side_effect=registry),
                            patch.object(sys, "argv", ["push_image.py", arch]),
                        ):
                            runpy.run_path(str(ROOT / "ops/push_image.py"))

                    def join(*args):
                        if args[-1] == "--raw":
                            return canonical(
                                {
                                    "manifests": [
                                        {
                                            "platform": {
                                                "architecture": k,
                                                "os": "linux",
                                            },
                                            "digest": v,
                                        }
                                        for k, v in images.items()
                                    ]
                                }
                            )
                        return canonical({"digest": "sha256:" + "9" * 64})

                    with patch("github_release.run", side_effect=join):
                        assemble()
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
                                "repository": {"full_name": REPO, "id": 77},
                            }
                        )
                    )
                    verified = []

                    def provider(*args):
                        if args[1:3] == ("release", "view"):
                            return b"101"

                        if args[1] == "attestation":
                            verified.append(
                                (
                                    Path(args[3]).name,
                                    args[args.index("--signer-workflow") + 1],
                                )
                            )
                            return b""
                        if "git/ref/tags/" in args[-1]:
                            return canonical({"object": {"type": "commit", "sha": SHA}})
                        if "releases/assets/" in args[-1]:
                            return assets[args[-1].rsplit("/", 1)[1]]
                        return canonical(remote)

                    with patch("github_release.run", side_effect=provider):
                        remote.update(draft=True, immutable=False, published_at=None)
                        with patch.dict(os.environ, {"GITHUB_REF_NAME": "v" + V}):
                            draft_receipt()
                        remote.update(
                            draft=False, immutable=True, published_at="fixture"
                        )
                        production_receipt()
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
                        self.assertEqual(signed[2], RAW)
                        self.assertEqual(signed[0]["images"], images)
                        remote["assets"][0]["size"] += 1
                        remote["immutable"] = False
                        with self.assertRaises(Refuse):
                            hub.fetch(101)
            finally:
                os.chdir(here)
