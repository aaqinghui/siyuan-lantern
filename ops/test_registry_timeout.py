"""Exercise the fixed HTTP framing, total budget and fail-closed upload behavior."""

from __future__ import annotations

import http.client
import io
import os
import ssl
from unittest import TestCase
from unittest.mock import patch

import registry
from contract import Refuse
from event_packet import LIFETIME, LIMIT
from workflow_policy import workflow
from registry import (
    BASE,
    CONTROL_TIMEOUT,
    MAX_BLOB,
    MAX_TRANSFER_SECONDS,
    SEND_BLOCK,
    Registry,
    digest,
    transfer_budget,
)


class Wire:
    def __init__(self, *, rate=18 * 1024, ack_delay=0, lost=False, download=None):
        self.download = download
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
        if self.download is not None:
            wire = self

            class Stream(io.BytesIO):
                def read1(self, size):
                    chunk = super().read1(size)
                    elapsed = len(chunk) / wire.clock_rates
                    if elapsed > wire.timeout:
                        raise TimeoutError("slow readback")
                    wire.now += elapsed
                    return chunk

            return Stream(
                b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "
                + str(len(self.download)).encode() + b"\r\n\r\n" + self.download
            )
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
            patch.dict(os.environ, GITHUB_ACTIONS="false"),  # host importer on a fake socket
            patch("registry.time.monotonic", side_effect=lambda: wire.now),
        ):
            if wire.download is not None:
                return client.request("GET", BASE + "blobs/" + digest(data), limit=len(data))
            return client.request(method, path, body=data, media=media)

    def test_measured_rates_fit_one_fixed_length_put(self):
        for size, rate in (
            (7435543, 25717), (6896384, 18357),
            (7435543, 12 * 1024), (6896384, 12 * 1024),
            (7435543, 8 * 1024), (6896384, 8 * 1024),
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
                self.assertLess(wire.ack_budget, transfer_budget(size))
                self.assertLessEqual(wire.now, MAX_TRANSFER_SECONDS)
                self.assertTrue(wire.closed)

    def test_readback_and_total_budgets(self):
        for size in (6896384, 7435543, LIMIT):
            data = b"r" * size
            for rate in (8 * 1024, 12 * 1024):
                wire = Wire(rate=rate, download=data)
                self.assertEqual(self.put(wire, data)[2], data)
                self.assertEqual(len(wire.requests), 1)
                self.assertLess(wire.now, transfer_budget(size))
        with self.assertRaises(Refuse):
            self.put(Wire(rate=4096, download=data), data)
        image = workflow("prepare.yml")["jobs"]["image"]
        self.assertNotIn("LANTERN_OCI", str(image))
        self.assertIn("handoff.py seal", str(image))
        delivery = int(workflow("promote.yml")["jobs"]["deliver"]["timeout-minutes"]) * 60
        self.assertLess(delivery, LIFETIME)
        self.assertGreater(delivery, 2 * (LIMIT / (12 * 1024) + CONTROL_TIMEOUT))

    def test_timeout_does_not_replay_a_partial_or_unknown_write(self):
        for wire in (
            Wire(rate=512),
            Wire(rate=2048),
            Wire(lost=True),
            Wire(ack_delay=MAX_TRANSFER_SECONDS),
        ):
            with self.subTest(rate=wire.clock_rates):
                with self.assertRaises(Refuse):
                    self.put(wire, b"v" * (4 * SEND_BLOCK))
                self.assertEqual((wire.opened, len(wire.requests)), (1, 1))
                self.assertTrue(wire.closed)

    def test_control_calls_do_not_acquire_blob_budget(self):
        self.assertEqual(transfer_budget(MAX_BLOB), MAX_TRANSFER_SECONDS)
        self.assertEqual(transfer_budget(7435543), 968)
        self.assertEqual(transfer_budget(6896384), 902)
        self.assertEqual(transfer_budget(LIMIT), 1084)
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
