"""One private OCI repository. HTTPS Basic only, never a fallback registry."""

from __future__ import annotations

import base64
import http.client
import os
from pathlib import Path
import re
import ssl
import time
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import (
    REPO,
    REPOSITORY_ID,
    RUNTIME_REPO,
    SHA,
    Refuse,
    canonical,
    parse_json,
    registry_repository,
    require,
    sha,
)

CONFIG = "application/vnd.oci.image.config.v1+json"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
INDEX = "application/vnd.oci.image.index.v1+json"
LAYER = "application/vnd.oci.image.layer.v1.tar+gzip"
BASE = "/v2/" + RUNTIME_REPO + "/"
CHALLENGE = 'Basic realm="lantern-oci"'
MAX_BLOB = 64 << 20
MAX_JSON = 1 << 20
PUBLISHER = "lantern-publisher"
MARKER = "private-check-v1"
CONTROL_TIMEOUT = 60
SEND_BLOCK = 64 << 10
MIN_TRANSFER_RATE = 8 << 10
MAX_TRANSFER_SECONDS = 1100


class TransportFailure(Refuse):
    """A write may have reached the registry even when its response was lost."""


def transfer_budget(size):
    """Separate fixed budgets for the PUT and its authenticated GET."""
    seconds = (size + MIN_TRANSFER_RATE - 1) // MIN_TRANSFER_RATE
    return min(MAX_TRANSFER_SECONDS, CONTROL_TIMEOUT + seconds)


def time_left(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TransportFailure("private transfer deadline expired; verify receipt first")
    return left


def payload_blocks(data, transport, deadline):
    # A single fixed-length PUT, not an OCI PATCH or a second upload attempt.
    # Bound every send and do not extend the deadline as progress is made.
    view = memoryview(data)
    for start in range(0, len(view), SEND_BLOCK):
        transport.settimeout(min(CONTROL_TIMEOUT, time_left(deadline)))
        yield view[start : start + SEND_BLOCK]


def digest(raw):
    return "sha256:" + sha(raw)


def check_blob_reply(code, headers, expected, *, reuse):
    received = headers.get("Docker-Content-Digest")
    require(
        not headers.get("WWW-Authenticate")
        and (
            (code == 201 and received == expected)
            or (
                reuse and (code == 408 or 500 <= code < 600)
                and received in (None, expected) and not headers.get("Location")
            )
        ),
        "blob acknowledgement rejected",
    )


def descriptor(media, raw):
    return {"mediaType": media, "digest": digest(raw), "size": len(raw)}


def manifest(config, layers):
    return canonical(
        {
            "schemaVersion": 2,
            "mediaType": MANIFEST,
            "config": descriptor(CONFIG, config),
            "layers": [descriptor(LAYER, layer) for layer in layers],
        }
    )


def marker(host):
    config = canonical(
        {
            "architecture": "amd64",
            "os": "linux",
            "config": {
                "Labels": {
                    "lantern.origin": registry_repository(host),
                    "lantern.owner": REPO,
                    "lantern.repository_id": str(REPOSITORY_ID),
                }
            },
            "rootfs": {"type": "layers", "diff_ids": []},
        }
    )
    return config, manifest(config, [])


def index_bytes(records):
    require(set(records) == {"amd64", "arm64"}, "both native platforms required")
    parts = []
    for arch in sorted(records):
        row = records[arch]
        require(
            row["arch"] == arch
            and re.fullmatch("sha256:" + SHA, row["digest"])
            and type(row["size"]) is int
            and 0 < row["size"] <= MAX_JSON,
            "invalid platform descriptor",
        )
        parts.append(
            {
                "mediaType": MANIFEST,
                "digest": row["digest"],
                "size": row["size"],
                "platform": {"os": "linux", "architecture": arch},
            }
        )
    require(parts[0]["digest"] != parts[1]["digest"], "duplicate platform")
    return canonical({"schemaVersion": 2, "mediaType": INDEX, "manifests": parts})


class Registry:
    base = BASE
    user = PUBLISHER

    def __init__(self, host, password):
        self.repository = registry_repository(host)
        self.host = host
        require(
            isinstance(password, str) and re.fullmatch(r"[!-~]{24,72}", password),
            "missing protected publisher credential",
        )
        self._authorization = (
            "Basic " + base64.b64encode((self.user + ":" + password).encode()).decode()
        )
        self.context = ssl.create_default_context()
        self._checked = False

    def request(
        self, method, path, *, auth=True, body=None, media=None, limit=MAX_JSON,
        put_digest=None,
    ):
        require(path == "/v2/" or path.startswith(self.base), "wrong repository")
        if self.base == BASE and os.environ.get("GITHUB_ACTIONS") == "true":
            require(method in ("HEAD", "GET"), "hosted image writes forbidden")
        headers = {
            "Accept": MANIFEST + ", " + INDEX + ", */*",
            "Accept-Encoding": "identity",
        }
        if auth:
            headers["Authorization"] = self._authorization
        if media:
            headers["Content-Type"] = media
        # No proxy, redirect, challenge callback, credentials in argv, or verbose errors.
        conn = http.client.HTTPSConnection(
            self.host, timeout=CONTROL_TIMEOUT, context=self.context
        )
        deadline = None
        try:
            if (
                method == "PUT"
                and auth
                and path.startswith(self.base + "blobs/uploads/")
                and media == "application/octet-stream"
                and isinstance(body, bytes)
                and len(body) > SEND_BLOCK
            ):
                require(len(body) <= MAX_BLOB, "invalid OCI blob size")
                # Connect (including TLS) under the ordinary control timeout.
                conn.connect()
                transport = conn.sock
                deadline = time.monotonic() + transfer_budget(len(body))
                headers["Content-Length"] = str(len(body))
                body = payload_blocks(body, transport, deadline)
            conn.request(method, path, body=body, headers=headers)
            if deadline is not None:
                # The kernel may still have queued payload bytes when send returns.
                transport.settimeout(time_left(deadline))
            read_blob = (
                method == "GET" and auth and path.startswith(self.base + "blobs/")
                and limit > SEND_BLOCK
            )
            if read_blob:
                transport = conn.sock
                deadline = time.monotonic() + transfer_budget(limit)
            response = conn.getresponse()
            fields = response.headers
            for field in ("Location", "Docker-Content-Digest", "WWW-Authenticate"):
                require(
                    len(fields.get_all(field, [])) <= 1, "ambiguous registry response"
                )
            if put_digest is not None:
                # A refusal is final even if the deadline expires now or the
                # response body stalls while another runner writes this blob.
                check_blob_reply(response.status, fields, put_digest, reuse=True)
            if read_blob and response.status == 200:
                # A socket timeout limits inactivity, not a slow, steady stream.
                # read1 returns after at most one underlying read per iteration.
                buf = bytearray()
                while len(buf) <= limit and not response.isclosed():
                    transport.settimeout(min(CONTROL_TIMEOUT, time_left(deadline)))
                    block = response.read1(min(SEND_BLOCK, limit + 1 - len(buf)))
                    if not block:
                        break
                    buf.extend(block)
                data = bytes(buf)
            else:
                if deadline is not None:
                    transport.settimeout(min(CONTROL_TIMEOUT, time_left(deadline)))
                data = response.read(limit + 1)
            if deadline is not None:
                time_left(deadline)
            require(len(data) <= limit, "registry response too large")
            return response.status, fields, data
        except ssl.SSLCertVerificationError:
            raise Refuse("private registry certificate rejected") from None
        except (OSError, http.client.HTTPException):
            raise TransportFailure("private registry transport failed") from None
        finally:
            conn.close()

    def denied(self, path):
        for verb in ("HEAD", "GET"):
            status, headers, _ = self.request(verb, path, auth=False, limit=4096)
            require(
                status == 401 and headers.get("WWW-Authenticate") == CHALLENGE,
                "private registry challenge required",
            )

    def get(self, path, expected, limit=MAX_JSON):
        self.denied(path)
        code, headers, data = self.request("GET", path, limit=limit)
        require(
            code == 200
            and digest(data) == expected == headers.get("Docker-Content-Digest"),
            "registry readback mismatch",
        )
        return data

    def check(self):
        self._checked = False
        self.denied("/v2/")
        self.denied(BASE + "tags/list")
        code, headers, _ = self.request("GET", "/v2/")
        require(
            code == 200
            and headers.get("Docker-Distribution-Api-Version") == "registry/2.0",
            "authenticated registry unavailable",
        )
        config, raw = marker(self.host)
        require(
            self.get(BASE + "manifests/" + MARKER, digest(raw)) == raw,
            "private repository marker missing",
        )
        require(
            self.get(BASE + "blobs/" + digest(config), digest(config)) == config,
            "wrong private repository owner binding",
        )
        self._checked = True

    def _upload_path(self, location, expected):
        require(
            isinstance(location, str)
            and location.isascii()
            and not re.search(r"[\s\\#\x00-\x1f\x7f]", location),
            "bad upload location",
        )
        u = urlsplit(location)
        require(
            (not u.scheme and not u.netloc and location.startswith(self.base))
            or (u.scheme == "https" and u.netloc == self.host),
            "cross-origin upload refused",
        )
        require(
            re.fullmatch(
                re.escape(self.base) + r"blobs/uploads/[a-zA-Z0-9_-]{1,128}", u.path
            )
            and (
                not u.query
                or re.fullmatch(r"_state=[a-zA-Z0-9_-]{1,8192}(?:%3D|=){0,2}", u.query)
            ),
            "unexpected upload session",
        )
        return u.path + "?" + (u.query + "&" if u.query else "") + "digest=" + expected

    def _present(self, path, expected, data):
        # publish() has already challenged every destination anonymously.
        # A single authenticated GET both detects and verifies an existing blob.
        code, headers, raw = self.request("GET", path, limit=max(4096, len(data)))
        if code == 404:
            try:
                payload = parse_json(raw) if len(raw) <= 4096 else None
            except ValueError:
                raise Refuse("invalid registry miss") from None
            errors = payload.get("errors") if isinstance(payload, dict) else None
            require(
                isinstance(errors, list) and len(errors) == 1
                and isinstance(errors[0], dict) and errors[0].get("code") == "BLOB_UNKNOWN"
                and errors[0].get("detail") in (None, expected)
                and headers.get("Docker-Content-Digest") in (None, expected)
                and not headers.get("WWW-Authenticate") and not headers.get("Location"),
                "unconfirmed registry miss",
            )
            return False
        require(
            code == 200 and headers.get("Docker-Content-Digest") == expected
            and raw == data,
            "existing blob differs from tested bytes",
        )
        return True

    def _blob(self, data, *, reuse=False):
        require(0 < len(data) <= MAX_BLOB, "invalid OCI blob size")
        expected = digest(data)
        path = self.base + "blobs/" + expected
        if reuse:
            require(self._checked and self.base == BASE, "unverified blob repository")
            if self._present(path, expected, data):
                return
        self.denied(path)
        code, headers, _ = self.request("POST", self.base + "blobs/uploads/", body=b"")
        require(code == 202, "registry upload session refused")
        endpoint = self._upload_path(headers.get("Location"), expected)
        try:
            code, headers, _ = self.request(
                "PUT", endpoint, body=data, media="application/octet-stream",
                put_digest=expected if reuse else None,
            )
        except TransportFailure:
            if not reuse:
                raise
            # The one ordinary byte-for-byte readback below resolves a lost
            # acknowledgement. Even a 404 here must never start another PUT.
        else:
            check_blob_reply(code, headers, expected, reuse=reuse)
        require(self.get(path, expected, len(data)) == data, "blob verification failed")

    def _manifest(self, name, raw, media):
        path = self.base + "manifests/" + name
        by_digest = self.base + "manifests/" + digest(raw)
        self.denied(path)
        self.denied(by_digest)
        code, headers, _ = self.request("PUT", path, body=raw, media=media)
        require(
            code == 201 and headers.get("Docker-Content-Digest") == digest(raw),
            "manifest acknowledgement missing",
        )
        require(
            self.get(path, digest(raw)) == self.get(by_digest, digest(raw)) == raw,
            "manifest verification failed",
        )

    def initialize_marker(self, approved_host):
        # Never called by the release path. This tag has no software or layer.
        require(
            not os.environ.get("GITHUB_ACTIONS") and approved_host == self.host,
            "separate owner initialization required",
        )
        self.denied("/v2/")
        self.denied(BASE + "tags/list")
        code, headers, _ = self.request("GET", "/v2/")
        require(
            code == 200
            and headers.get("Docker-Distribution-Api-Version") == "registry/2.0",
            "dedicated registry unavailable",
        )
        config, raw = marker(self.host)
        self._blob(config)
        self._manifest(MARKER, raw, MANIFEST)
        self.check()

    def publish(self, config, layers, *, reverse=False):
        require(self._checked and layers, "private repository not verified")
        raw = manifest(config, layers)
        # Check every future destination before sending the first private byte.
        self.denied(BASE + "manifests/native-" + sha(raw))
        self.denied(BASE + "manifests/" + digest(raw))
        # Walk from opposite ends on the two runners to reduce races on shared
        # layers. The manifest always retains the tested order and multiplicity.
        blobs = {digest(blob): blob for blob in (config, *layers)}
        for expected in blobs:
            self.denied(BASE + "blobs/" + expected)
        for expected in (reversed(blobs) if reverse else blobs):
            self._blob(blobs[expected], reuse=True)
        self._manifest("native-" + sha(raw), raw, MANIFEST)
        return raw

    def join(self, records, *, verify_only=False):
        require(self._checked, "private repository not verified")
        raw = index_bytes(records)
        for arch, row in records.items():
            actual = self.get(BASE + "manifests/" + row["digest"], row["digest"])
            obj = parse_json(actual)
            require(
                len(actual) == row["size"]
                and obj["mediaType"] == MANIFEST
                and obj["config"]["digest"] == row["config"],
                "native manifest changed",
            )
            cfg = parse_json(self.get(BASE + "blobs/" + row["config"], row["config"]))
            require(
                cfg["os"] == "linux" and cfg["architecture"] == arch,
                "wrong native image",
            )
        name = "reviewed-" + sha(raw)
        if verify_only:
            require(
                self.get(BASE + "manifests/" + name, digest(raw))
                == self.get(BASE + "manifests/" + digest(raw), digest(raw)) == raw,
                "imported index differs from the tested platforms",
            )
        else:
            self._manifest(name, raw, INDEX)
        return raw


def configured():
    return Registry(
        os.environ.get("LANTERN_OCI_HOST"), os.environ.get("LANTERN_OCI_PASSWORD")
    )


if __name__ == "__main__":
    try:
        registry = configured()
        if sys.argv[1:] == ["check"]:
            registry.check()
        elif len(sys.argv) == 3 and sys.argv[1] == "initialize-marker":
            registry.initialize_marker(sys.argv[2])
        else:
            raise Refuse("expected check or initialize-marker HOST")
    except Exception:
        sys.exit("Private registry verification failed. No fallback.")
