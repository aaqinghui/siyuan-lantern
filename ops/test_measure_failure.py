"""Fault injection through the real measurement entry point. No Docker or network used."""

import contextlib
import copy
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
import time
from unittest import TestCase
from unittest.mock import patch
import check_cold
import smoke_original
from measure_evidence import status, volumes, observe_clock, stable_clock, covered_clock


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
            readings(
                (10020, 420), (20020, 10420)
            ),  # equal wall/monotonic advances but a 10 s gap
            readings((10020, 420), (10121, 521)),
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
                if args[-1] == "-inspect":
                    # Outlast the maximum accepted gap after the memory monitor stops.
                    time.sleep(0.16)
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
            self.assertEqual(d["failure"]["code"], 503)
            self.assertEqual(d["failure"]["phase"], "publish")
            self.assertTrue(covered_clock(d))
            self.assertLessEqual(d["clock"]["max_gap_ms"], 100)
            self.assertGreaterEqual(
                d["end"]["monotonic_ms"] - d["checkpoints"][-2]["time"]["monotonic_ms"],
                150,
            )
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


class ClockGate(TestCase):
    def cold(self, index):
        start = {"utc_ms": 10000, "monotonic_ms": 10}
        previous = start
        clock = {}
        steps = (
            "initialized",
            "before-grant-new",
            "after-grant-new",
            "before-grant-existing",
            "after-grant-existing",
            "stopped",
        )
        points = []
        for j, name in enumerate(steps):
            current = {"utc_ms": 10020 + 20 * j, "monotonic_ms": 30 + 20 * j}
            observe_clock(
                clock,
                start,
                previous,
                current,
                "stopped-readback" if name == "stopped" else "live",
            )
            previous = current
            item = {"seq": j, "commit": f"{index}-{j}", "pending": False}
            points.append(
                {
                    "step": name,
                    "time": current,
                    "commits": {
                        "consistent": True,
                        "data": item,
                        "guard": dict(item, clean=name == "stopped"),
                    },
                }
            )
        grants = [
            {
                "action": "grant",
                "op": f"{index}-{scope}",
                "http": 200,
                "result": "ok",
                "grant_scope": scope,
            }
            for scope in ("new", "existing")
        ]
        return {
            "run": str(index),
            "image": "synthetic",
            "cold_only": True,
            "profile": "candidate",
            "outcome": "passed",
            "memory_limit_mib": 320,
            "go_memory_mib": 160,
            "cpu_limit": 1.5,
            "volumes_retained": False,
            "offline": {"stopped": True, "inspect": True},
            "unclaimed_probe_verified": True,
            "actions": [
                {
                    "action": "unclaimed-readyz",
                    "http": 503,
                    "category": "expected-unclaimed",
                },
                *grants,
            ],
            "diagnostics": [
                {
                    "op": grants[-1]["op"],
                    "state": "done",
                    "same_id": True,
                    "matches_action": True,
                    "action": "query",
                },
                {"action": "snapshot", "device_active": True, "rights_match": True},
            ],
            "checkpoints": points,
            "events": ["oom 0", "oom_kill 0", "max 0"],
            "clock": clock,
            "start": start,
            "end": copy.deepcopy(previous),
        }

    def test_three_cold_starts_share_the_full_span_clock_rule(self):
        reports = [self.cold(i) for i in range(3)]
        self.assertIn("six confirmed", check_cold.check_runs(reports))
        for key, value in (
            ("max_gap_ms", 101),
            ("max_wall_skew_ms", 101),
            ("backward_samples", 1),
            ("sampling_interrupted", True),
            ("samples", 1000),
            ("max_gap_ms", None),
        ):
            with self.subTest(key=key, value=value):
                changed = copy.deepcopy(reports)
                changed[1]["clock"][key] = value
                self.assertFalse(covered_clock(changed[1]))
                with self.assertRaises(ValueError):
                    check_cold.check_runs(changed)
        for edge in ("end", "stopped", "first", "phase"):
            changed = copy.deepcopy(reports)
            d = changed[0]
            if edge == "end":
                d["end"]["monotonic_ms"] += 5000
            if edge == "stopped":
                d["checkpoints"][-1]["time"] = {"utc_ms": 12000, "monotonic_ms": 2010}
            if edge == "first":
                d["start"] = {"utc_ms": 9000, "monotonic_ms": 0}
            if edge == "phase":
                d["clock"]["phase_samples"] = {"live": 6}
            with self.assertRaises(ValueError):
                check_cold.check_runs(changed)

    def test_gap_limit_and_first_error_code(self):
        start = {"utc_ms": 1000, "monotonic_ms": 100}
        mid = {"utc_ms": 1020, "monotonic_ms": 120}
        for gap in (100, 101, 10000):
            current = {"utc_ms": 1020 + gap, "monotonic_ms": 120 + gap}
            stats = {}
            observe_clock(stats, start, start, mid, "settle")
            observe_clock(stats, start, mid, current, "checkpoint-stop")
            self.assertEqual(stable_clock(stats), gap <= 100)
            if gap > 100:
                observe_clock(stats, start, current, mid, "final-inspect")
                self.assertEqual(
                    stats["fault"], {"phase": "checkpoint-stop", "code": "sample-gap"}
                )

    def test_dual_operation_error_and_clock_failure_do_not_mask_one_another(self):
        def fail(arch, stage, report):
            report["stage"] = "synthetic-pair"
            raise smoke_original.ProbeFailure("do-not-export", 7)

        report = io.StringIO()
        with (
            patch.object(smoke_original, "run", side_effect=fail),
            patch.object(smoke_original, "ClockSampler") as sampler,
            contextlib.redirect_stdout(report),
        ):
            sampler.return_value.finish.return_value = {
                "last": {"utc_ms": 123, "monotonic_ms": 456},
                "fault": {"phase": "claim", "code": "sample-gap"},
            }
            with self.assertRaises(smoke_original.ProbeFailure):
                smoke_original.measured("arm64", Path("unused"))
        self.assertNotIn("do-not-export", report.getvalue())
        d = json.loads(report.getvalue())
        self.assertEqual(d["failure"]["phase"], "synthetic-pair")
        self.assertEqual(d["failure"]["code"], 7)
        self.assertEqual(d["clock"]["fault"]["code"], "sample-gap")
        self.assertEqual(d["outcome"], "failed")

    def test_cold_stop_and_readback_codes_are_not_replaced_by_clock(self):
        script = Path(__file__).with_name("measure.py")
        kept = []

        def command(args, **kwargs):
            kept.append(args[3:])
            raise subprocess.CalledProcessError(125, ["private-provider"])

        log = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict(
                os.environ,
                {"LANTERN_SHORT_GUEST": "isolated", "LANTERN_EVIDENCE_DIR": d},
            ),
            patch.object(subprocess, "check_output", side_effect=command),
            patch.object(sys, "argv", [str(script), "arm64", "candidate"]),
            contextlib.redirect_stdout(log),
            self.assertRaises(SystemExit),
        ):
            runpy.run_path(str(script), run_name="__main__")
        data = json.loads(log.getvalue())
        self.assertEqual(
            data["failure"],
            {"phase": "image-inspect", "category": "image-unavailable", "code": 125},
        )
        self.assertEqual(len(kept), 1)
        self.assertNotIn("private-provider", log.getvalue())
