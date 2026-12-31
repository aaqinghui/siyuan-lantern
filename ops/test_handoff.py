"""Exercise the protected stage and host CLI with synthetic, disposable inputs."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import handoff
from http.client import HTTPMessage
from deliver_event import Delivery
from contract import REPO, REPOSITORY_ID, Refuse, canonical, parse_json, sha
from push_image import join, records, stage
from registry import BASE, Registry, digest, index_bytes
from test_registry import approved, build_fixture
from test_release import RAW, SHA, V


class Handoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.root)
        Path("platform/artifacts").mkdir(parents=True)
        Path("platform/package.zip").write_bytes(RAW)
        Path("platform/package.json").write_bytes(canonical({"version": V}))
        self.binding = dict(repository=REPO, repository_id=REPOSITORY_ID,
                            tag="v" + V, commit=SHA, run_id=51, attempt=1, package=sha(RAW))
        self.metadata = self.root / "verified"
        for arch in handoff.ARCHES:
            build_fixture(arch)

    def test_exact_bytes_and_trusted_binding(self):
        for arch in handoff.ARCHES:
            config, layers, proof = stage(arch, SHA, self.metadata)
            row = parse_json((self.metadata / arch / "image.json").read_bytes())
            message = handoff.encode(self.binding, row, proof, config, layers)
            self.assertEqual(handoff.decode(message, self.binding, arch), (row, config, layers))
            for key, value in (("commit", "b" * 40), ("run_id", 52), ("attempt", 2),
                               ("package", "0" * 64), ("tag", "v0.5.3")):
                with self.assertRaises(Refuse):
                    handoff.decode(message, {**self.binding, key: value}, arch)
            for wrong in (message + b"!", message[:-1], message[:-1] + b"!",
                          handoff.encode(self.binding, row, dict(proof, tested_id="bad", manifest="e30="),
                                         config, layers)):
                with self.assertRaises(Refuse):
                    handoff.decode(wrong, self.binding, arch)

    def test_untrusted_zip_and_hosted_writes_rejected(self):
        path = Path("wrong.zip")
        for name in ("../image.age", "/image.age", "other", "image.age"):
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(name, handoff.MAGIC)
                if name == "image.age":
                    archive.writestr("extra", b"unsafe")
            with self.assertRaises(Refuse):
                handoff.read_archive(path, sha(path.read_bytes()))
        with patch.dict(os.environ, GITHUB_ACTIONS="true"), patch("registry.http.client.HTTPSConnection") as conn:
            for method in ("POST", "PUT", "DELETE"):
                with self.assertRaises(Refuse):
                    Registry("private.registry.test", "x" * 32).request(method, BASE + "blobs/uploads/")
            conn.assert_not_called()

    def test_hosted_event_can_only_write_its_distinct_namespace(self):
        event = Delivery("private.registry.test", "x" * 32)
        with patch.dict(os.environ, GITHUB_ACTIONS="true"), patch("registry.http.client.HTTPSConnection") as conn:
            with self.assertRaises(Refuse):
                event.request("POST", BASE + "blobs/uploads/", body=b"")
            conn.assert_not_called()
            reply = conn.return_value.getresponse.return_value
            reply.headers = HTTPMessage()
            reply.read.return_value = b""
            for verb, suffix, status in (("POST", "blobs/uploads/", 202),
                                         ("PUT", "manifests/dispatch-v1", 201)):
                reply.status = status
                self.assertEqual(event.request(verb, event.base + suffix, body=b"{}")[0], status)
            self.assertEqual(conn.return_value.request.call_count, 2)

    @unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "local age tools required")
    def test_sealed_pair_import_and_read_only_index(self):
        key = self.root / "ephemeral"
        # age 1.4 defaults to a hybrid identity. Test the receiver's X25519 format.
        opts = ["age-keygen"]
        if b"-pq=false" in subprocess.run(opts + ["--help"], capture_output=True).stderr:
            opts.append("-pq=false")
        subprocess.run(opts + ["-o", str(key)], check=True, capture_output=True)
        recipient = subprocess.check_output(["age-keygen", "-y", str(key)], text=True).strip()
        env = dict(GITHUB_ACTIONS="true", GITHUB_REPOSITORY=REPO, GITHUB_REPOSITORY_ID=str(REPOSITORY_ID),
                   GITHUB_SHA=SHA, GITHUB_EVENT_NAME="push", GITHUB_REF="refs/tags/v" + V,
                   GITHUB_REF_NAME="v" + V, GITHUB_REF_PROTECTED="true", GITHUB_ACTOR="aaqinghui",
                   GITHUB_TRIGGERING_ACTOR="aaqinghui", GITHUB_RUN_ID="51", GITHUB_RUN_ATTEMPT="1",
                   RUNNER_TEMP=str(self.root), RUNNER_ENVIRONMENT="github-hosted")
        artifacts = {}
        for ident, arch in enumerate(handoff.ARCHES, 1):
            with patch.dict(os.environ, env), patch("handoff.RECIPIENT", recipient):
                handoff.seal(arch)
            encrypted = self.metadata / "image.age"
            path = self.root / (arch + ".zip")
            with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=0) as out:
                out.write(encrypted, "image.age")
            encrypted.unlink()
            artifacts[arch] = dict(id=ident, sha256=sha(path.read_bytes()))
        trusted = self.root / "binding.json"
        trusted.write_bytes(canonical(dict(self.binding, artifacts=artifacts)))
        reg = approved()
        with patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True):
            with patch("handoff.configured", return_value=reg) as configure:
                original = path.read_bytes()
                path.write_bytes(original + b"!")
                with self.assertRaises(Refuse):
                    handoff.receive("import", trusted, self.root, key)
                configure.assert_not_called()
                path.write_bytes(original)
                result = handoff.receive("verify", trusted, self.root, key)
                configure.assert_not_called()
                imported = handoff.receive("import", trusted, self.root, key)
        self.assertEqual(imported, dict(result, mode="import"))
        self.assertEqual(imported["index"], digest(index_bytes(records(self.metadata, SHA))))
        reg.writes.clear()
        reg.reads.clear()
        join(reg, SHA, self.metadata)
        self.assertEqual(reg.writes, [])
        self.assertEqual(len(reg.reads), 9)  # /v2/, marker, marker config and six index objects
        reg.entries[BASE + "manifests/" + imported["index"]] = b"changed"
        with self.assertRaises(Refuse):
            join(reg, SHA, self.metadata)
        self.assertFalse(reg.writes)
