"""Summarize local evidence only. This script never starts any workload."""

import json
from pathlib import Path
import re

root = Path("artifacts")
timing = re.compile(r": ([\w-]+) n=(\d+) p95=([\d.]+) p99=([\d.]+) max=([\d.]+) ms errors=(\d+)")
target_ms = {
    "A0-R": 250,
    "A0-P": 1000,
    "short": 800,
    "zero": 800,
    "mixed": 800,
    "page": 300,
    "password": 1000,
}


def parse(path):
    log = path.read_text()
    window = re.search(r"sample (\d+)s warm (\d+)s", log)
    measured = {
        name: dict(
            n=int(count),
            p95_ms=float(p95),
            p99_ms=float(p99),
            maximum_ms=float(maximum),
            errors=int(errors),
        )
        for name, count, p95, p99, maximum, errors in timing.findall(log)
    }
    over = [k for k, limit in target_ms.items() if k in measured and measured[k]["p95_ms"] >= limit]
    counters = {
        k: int(v)
        for k, v in re.findall(
            r"(completed|throttled|truncated|peakHeapSys|maxWAL|maxBackup|dbAndWAL|guard|backupIncludingUnverified)=(\d+)",
            log,
        )
    }
    state = "incomplete"
    if "signal: terminated" in log:
        state = "stopped"
    elif "--- FAIL: TestMixedWindow" in log:
        state = "failed"
    elif "--- PASS: TestMixedWindow" in log:
        state = "measured-over-target" if over else "measured"
    return {
        "file": path.name,
        "state": state,
        "requestedSeconds": int(window[1]) if window else None,
        "requestedWarmSeconds": int(window[2]) if window else None,
        "counters": counters,
        "timing": measured,
        "overTarget": over,
    }


if __name__ == "__main__":
    # The signal log is also retained under long-hot-3.txt. Never double count.
    paths = []
    for pattern in ("long-hot-*.txt", "mixed-*.txt", "cold-*.txt", "overlap-*.txt"):
        paths.extend(p for p in root.glob(pattern) if p.name != "mixed-stopped.txt")
    entries = [parse(p) for p in sorted(set(paths)) if "TestMixedWindow" in p.read_text()]
    if not entries:
        raise SystemExit("No local mixed-load evidence to summarize")
    output = {"p95TargetsMs": target_ms, "runs": entries}
    (root / "mixed-summary.json").write_text(json.dumps(output, indent=2) + "\n")
    for run in entries:
        print(run["file"], run["state"], run["counters"].get("completed", "incomplete"))
