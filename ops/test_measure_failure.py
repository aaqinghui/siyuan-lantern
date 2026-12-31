"""Fault injection through the real measurement entry point. No Docker or network used."""

import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch
from measure_evidence import status, volumes, observe_clock, stable_clock


class FailureEvidence(TestCase):
    def test_clock_sample_rejects_rewinds_skew_and_gaps(self):
        def readings(*rows):
            stats = {}
            start = previous = {"utc_ms": 10000, "monotonic_ms": 400}
            for wall, mono in rows:
                current = {"utc_ms": wall, "monotonic_ms": mono}
                observe_clock(stats, start, previous, current)
                previous = current
            return stats

        self.assertTrue(stable_clock(readings((10001, 401), (10002, 402))))
        for data in (
            None,
            {},
            readings((10001, 401)),
            readings((10050, 450), (10049, 451)),
            readings((10050, 450), (10153, 451)),
            readings((10020, 420), (10020, 419)),
            {"samples": 2, "max_wall_skew_ms": 102, "backward_samples": 1},
            {
                "samples": 99,
                "max_wall_skew_ms": 0,
                "backward_samples": 0,
                "sampling_interrupted": True,
            },
        ):
            self.assertFalse(stable_clock(data))

    def test_codes_are_distinct_and_redacted(self):
        payload = json.dumps(
            {
                "Error": "uncertain",
                "Request": "012345abcdef",
                "Message": "do-not-export",
            }
        ).encode()
        self.assertEqual(
            status("unclaimed-readyz", "empty", 503, 503, b"")["category"],
            "expected-unclaimed",
        )
        event = status("grant", "publish", 503, 200, payload)
        self.assertEqual(event["category"], "grant-503")
        self.assertEqual(event["request_id"], "012345abcdef")
        self.assertEqual(event["error"], "uncertain")
        self.assertNotIn("do-not-export", str(event))
        self.assertIsNone(
            status("grant", "publish", 503, 200, b"not json")["request_id"]
        )

    def test_commit_probes_distinguish_mismatch_without_exporting_data(self):
        with tempfile.TemporaryDirectory() as d:
            roots = {name: Path(d).resolve() / name for name in ("guard", "data")}
            for x in roots.values():
                x.mkdir()
            with contextlib.closing(
                sqlite3.connect(roots["data"] / "platform.db")
            ) as db:
                db.executescript(
                    "CREATE TABLE current(seq, stamp, data);CREATE TABLE pending(id);INSERT INTO current VALUES(4,'private-stamp','private-data');"
                )
            with contextlib.closing(
                sqlite3.connect(roots["guard"] / "journal.db")
            ) as db:
                db.executescript(
                    "CREATE TABLE marker(seq,stamp,clean,stage,floor,pending);INSERT INTO marker VALUES(5,'other-stamp',0,'write',120,1);"
                )
            snapshot = volumes(roots)
            self.assertFalse(snapshot["consistent"])
            self.assertTrue(snapshot["guard"]["pending"])
            self.assertNotIn("private", str(snapshot))

    def test_authorization_503_retains_evidence_without_reposting(self):
        called = []
        api = []
        current = {}
        claim = "synthetic-never-export"

        class Connection:
            def __init__(self, *args, **kwargs):
                pass

            def close(self):
                pass

            def request(self, method, path, body, heads):
                self.path = path
                self.body = json.loads(body) if body else {}

            def getresponse(self):
                self.status = 200
                self.data = (
                    b"Permission is hereby granted"
                    if self.path == "/admin/NOTICE-ui.txt"
                    else b"ready"
                )
                if self.path == "/readyz" and not current.get("claimed"):
                    self.status = 503
                    self.data = b""
                elif self.path.startswith("/api/"):
                    b = self.body
                    action = b["Action"]
                    api.append((action, b.get("ID")))
                    result = {"ID": b.get("ID"), "Action": action, "State": "done"}
                    if action == "claim":
                        current["claimed"] = True
                    if action == "pair":
                        result.update(Device="synthetic", Code="temporary")
                    if action == "begin":
                        result.update(Permit="fixture", Confirm="fixture")
                    if action == "stage":
                        result.update(Confirm="fixture")
                    if action == "commit":
                        result.update(
                            Target="entry", URL="https://example.invalid/private/"
                        )
                    if action == "grant" and b["Target"] == "entry":
                        current["failed_op"] = b["ID"]
                        self.status = 503
                        result = {
                            "Request": "123456abcdef",
                            "Error": "uncertain",
                            "Message": claim,
                        }
                    if action == "query":
                        result.update(Action="grant")
                    if action == "snapshot":
                        result.update(
                            Version=11,
                            Devices=[
                                {
                                    "ID": "synthetic",
                                    "Status": "active",
                                    "Grants": {
                                        "entry": {
                                            "Rights": [
                                                "view",
                                                "preview",
                                                "update",
                                                "sync",
                                                "publish",
                                            ]
                                        }
                                    },
                                }
                            ],
                        )
                    self.data = json.dumps(result).encode()
                return self

            def read(self):
                return self.data

            def getheader(self, *args):
                return claim + "=fixture"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()

            def docker(cmd, **kwargs):
                args = cmd[3:]
                called.append(args)
                if args[:2] == ["image", "inspect"]:
                    return "sha256:" + "c" * 64
                if args[:2] == ["volume", "inspect"]:
                    folder = root / args[-1] / "_data"
                    folder.mkdir(parents=True)
                    return str(folder)
                if args[0] == "inspect":
                    return "999999" if "Pid" in args[2] else "false"
                return ""

            original = Path.read_text

            def pathread(p, *a, **kw):
                fixture = {
                    "claim": claim,
                    "cgroup": "0::/fixture",
                    "status": "VmRSS: 4096 kB\nVmHWM: 8192 kB\n",
                    "memory.events": "low 0\noom 0\noom_kill 0\n",
                    "memory.current": "7340032",
                    "memory.peak": "9437184",
                    "memory.stat": "inactive_file 0",
                }
                if str(p).startswith(("/proc/999999/", "/sys/fs/cgroup/fixture/")):
                    return fixture[p.name]
                return original(p, *a, **kw)

            script = Path(__file__).with_name("measure.py")
            log = io.StringIO()
            with (
                patch("platform.platform", return_value="synthetic-linux"),
                patch.dict(
                    os.environ,
                    {
                        "LANTERN_SHORT_GUEST": "isolated",
                        "LANTERN_COLD_ONLY": "yes",
                        "LANTERN_EVIDENCE_DIR": str(root),
                    },
                ),
                patch.object(http.client, "HTTPConnection", Connection),
                patch.object(subprocess, "check_output", side_effect=docker),
                patch.object(Path, "read_text", autospec=True, side_effect=pathread),
                patch.object(sys, "argv", [str(script), "arm64", "candidate"]),
                contextlib.redirect_stdout(log),
            ):
                with self.assertRaises(SystemExit) as err:
                    runpy.run_path(str(script), run_name="__main__")
            self.assertNotEqual(err.exception.code, 0)
            d = json.loads(log.getvalue())
            self.assertEqual(json.loads((root / (d["run"] + ".json")).read_text()), d)
            self.assertNotIn(claim, log.getvalue())
            self.assertNotIn("example.invalid", log.getvalue())
            self.assertEqual(d["outcome"], "failed")
            event = d["failure"]["original"]
            self.assertEqual(event["category"], "grant-503")
            self.assertEqual(event["op"], current["failed_op"])
            self.assertEqual(event["request_id"], "123456abcdef")
            self.assertEqual(
                api[-3:],
                [
                    ("grant", current["failed_op"]),
                    ("query", current["failed_op"]),
                    ("snapshot", None),
                ],
            )
            self.assertTrue(d["diagnostics"][0]["same_id"])
            self.assertTrue(d["diagnostics"][1]["rights_match"])
            self.assertTrue(d["offline"]["inspect"])
            self.assertTrue(d["volumes_retained"])
            self.assertTrue(any("-inspect" in c for c in called))
            self.assertFalse(any(c[:2] == ["volume", "rm"] for c in called))
            self.assertFalse(any("-checkpoint" in c for c in called))

    def test_non_state_error_never_becomes_expected_probe(self):
        self.assertEqual(
            status(
                "unclaimed-readyz",
                "empty",
                503,
                503,
                b'{"Error":"uncertain","Request":"deadbeef0000"}',
            )["category"],
            "service-503",
        )
        self.assertEqual(
            status("grant", "publish", 503, 200, b"")["category"], "grant-503"
        )
        self.assertEqual(
            status("grant", "publish", None, 200, b"")["category"], "transport"
        )
        self.assertIsNone(
            status("grant", "publish", 503, 200, b'{"Request":"private"}')["request_id"]
        )
