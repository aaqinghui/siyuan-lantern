"""Private-OCI policy tests. These use only synthetic in-memory request handlers."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
import gzip
from http.client import HTTPMessage
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

from contract import REPO, REPOSITORY_ID, Refuse, canonical, registry_repository, sha
from host import Host
from push_image import image_bytes, join, stable_context, stage
from registry import (
    BASE, CHALLENGE, MARKER, Registry, TransportFailure, digest, manifest, marker,
)
from test_release import ROOT, RAW, SHA, V
from workflow_policy import others, promotion, workflow


def fixture(arch, compressed=True, bad_layer=False):
    layer = ("synthetic-" + arch).encode()
    cfg = canonical(
        {
            "architecture": arch,
            "os": "linux",
            "rootfs": {"type": "layers", "diff_ids": [digest(layer)]},
            "config": {"User": "10001:10001", "Entrypoint": ["/app/lantern"]},
        }
    )
    if bad_layer:
        layer += b"!"
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as tar:
        for name, raw in {
            "config.json": cfg,
            "layer.tar": gzip.compress(layer, mtime=0) if compressed else layer,
            "manifest.json": canonical(
                [{"Config": "config.json", "Layers": ["layer.tar"]}]
            ),
        }.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(raw)
            tar.addfile(entry, io.BytesIO(raw))
    return payload.getvalue()


def build_fixture(arch):
    p = Path("platform/artifacts")
    raw = fixture(arch)
    (p / ("lantern-" + arch + ".tar")).write_bytes(raw)
    config, _ = image_bytes(raw, arch)
    (p / ("tested-" + arch + ".sha256")).write_text(
        sha(raw) + "\n" + digest(config) + "\n"
    )
    (p / ("sbom-" + arch + ".json")).write_bytes(canonical({"arch": arch}))


class SimulatedRegistry(Registry):
    def __init__(self):
        super().__init__("private.registry.test", "x" * 32)
        self.entries = {}
        self.writes = []
        self.reads = []
        self.challenge = (401, {"WWW-Authenticate": CHALLENGE}, b"")
        self.faults = {}
        self.location = BASE + "blobs/uploads/abc-12?_state=test%3D%3D"

    def request(
        self, method, path, *, auth=True, body=None, media=None, limit=None,
        put_digest=None,
    ):
        if method in ("PUT", "POST"):
            self.writes.append((method, path))
        if auth and method == "GET":
            self.reads.append(path)
        if (auth, method, path) in self.faults:
            result = self.faults[auth, method, path]
            if isinstance(result, Exception):
                raise result
            return result
        if not auth:
            return self.challenge
        if path == "/v2/":
            return 200, {"Docker-Distribution-Api-Version": "registry/2.0"}, b"{}"
        if method == "GET":
            if path not in self.entries:
                if path.startswith(BASE + "blobs/"):
                    return 404, {}, canonical({"errors": [{
                        "code": "BLOB_UNKNOWN", "message": "blob unknown to registry",
                        "detail": path.split("/")[-1],
                    }]})
                return 404, {}, b""
            data = self.entries[path]
            return 200, {"Docker-Content-Digest": digest(data)}, data
        if method == "POST":
            return 202, {"Location": self.location}, b""
        if method == "PUT":
            if "/manifests/" in path:
                self.entries[path] = self.entries[
                    BASE + "manifests/" + digest(body)
                ] = body
            else:
                assert path.endswith("digest=" + digest(body))
                self.entries[BASE + "blobs/" + digest(body)] = body
            return 201, {"Docker-Content-Digest": digest(body)}, b""
        raise AssertionError("non-OCI request")


def approved():
    r = SimulatedRegistry()
    with patch.dict(os.environ, {}, clear=True):
        r.initialize_marker(r.host)
    r.writes.clear()
    r.reads.clear()
    return r


class PrivateRegistryTests(TestCase):
    def test_private_authority_is_not_inferred_from_a_package_name(self):
        for host in (
            None,
            "",
            "ghcr.io",
            "GHCR.IO",
            "hub.docker.com",
            "index.docker.io",
            "example.invalid",
            "a.test:443",
            "a.test/target",
            "u@one.test",
            "https://other.test",
            "127.0.0.1",
            "bad..name.test",
        ):
            with self.subTest(host=host), self.assertRaises(Refuse):
                registry_repository(host)
        c = dict(
            public_url="https://reader.test/",
            proxy_ip="192.0.2.1",
            hermes_container="store",
        )
        with self.assertRaises(Refuse):
            Host(c)
        with self.assertRaises(Refuse):
            Host(dict(c, registry_host="reader.test"))
        private = Host(dict(c, registry_host="images.test"))
        with patch("host.local", return_value=b"") as cmd:
            private.compose("sha256:" + "a" * 64, "ps")
            self.assertEqual(
                cmd.call_args.args[1]["LANTERN_IMAGE"],
                "images.test/siyuan-lantern-runtime@sha256:" + "a" * 64,
            )

    def test_404_or_missing_owner_marker_never_initializes_or_writes(self):
        r = SimulatedRegistry()
        with self.assertRaises(Refuse):
            r.check()
        with self.assertRaises(Refuse):
            r.publish(b"never", [b"send"])
        with (
            patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}),
            self.assertRaises(Refuse),
        ):
            r.initialize_marker(r.host)
        with self.assertRaises(Refuse):
            r.initialize_marker("other.test")
        self.assertFalse(r.writes)
        r = approved()
        r.entries[BASE + "manifests/" + MARKER] = marker("other.test")[1]
        with self.assertRaises(Refuse):
            r.check()
        self.assertFalse(r.writes)

    def test_open_challenge_redirect_hidden_or_inconsistent_read_is_zero_write(self):
        for status in (200, 301, 302, 307, 401, 403, 404, 500):
            with self.subTest(status=status):
                r = approved()
                r.challenge = status, {"WWW-Authenticate": "Bearer other"}, b""
                with self.assertRaises(Refuse):
                    r.check()
                self.assertFalse(r.writes)
        for status in (301, 401, 403, 404, 429, 500):
            r = approved()
            r.faults[True, "GET", BASE + "manifests/" + MARKER] = status, {}, b""
            with self.assertRaises(Refuse):
                r.check()
            self.assertFalse(r.writes)
        r = approved()
        r.faults[False, "GET", BASE + "blobs/" + digest(b"private")] = (200, {}, b"")
        with self.assertRaises(Refuse):
            r.publish(b"config", [b"private"])
        self.assertFalse(r.writes)

    def test_upload_session_never_follows_a_redirect_or_other_repository(self):
        for loc in (
            "https://other.test" + BASE + "blobs/uploads/id",
            "http://private.registry.test" + BASE + "blobs/uploads/id",
            "//private.registry.test" + BASE + "blobs/uploads/id",
            "/v2/other/blobs/uploads/id",
            BASE + "blobs/uploads/../blobs/secret",
            BASE + "blobs/uploads/id?digest=wrong",
            BASE + "blobs/uploads/id#ref",
            BASE + "blobs/uploads/id?_state=p%2Fsecret",
        ):
            with self.subTest(loc=loc):
                r = approved()
                r.location = loc
                with self.assertRaises(Refuse):
                    r.publish(b"config", [b"private"])
                self.assertEqual(r.writes, [("POST", BASE + "blobs/uploads/")])

    def test_blob_acknowledgement_loss_or_replacement_has_no_automatic_retry(self):
        for bad in (True, False):
            r = approved()
            if bad:
                r.faults[True, "POST", BASE + "blobs/uploads/"] = 503, {}, b""
            else:
                r.faults[True, "GET", BASE + "blobs/" + digest(b"cfg")] = (
                    200,
                    {"Docker-Content-Digest": digest(b"cfg")},
                    b"bad",
                )
            with self.assertRaises(Refuse):
                r.publish(b"cfg", [b"item"])
            self.assertEqual(sum(m == "POST" for m, _ in r.writes), 1 if bad else 0)
            self.assertFalse(any("/manifests/" in p for _, p in r.writes))

    def test_resume_only_missing_digests_and_read_each_payload_once(self):
        r = approved()
        config, first, second, third = b"cfg", b"first", b"second", b"third"
        layers = [first, second, third, first]
        for blob in (config, first, second):
            r.entries[BASE + "blobs/" + digest(blob)] = blob
        for attempt in range(2):
            r.writes.clear()
            r.reads.clear()
            self.assertEqual(r.publish(config, layers), manifest(config, layers))
            writes = [(m, p) for m, p in r.writes if "/blobs/" in p]
            self.assertEqual([m for m, _ in writes], ["POST", "PUT"] if not attempt else [])
            if not attempt:
                self.assertTrue(writes[-1][1].endswith("digest=" + digest(third)))
            for blob in (config, first, second, third):
                # A missing blob gets one 404 and one full readback.
                self.assertEqual(r.reads.count(BASE + "blobs/" + digest(blob)),
                                 1 + int(blob == third and not attempt))

    def test_miss_requires_authenticated_blob_unknown_only(self):
        path = BASE + "blobs/" + digest(b"cfg")
        missing = canonical({"errors": [{"code": "BLOB_UNKNOWN"}]})
        for reply in (
            TransportFailure("connection lost"), (404, {}, b""),
            (404, {}, canonical({"errors": [{"code": "DENIED"}]})),
            (404, {}, canonical({"errors": [{"code": "BLOB_UNKNOWN", "detail": "other"}]})),
            (404, {"WWW-Authenticate": CHALLENGE}, missing),
            (404, {"Docker-Content-Digest": digest(b"other")}, missing),
            (200, {"Docker-Content-Digest": digest(b"other")}, b"cfg"),
            *((code, {}, missing) for code in (301, 401, 403, 429, 500, 503)),
        ):
            r = approved()
            r.faults[True, "GET", path] = reply
            with self.assertRaises(Refuse):
                r.publish(b"cfg", [b"layer"])
            self.assertFalse(r.writes)

    def test_lost_put_probes_once_never_replays_and_requires_exact_content(self):
        for result in ("landed", "gateway", "missing", "changed", "denied"):
            r = approved()
            request = r.request
            path = BASE + "blobs/" + digest(b"layer")

            def interrupted(method, url, **kw):
                reply = request(method, url, **kw)
                if method == "PUT" and kw.get("body") == b"layer":
                    if result == "gateway":
                        return 504, {}, b""
                    if result == "missing":
                        del r.entries[path]
                    if result == "changed":
                        r.entries[path] = b"wrong"
                    if result == "denied":
                        return 403, {}, b""
                    raise TransportFailure("lost response")
                return reply

            with patch.object(r, "request", side_effect=interrupted):
                if result in ("landed", "gateway"):
                    self.assertEqual(r.publish(b"cfg", [b"layer"]), manifest(b"cfg", [b"layer"]))
                else:
                    with self.assertRaises(Refuse):
                        r.publish(b"cfg", [b"layer"])
                    self.assertFalse(any("/manifests/" in p for _, p in r.writes))
            self.assertEqual(r.reads.count(path), 1 if result == "denied" else 2)
            self.assertEqual(sum(m == "PUT" and p.endswith(digest(b"layer")) for m, p in r.writes), 1)
            if result == "missing":
                r.writes.clear()
                r.publish(b"cfg", [b"layer"])
                self.assertEqual(sum(m == "POST" for m, _ in r.writes), 1)

    def test_explicit_put_rejection_survives_body_timeout_and_concurrent_writer(self):
        layer = b"v" * 70000
        path = BASE + "blobs/" + digest(layer)
        for status, header in (
            (401, None), (403, None), (429, None), (201, digest(b"other")),
            (201, None), (503, digest(b"other")),
        ):
            r = approved()
            request = r.request

            def concurrent(method, url, **kw):
                if method == "PUT" and kw.get("body") == layer:
                    # Another runner stores identical bytes after our initial miss.
                    r.entries[path] = layer
                    return Registry.request(r, method, url, **kw)
                return request(method, url, **kw)

            with (
                self.subTest(status=status, header=header),
                patch.object(r, "request", side_effect=concurrent),
                patch("registry.http.client.HTTPSConnection") as connection,
                patch.dict(os.environ, GITHUB_ACTIONS="false"),  # simulated local import
            ):
                reply = connection.return_value.getresponse.return_value
                reply.status = status
                reply.headers = HTTPMessage()
                if header:
                    reply.headers["Docker-Content-Digest"] = header
                reply.read.side_effect = TimeoutError("body stalled after explicit reply")
                with self.assertRaises(Refuse) as result:
                    r.publish(b"cfg", [layer])
                self.assertNotIsInstance(result.exception, TransportFailure)
                reply.read.assert_not_called()
                self.assertEqual(r.reads.count(path), 1)
                self.assertFalse(any("/manifests/" in url for _, url in r.writes))

    def test_independent_architectures_can_overlap_and_share_verified_layers(self):
        left, right = approved(), approved()
        right.entries = left.entries
        both_builds = Barrier(2, timeout=5)

        def publish(client, arch, reverse):
            request = client.request
            path = BASE + "blobs/" + digest(arch)

            def overlap(method, url, **kw):
                if method == "GET" and url == path and kw.get("auth", True) and path not in client.entries:
                    both_builds.wait()
                return request(method, url, **kw)

            layers = [b"common-first", arch, b"common-last"]
            with patch.object(client, "request", side_effect=overlap):
                raw = client.publish(arch + b"cfg", layers, reverse=reverse)
            self.assertEqual(raw, manifest(arch + b"cfg", layers))

        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(publish, left, b"amd64", False)
            b = pool.submit(publish, right, b"arm64", True)
            a.result()
            b.result()
        self.assertEqual(sum(m == "POST" for m, _ in left.writes + right.writes), 6)

    def test_native_config_and_uncompressed_layer_identity(self):
        for arch in ("amd64", "arm64"):
            for compressed in (True, False):
                cfg, layers = image_bytes(fixture(arch, compressed), arch)
                self.assertEqual(
                    json.loads(cfg)["rootfs"]["diff_ids"],
                    [digest(gzip.decompress(layers[0]))],
                )
                with self.assertRaises(Refuse):
                    image_bytes(fixture(arch, compressed, True), arch)
        with self.assertRaises(Refuse):
            image_bytes(fixture("arm64"), "amd64")

    def test_measured_image_id_binds_config_or_complete_manifest(self):
        raw = fixture("amd64")
        cfg, layers = image_bytes(raw, "amd64")
        self.assertEqual(image_bytes(raw, "amd64", digest(cfg))[0], cfg)
        with self.assertRaises(Refuse):
            image_bytes(raw, "amd64", digest(b"unrelated image"))
        for bad in (False, True):
            desc = canonical(
                {
                    "schemaVersion": 2,
                    "config": {"digest": digest(cfg)},
                    "layers": [{"digest": digest(b"changed" if bad else layers[0])}],
                }
            )
            target = io.BytesIO(raw)
            with tarfile.open(fileobj=target, mode="a:") as out:
                entry = tarfile.TarInfo("blobs/sha256/" + sha(desc))
                entry.size = len(desc)
                out.addfile(entry, io.BytesIO(desc))
            if bad:
                with self.assertRaises(Refuse):
                    image_bytes(target.getvalue(), "amd64", digest(desc))
            else:
                self.assertEqual(
                    image_bytes(target.getvalue(), "amd64", digest(desc))[0], cfg
                )

    def test_export_swap_and_platform_metadata_drift_precede_all_writes(self):
        with tempfile.TemporaryDirectory() as d:
            previous = Path.cwd()
            os.chdir(d)
            try:
                Path("platform/artifacts").mkdir(parents=True)
                Path("platform/package.zip").write_bytes(RAW)
                r = approved()
                folder = Path("verified")
                for arch in ("amd64", "arm64"):
                    build_fixture(arch)
                path = Path("platform/artifacts/lantern-amd64.tar")
                path.write_bytes(path.read_bytes() + b"changed")
                with self.assertRaises(Refuse):
                    stage("amd64", SHA, folder)
                self.assertFalse(r.writes)
                build_fixture("amd64")
                for arch in ("amd64", "arm64"):
                    cfg, layers, _ = stage(arch, SHA, folder)
                    r.publish(cfg, layers)
                r.writes.clear()
                row_path = folder / "amd64/image.json"
                row = json.loads(row_path.read_bytes())
                for field, wrong in (
                    ("commit", "d" * 40),
                    ("config", digest(b"wrong")),
                    ("size", 1),
                    ("package", "0" * 64),
                    ("arch", "arm64"),
                    ("digest", digest(b"wrong")),
                    ("sbom", "0" * 64),
                ):
                    row_path.write_bytes(canonical({**row, field: wrong}))
                    with self.assertRaises(Refuse):
                        join(r, SHA, folder)
                    self.assertFalse(r.writes)
                    self.assertFalse((folder / "index").exists())
            finally:
                os.chdir(previous)

    def test_only_owner_protected_push_is_permitted(self):
        env = dict(
            GITHUB_REPOSITORY=REPO,
            GITHUB_REPOSITORY_ID=str(REPOSITORY_ID),
            GITHUB_SHA=SHA,
            GITHUB_EVENT_NAME="push",
            GITHUB_REF="refs/tags/v" + V,
            GITHUB_ACTOR="aaqinghui",
            GITHUB_TRIGGERING_ACTOR="aaqinghui",
            GITHUB_REF_PROTECTED="true",
        )
        self.assertEqual(stable_context(env), SHA)
        for key, value in (
            ("GITHUB_ACTOR", "other"),
            ("GITHUB_TRIGGERING_ACTOR", "other"),
            ("GITHUB_REF_PROTECTED", "false"),
            ("GITHUB_REF", "refs/heads/main"),
            ("GITHUB_REF", "refs/tags/v" + V + "-rc.1"),
            ("GITHUB_REPOSITORY", "other/fork"),
            ("GITHUB_REPOSITORY_ID", "0"),
            ("GITHUB_EVENT_NAME", "pull_request"),
        ):
            with self.subTest(key=key), self.assertRaises(Refuse):
                stable_context({**env, key: value})

    def test_public_workflows_never_get_package_permissions_or_image_artifacts(self):
        check, prepare, promote, archive = [
            workflow(name + ".yml")
            for name in ("check", "prepare", "promote", "collect-053")
        ]
        others(check, prepare, archive)
        promotion(promote)
        changed = copy.deepcopy(prepare)
        step = next(s for s in changed["jobs"]["image"]["steps"] if "upload-artifact@" in s.get("uses", ""))
        step["with"]["path"] = "platform/artifacts/*"
        with self.assertRaises(Refuse):
            others(check, changed, archive)
        policy = prepare["jobs"]["check"]["if"]
        self.assertIn("github.event.created", policy)
        self.assertIn("github.ref_protected", policy)
        for name in ("image", "index"):
            job = prepare["jobs"][name]
            uploads = [
                s
                for s in job["steps"]
                if "actions/upload-artifact@" in s.get("uses", "")
            ]
            if name == "image":
                self.assertEqual(uploads.pop(0)["with"]["path"], "${{ runner.temp }}/verified/image.age")
            self.assertEqual(len(uploads), 1)
            allowed = (
                [
                    "${{ runner.temp }}/verified/${{ matrix.arch }}/image.json",
                    "${{ runner.temp }}/verified/${{ matrix.arch }}/sbom-${{ matrix.arch }}.json",
                ]
                if name == "image"
                else ["${{ runner.temp }}/verified/index/oci.json"]
            )
            self.assertEqual(uploads[0]["with"]["path"].splitlines(), allowed)
        for label, change in (
            (
                "archive rerun",
                lambda a: a["jobs"]["archive"].update({"if": "always()"}),
            ),
            ("archive push", lambda a: a["on"].update(push={})),
            ("archive release", lambda a: a["on"].update(release={})),
            (
                "archive secrets",
                lambda a: a["jobs"]["archive"].update(secrets="inherit"),
            ),
            (
                "archive write",
                lambda a: a["jobs"]["archive"]["permissions"].update(contents="write"),
            ),
        ):
            modified = copy.deepcopy(archive)
            change(modified)
            with self.subTest(label=label), self.assertRaises(Refuse):
                others(check, prepare, modified)
        for name in ("image", "index", "draft", "check"):
            edited = copy.deepcopy(prepare)
            edited["jobs"][name]["steps"][-1]["env"] = {
                "EVENT": "${{ secrets.LANTERN_EVENT_PASSWORD }}"
            }
            with self.subTest(job=name), self.assertRaises(Refuse):
                others(check, edited, archive)
