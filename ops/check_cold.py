"""Verify exactly three independent cold-start evidence files without contacting a service."""

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measure_evidence import covered_clock


def check_runs(samples):
    if (
        len(samples) != 3
        or len({d["run"] for d in samples}) != 3
        or len({d["image"] for d in samples}) != 1
    ):
        raise ValueError("three fresh installations and the same image are required")
    grants = set()
    starts = set()
    for d in samples:
        if not (
            d["cold_only"]
            and d["profile"] == "candidate"
            and d["outcome"] == "passed"
            and d["memory_limit_mib"] == 320
            and d["go_memory_mib"] == 160
            and d["cpu_limit"] == 1.5
            and not d["volumes_retained"]
            and d["offline"]["inspect"]
            and d["offline"]["stopped"]
        ):
            raise ValueError("incomplete or unsuccessful cold start; retain evidence")
        expected = [x for x in d["actions"] if x["http"] == 503]
        if (
            len(expected) != 1
            or expected[0]["category"] != "expected-unclaimed"
            or not d["unclaimed_probe_verified"]
        ):
            raise ValueError("unexpected 503; inspect the original operation")
        writes = [x for x in d["actions"] if x["action"] == "grant"]
        if [g["grant_scope"] for g in writes] != ["new", "existing"] or any(
            g["http"] != 200 or g["result"] != "ok" or not g["op"] for g in writes
        ):
            raise ValueError("missing or failed authorization")
        grants.update(g["op"] for g in writes)
        query, rights = d["diagnostics"]
        if not (
            query["action"] == "query"
            and query["op"] == writes[-1]["op"]
            and query["same_id"]
            and query["matches_action"]
            and query["state"] == "done"
            and rights["action"] == "snapshot"
            and rights["device_active"]
            and rights["rights_match"]
        ):
            raise ValueError("original operation or granted rights not confirmed")
        points = {x["step"]: x for x in d["checkpoints"]}
        if set(points) != {
            "initialized",
            "before-grant-new",
            "after-grant-new",
            "before-grant-existing",
            "after-grant-existing",
            "stopped",
        }:
            raise ValueError("incomplete commit evidence")
        for entry in points.values():
            c = entry["commits"]
            if not (
                c["consistent"]
                and c["data"]["seq"] == c["guard"]["seq"]
                and c["data"]["commit"] == c["guard"]["commit"]
                and not c["data"]["pending"]
                and not c["guard"]["pending"]
            ):
                raise ValueError("ambiguous committed state")
        initial = points["initialized"]["commits"]["data"]
        starts.add(initial["commit"])
        for scope in ("new", "existing"):
            before = points["before-grant-" + scope]["commits"]["data"]
            after = points["after-grant-" + scope]["commits"]["data"]
            if after["seq"] != before["seq"] + 1 or after["commit"] == before["commit"]:
                raise ValueError("expected one matching grant decision")
        if (
            initial["seq"] != 0
            or not points["stopped"]["commits"]["guard"]["clean"]
            or not d["events"]
        ):
            raise ValueError("missing empty start, clean shutdown or memory evidence")
        counts = {k: int(n) for k, n in (line.split() for line in d["events"])}
        if any(
            counts.get(k) != 0 for k in ("oom", "oom_kill", "max")
        ) or not covered_clock(d):
            raise ValueError("resource pressure or incomplete or unstable clock")
    if len(grants) != 6 or len(starts) != 3:
        raise ValueError("operations or volumes were reused")
    return "Three independent cold starts, six confirmed grant requests and three expected pre-claim 503 responses"


if __name__ == "__main__":
    print(check_runs([json.loads(Path(p).read_bytes()) for p in sys.argv[1:]]))
