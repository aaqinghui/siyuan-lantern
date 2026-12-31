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


def observe_clock(stats, start, previous, current):
    # Compare changes, not absolute wall-clock offsets. Both are milliseconds.
    wall = current["utc_ms"]
    elapsed = current["monotonic_ms"] - start["monotonic_ms"]
    skew = abs(wall - start["utc_ms"] - elapsed)
    stats["samples"] = stats.get("samples", 0) + 1
    stats["max_wall_skew_ms"] = max(stats.get("max_wall_skew_ms", 0), skew)
    stats["backward_samples"] = stats.get("backward_samples", 0) + int(
        wall < previous["utc_ms"]
    )
    if current["monotonic_ms"] < previous["monotonic_ms"]:
        stats["sampling_interrupted"] = True
    stats["last"] = current


def finish_clock(stats, start):
    now = clock()
    if stats.get("samples", 0) < 2:
        stats["sampling_interrupted"] = True
    observe_clock(stats, start, stats.get("last", start), now)
    return now


def stable_clock(stats):
    # A short measurement with a stepped clock is not release evidence.
    return (
        isinstance(stats, dict)
        and all(
            type(stats.get(k)) is int
            for k in ("samples", "max_wall_skew_ms", "backward_samples")
        )
        and stats["samples"] >= 2
        and stats["backward_samples"] == 0
        and 0 <= stats["max_wall_skew_ms"] <= 100
        and stats.get("sampling_interrupted", False) is False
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
        now = clock()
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
