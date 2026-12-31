"""Exercise the fixed HTTP framing, total budget and fail-closed upload behavior."""

from __future__ import annotations

import http.client
import io
import ssl
from unittest import TestCase
from unittest.mock import patch

import registry
from contract import Refuse
from registry import (
    BASE,
    CONTROL_TIMEOUT,
    MAX_BLOB,
    MAX_UPLOAD_SECONDS,
    SEND_BLOCK,
    Registry,
    digest,
    upload_budget,
)


class Wire:
    def __init__(self, *, rate=18 * 1024, ack_delay=0, lost=False):
        self.now = 0.0
        self.timeout = CONTROL_TIMEOUT
        self.connect_timeout = None
        self.clock_rates = rate
        self.ack_delay = ack_delay
        self.lost = lost
        self.requests = []
        self.parts = []
        self.ack_budget = None
        self.opened = 0
        self.closed = False

    def settimeout(self, seconds):
        self.timeout = seconds

    def sendall(self, data):
        if not self.requests:
            self.requests.append(bytes(data))
            return
        dt = len(data) / self.clock_rates
        if dt > self.timeout:
            raise TimeoutError("synthetic slow transport")
        self.now += dt
        self.parts.append(bytes(data))

    def makefile(self, *unused, **kw):
        self.ack_budget = self.timeout
        if self.lost or self.ack_delay > self.timeout:
            raise TimeoutError("simulated missing response")
        self.now += self.ack_delay
        return io.BytesIO(
            b"HTTP/1.1 201 Created\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        )

    def close(self):
        self.closed = True


class UploadTimeout(TestCase):
    def put(
        self, wire, data, method="PUT", media="application/octet-stream", path=None
    ):
        def connect(instance):
            wire.opened += 1
            wire.connect_timeout = instance.timeout
            self.assertEqual(instance._context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(instance._context.check_hostname)
            instance.sock = wire

        client = Registry("private.registry.test", "z" * 32)
        path = path or BASE + "blobs/uploads/opaque?_state=synthetic&digest=" + digest(
            data
        )
        with (
            patch.object(http.client.HTTPSConnection, "connect", connect),
            patch("registry.time.monotonic", side_effect=lambda: wire.now),
        ):
            return client.request(method, path, body=data, media=media)

    def test_measured_rates_fit_one_fixed_length_put(self):
        for size, rate in (
            (7435543, 25717), (6896384, 18357),
            (7435543, 12 * 1024), (6896384, 12 * 1024),
        ):
            with self.subTest(size=size):
                wire = Wire(rate=rate, ack_delay=5)
                data = b"v" * size
                # One send of the full body cannot fit the original 60 s.
                self.assertGreater(size / rate, CONTROL_TIMEOUT)
                self.assertEqual(self.put(wire, data)[0], 201)
                self.assertEqual((wire.opened, len(wire.requests)), (1, 1))
                self.assertIn(
                    b"Content-Length: " + str(size).encode() + b"\r\n", wire.requests[0]
                )
                self.assertNotIn(b"Transfer-Encoding", wire.requests[0])
                self.assertTrue(wire.requests[0].startswith(b"PUT " + BASE.encode()))
                self.assertEqual(b"".join(wire.parts), data)
                self.assertLessEqual(max(map(len, wire.parts)), SEND_BLOCK)
                self.assertEqual(wire.connect_timeout, CONTROL_TIMEOUT)
                self.assertLess(wire.ack_budget, upload_budget(size))
                self.assertLessEqual(wire.now, MAX_UPLOAD_SECONDS)
                self.assertTrue(wire.closed)

    def test_timeout_does_not_replay_a_partial_or_unknown_write(self):
        for wire in (
            Wire(rate=512),
            Wire(rate=2048),
            Wire(lost=True),
            Wire(ack_delay=MAX_UPLOAD_SECONDS),
        ):
            with self.subTest(rate=wire.clock_rates):
                with self.assertRaises(Refuse):
                    self.put(wire, b"v" * (4 * SEND_BLOCK))
                self.assertEqual((wire.opened, len(wire.requests)), (1, 1))
                self.assertTrue(wire.closed)

    def test_control_calls_do_not_acquire_blob_budget(self):
        self.assertEqual(upload_budget(MAX_BLOB), MAX_UPLOAD_SECONDS)
        self.assertEqual(upload_budget(7435543), 666)
        self.assertEqual(upload_budget(6896384), 622)
        self.assertEqual(upload_budget(7435543, native=False), 514)
        self.assertEqual(upload_budget(MAX_BLOB, native=False), 600)
        for method, path, media, size in [
            ("GET", "/v2/", None, 0),
            ("POST", BASE + "blobs/uploads/", None, 0),
            (
                "PUT",
                BASE + "manifests/native-" + "1" * 64,
                registry.MANIFEST,
                SEND_BLOCK + 1,
            ),
            (
                "PUT",
                BASE + "blobs/uploads/id?digest=sha256:" + "1" * 64,
                "application/octet-stream",
                SEND_BLOCK,
            ),
        ]:
            wire = Wire()
            self.put(wire, b"s" * size, method, media, path)
            self.assertEqual(wire.connect_timeout, CONTROL_TIMEOUT)
            self.assertEqual(wire.ack_budget, CONTROL_TIMEOUT)
