"""A loopback stand-in for the existing Hermes helper and private catalog, no real login."""

import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.request import build_opener, ProxyHandler, Request
import json
import os
import stat
import threading
import unittest
from unittest.mock import patch
from contract import canonical, sha, PLUGIN
from market import Hermes, publish
from test_release import RAW, V, PREVIOUS, Hub


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, status=200):
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer synthetic":
            return self.reply(b"", 403)
        if self.path == "/api/v1/catalog":
            return self.reply(canonical({"plugins": self.server.rows}))
        if self.path == "/api/v1/plugins/" + PLUGIN + "/versions/" + V + "/download":
            return self.reply(self.server.blob)
        self.reply(b"", 404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/api/v1/updates":
            expected = {"installed": [{"name": PLUGIN, "version": PREVIOUS}]}
            if (
                self.headers.get("Authorization") != "Bearer synthetic"
                or json.loads(body) != expected
            ):
                return self.reply(b"", 403)
            result = {"name": PLUGIN, "installed": PREVIOUS, "status": "unavailable"}
            if self.server.rows:
                result.update(status="update", latest=self.server.rows[0]["latest"])
            return self.reply(canonical({"results": [result]}))
        if self.path == "/admin/plugins/upload":
            if (
                self.headers.get("Cookie") != "fixture"
                or self.headers.get("X-CSRF-Token") != "fixture"
            ):
                return self.reply(b"", 403)
            if self.server.rows:
                return self.reply(b"", 409)
            if b'name="file"' not in body or b'name="release_notes"' not in body:
                return self.reply(b"", 400)
            self.server.blob = body.split(b"\r\n\r\n", 1)[1].split(b"\r\n--sample", 1)[
                0
            ]
            latest = {
                "version": V,
                "sha256": sha(self.server.blob),
                "size": len(self.server.blob),
            }
            self.server.rows = [
                {"name": PLUGIN, "latest": latest, "versions": [latest]}
            ]
            return self.reply(b"ok")
        self.reply(b"", 404)


class MarketHTTP(unittest.TestCase):
    def test_local_contract_and_duplicate_readback(self):
        with HTTPServer(("127.0.0.1", 0), Endpoint) as server:
            server.rows = []
            server.blob = b""
            thread = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
            )
            thread.start()
            try:
                port = server.server_port
                cfg = json.loads(
                    Path(__file__).with_name("catalog.example.json").read_text()
                )
                market = Hermes(cfg)
                market.first_listing = lambda v, h: v == V and h == sha(RAW)
                market.auth_file = SimpleNamespace(
                    lstat=lambda: SimpleNamespace(
                        st_mode=stat.S_IFREG | 0o400, st_uid=os.geteuid()
                    ),
                    read_text=lambda: "synthetic",
                )
                transport = build_opener(ProxyHandler({}))

                def loop(req, timeout):
                    self.assertEqual(req.host, "market.example.invalid")
                    alt = Request(
                        "http://127.0.0.1:" + str(port) + req.selector,
                        headers=dict(req.header_items()),
                        data=req.data,
                        method=req.method,
                    )
                    return transport.open(alt, timeout=timeout)

                market.opener = SimpleNamespace(open=loop)

                def helper(args, **kwargs):
                    self.assertEqual(args[2], "--zip")
                    blob = Path(args[3]).read_bytes()
                    self.assertEqual(blob, RAW)
                    form = (
                        b'--sample\r\nContent-Disposition: form-data; name="file"; filename="package.zip"\r\n\r\n'
                        + blob
                        + b'\r\n--sample\r\nContent-Disposition: form-data; name="release_notes"\r\n\r\nsynthetic\r\n--sample--\r\n'
                    )
                    client = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                    client.request(
                        "POST",
                        "/admin/plugins/upload",
                        body=form,
                        headers={
                            "Content-Type": "multipart/form-data; boundary=sample",
                            "Cookie": "fixture",
                            "X-CSRF-Token": "fixture",
                        },
                    )
                    result = client.getresponse()
                    result.read()
                    client.close()
                    self.assertEqual(result.status, 200)
                    return SimpleNamespace(returncode=0)

                with patch("market.subprocess.run", side_effect=helper) as mocked:
                    m = {**Hub().fetch(101)[0], "store_previous": None}
                    self.assertEqual(publish(market, m, RAW, "preflight"), "absent")
                    self.assertEqual(publish(market, m, RAW, "publish"), "verified")
                    self.assertEqual(publish(market, m, RAW, "publish"), "verified")
                    self.assertEqual(mocked.call_count, 1)
            finally:
                server.shutdown()
                thread.join(timeout=2)
