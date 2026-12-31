"""Redacted evidence for a single synthetic run. No request or response bodies are persisted."""

from __future__ import annotations
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time

OPERATION = re.compile(
    r"(?:mjob-)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
REASONS = {
    "uncertain",
    "unavailable",
    "auth",
    "busy",
    "review",
    "conflict",
    "invalid",
    "expired",
    "incompatible",
    "missing",
    "cover",
    "type",
    "domain",
}
ACTIONS = {
    "claim",
    "login",
    "pair",
    "device",
    "grant",
    "begin",
    "stage",
    "commit",
    "backup",
    "maintenanceStatus",
    "snapshot",
    "query",
    "withdraw",
    "upload",
    "capabilities",
    "probe",
    "viewer",
    "reader_password",
}
STATES = {
    "done",
    "unchanged",
    "pending",
    "checking",
    "ready",
    "review",
    "requested",
    "blocked",
    "cancelled",
    "running",
    "failed",
    "committed",
}


def clock():
    return {
        "utc_ms": time.time_ns() // 1_000_000,
        "monotonic_ms": time.monotonic_ns() // 1_000_000,
    }


CLOCK_PERIOD_MS = 20
MAX_CLOCK_GAP_MS = 5 * CLOCK_PERIOD_MS
MAX_WALL_SKEW_MS = 100


def clock_fault(stats, phase, code):
    # Keep the first observed failure even when teardown has its own error.
    stats.setdefault("fault", {"phase": phase, "code": code})


def observe_clock(stats, start, previous, current, phase="measurement"):
    # A ten-second pause can look perfectly synchronized at its endpoints.
    # Validate the monotonic sampling interval independently from wall skew.
    stats.setdefault("first", start)
    if stats["first"] != start or stats.get("last", start) != previous:
        stats["sampling_interrupted"] = True
        clock_fault(stats, phase, "discontinuous-samples")
    gap = current["monotonic_ms"] - previous["monotonic_ms"]
    wall = current["utc_ms"]
    elapsed = current["monotonic_ms"] - start["monotonic_ms"]
    skew = abs(wall - start["utc_ms"] - elapsed)
    counts = stats.setdefault("phase_samples", {})
    counts[phase] = counts.get(phase, 0) + 1
    stats["samples"] = stats.get("samples", 0) + 1
    stats["max_gap_ms"] = max(stats.get("max_gap_ms", 0), gap)
    stats["max_wall_skew_ms"] = max(stats.get("max_wall_skew_ms", 0), skew)
    stats["backward_samples"] = stats.get("backward_samples", 0) + int(
        wall < previous["utc_ms"]
    )
    if gap < 0:
        stats["sampling_interrupted"] = True
        clock_fault(stats, phase, "monotonic-backward")
    elif wall < previous["utc_ms"]:
        clock_fault(stats, phase, "utc-backward")
    elif gap > MAX_CLOCK_GAP_MS:
        clock_fault(stats, phase, "sample-gap")
    elif skew > MAX_WALL_SKEW_MS:
        clock_fault(stats, phase, "wall-skew")
    stats["last"] = current


def finish_clock(stats, start, phase="measurement"):
    now = clock()
    if stats.get("samples", 0) < 2:
        stats["sampling_interrupted"] = True
        clock_fault(stats, phase, "insufficient-samples")
    observe_clock(stats, start, stats.get("last", start), now, phase)
    return now


def timepoint(point):
    return isinstance(point, dict) and all(
        type(point.get(k)) is int for k in ("utc_ms", "monotonic_ms")
    )


def stable_clock(stats):
    if not (
        isinstance(stats, dict)
        and timepoint(stats.get("first"))
        and timepoint(stats.get("last"))
        and all(
            type(stats.get(k)) is int
            for k in ("samples", "max_gap_ms", "max_wall_skew_ms", "backward_samples")
        )
        and stats["samples"] >= 2
        and stats["backward_samples"] == 0
        and 0 < stats["max_gap_ms"] <= MAX_CLOCK_GAP_MS
        and 0 <= stats["max_wall_skew_ms"] <= MAX_WALL_SKEW_MS
        and stats.get("sampling_interrupted", False) is False
        and "fault" not in stats
    ):
        return False
    counts = stats.get("phase_samples")
    if (
        not isinstance(counts, dict)
        or not counts
        or not all(
            isinstance(k, str) and k and type(n) is int and n > 0
            for k, n in counts.items()
        )
        or sum(counts.values()) != stats["samples"]
    ):
        return False
    elapsed = stats["last"]["monotonic_ms"] - stats["first"]["monotonic_ms"]
    wall = stats["last"]["utc_ms"] - stats["first"]["utc_ms"]
    return (
        0 < elapsed <= stats["max_gap_ms"] * stats["samples"]
        and wall >= 0
        and abs(wall - elapsed) <= stats["max_wall_skew_ms"]
    )


def covered_clock(report):
    """Cold and full runs must cover initialization through the stopped readback."""
    stats = report.get("clock")
    if (
        not stable_clock(stats)
        or report.get("start") != stats["first"]
        or report.get("end") != stats["last"]
    ):
        return False
    if not stats["phase_samples"].get("stopped-readback"):
        return False
    points = report.get("checkpoints")
    if (
        not isinstance(points, list)
        or not points
        or not all(isinstance(p, dict) and timepoint(p.get("time")) for p in points)
    ):
        return False
    if points[0].get("step") != "initialized" or points[-1].get("step") != "stopped":
        return False
    for key in ("monotonic_ms", "utc_ms"):
        times = [
            stats["first"][key],
            *(p["time"][key] for p in points),
            stats["last"][key],
        ]
        if times != sorted(times):
            return False
    return True


class ClockSampler:
    """A dedicated sampler independent of the application process and its cgroup."""

    def __init__(self, start, phase):
        self.first = start
        self.phase = phase
        self.stats = {}
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._sample, daemon=True)
        self.thread.start()

    def _sample(self):
        previous = self.first
        try:
            while not self.done.wait(CLOCK_PERIOD_MS / 1000):
                current = clock()
                observe_clock(self.stats, self.first, previous, current, self.phase())
                previous = current
        except Exception:
            self.stats["sampling_interrupted"] = True
            clock_fault(self.stats, self.phase(), "sampler-failed")

    def finish(self):
        self.done.set()
        self.thread.join()
        finish_clock(self.stats, self.first, self.phase())
        return self.stats


def error_code(exc):
    # Never persist a command, stderr, exception message or HTTP body.
    for attr in ("returncode", "errno"):
        code = getattr(exc, attr, None)
        if type(code) is int:
            return code
    return (
        "timeout"
        if type(exc).__name__ in ("TimeoutError", "TimeoutExpired")
        else "operation-failed"
    )


def reference(value):
    return hashlib.sha256(str(value).encode()).hexdigest()[:16]


def fields(raw):
    if not raw or len(raw) > 16384:
        return {}
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else {}
    except (ValueError, UnicodeError):
        return {}


def status(action, phase, code, expected, raw):
    data = fields(raw)
    reason = data.get("Error")
    request = data.get("Request")
    if (
        action == "unclaimed-readyz"
        and phase == "empty"
        and code == 503
        and expected == 503
        and not reason
    ):
        category = "expected-unclaimed"
    elif code == expected and code != 503:
        category = "expected"
    elif code == 503 and action == "grant":
        category = "grant-503"
    elif code == 503:
        category = "service-503"
    elif code is None:
        category = "transport"
    else:
        category = "http-error"
    return {
        "http": code,
        "expected": expected,
        "category": category,
        "error": reason
        if isinstance(reason, str) and reason in REASONS
        else ("unclassified" if reason else None),
        "request_id": request
        if isinstance(request, str) and re.fullmatch("[0-9a-f]{12}", request)
        else None,
    }


def volumes(roots):
    """Two narrow SELECTs on the exact disposable volumes. Never read data/decision blobs."""
    result = {"consistent": None, "atomic": False}
    for label, filename, sql in (
        (
            "data",
            "platform.db",
            "SELECT seq,stamp,(SELECT count(*) FROM pending) FROM current",
        ),
        (
            "guard",
            "journal.db",
            "SELECT seq,stamp,clean,stage,floor,pending IS NOT NULL FROM marker",
        ),
    ):
        try:
            root = roots[label]
            path = root / filename
            if not path.is_file() or path.is_symlink() or path.resolve() != path:
                raise ValueError()
            with contextlib.closing(
                sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.3)
            ) as db:
                db.execute("PRAGMA query_only=ON")
                row = db.execute(sql).fetchone()
                if row is None:
                    raise ValueError()
                out = {"seq": int(row[0]), "commit": reference(row[1])}
                if label == "data":
                    out["pending"] = bool(row[2])
                else:
                    out.update(
                        clean=bool(row[2]),
                        stage=row[3]
                        if row[3] in {"ready", "write", "decide"}
                        else "other",
                        floor_ms=int(row[4]),
                        pending=bool(row[5]),
                    )
                result[label] = out
        except (KeyError, ValueError, TypeError, sqlite3.Error, OSError):
            result[label] = {"unavailable": True}
    if all("seq" in result[k] for k in ("guard", "data")):
        result["consistent"] = all(
            result["data"][k] == result["guard"][k] for k in ("seq", "commit")
        )
    return result


class Trace:
    def __init__(self, run_id, directory):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.directory / (run_id + ".json")
        self.lock = threading.RLock()
        self.start = clock()
        self.report = {
            "run": run_id,
            "start": self.start,
            "outcome": "running",
            "actions": [],
            "diagnostics": [],
        }
        self.save()

    def save(self):
        with self.lock:
            with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as f:
                tmp = Path(f.name)
                f.write(
                    json.dumps(self.report, ensure_ascii=False, sort_keys=True).encode()
                    + b"\n"
                )
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            fd = os.open(self.directory, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def before(self, phase, action, op=None, scope=None):
        with self.lock:
            row = {
                "phase": phase,
                "action": action
                if action in ACTIONS or action == "unclaimed-readyz"
                else "other",
                "op": op if isinstance(op, str) and OPERATION.fullmatch(op) else None,
                "started": clock(),
                "result": "pending",
            }
            if scope in ("new", "existing"):
                row["grant_scope"] = scope
            self.report["actions"].append(row)
            self.save()
            return row

    def after(self, row, code, expected, raw=None):
        with self.lock:
            row.update(status(row["action"], row["phase"], code, expected, raw))
            row.update(
                ended=clock(),
                result="ok"
                if row["category"] in ("expected", "expected-unclaimed")
                else "failed",
            )
            self.save()

    def reconcile(self, row, exchange, actor, target, rights):
        """On failure, query once by the original ID and read the current authorization once."""
        if row is None:
            return
        operations = []
        if row.get("op"):
            operations.append({"Action": "query", "ID": row["op"]})
        operations.append({"Action": "snapshot"})
        for body in operations:
            result = {"action": body["Action"], "op": body.get("ID"), "time": clock()}
            try:
                code, raw = exchange(body)
                result.update(status(body["Action"], "diagnosis", code, 200, raw))
                if code == 200:
                    data = json.loads(raw)
                    if body["Action"] == "query":
                        result["same_id"] = data.get("ID") == body["ID"]
                        result["state"] = (
                            data.get("State")
                            if data.get("State") in STATES
                            else "other"
                        )
                        result["matches_action"] = data.get("Action") == row["action"]
                    else:
                        device = next(
                            (
                                item
                                for item in data.get("Devices") or []
                                if item.get("ID") == actor
                            ),
                            None,
                        )
                        result["device_active"] = bool(
                            device and device.get("Status") == "active"
                        )
                        grant = ((device or {}).get("Grants") or {}).get(target)
                        if target is not None:
                            result["grant_present"] = bool(grant)
                            result["rights_match"] = bool(
                                grant and set(grant.get("Rights") or []) == set(rights)
                            )
                        n = data.get("Version")
                        if type(n) is int:
                            result["revision"] = n
            except Exception:
                result["category"] = "diagnostic-unavailable"
            self.report["diagnostics"].append(result)
            self.save()

    def complete(self, ok, **summary):
        # Teardown cleanup is outside the measured interval. The timestamp
        # includes the stopped-volume check and cannot drift on a second save.
        now = self.report.get("clock", {}).get("last") or clock()
        self.report.update(
            summary,
            end=now,
            outcome="passed" if ok else "failed",
            wall_minus_monotonic_ms=(now["utc_ms"] - self.start["utc_ms"])
            - (now["monotonic_ms"] - self.start["monotonic_ms"]),
        )
        self.save()
        return self.report


if __name__ == "__main__":
    import sys

    result = json.loads(Path(sys.argv[1]).read_bytes())
    # This stream is generated by Trace, never the host or application logs.
    print(
        json.dumps(
            {
                key: result.get(key)
                for key in (
                    "run",
                    "outcome",
                    "failure",
                    "clock",
                    "checkpoints",
                    "events",
                    "diagnostics",
                    "offline",
                    "volumes_retained",
                )
            },
            sort_keys=True,
        )
    )
