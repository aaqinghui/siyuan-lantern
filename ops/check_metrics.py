"""Fail a native CI smoke run when monitoring is incomplete or its budget is exceeded."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measure_evidence import covered_clock

d = json.load(open(sys.argv[2]))
if not covered_clock(d):
    raise SystemExit("clock stepped or full-span sampling is incomplete")
assert d["outcome"]=="passed" and not d["cold_only"] and d["unclaimed_probe_verified"]
assert d["offline"]["stopped"] and d["offline"]["inspect"] and not d["volumes_retained"]
assert all(x["result"]=="ok" for x in d["actions"] if x["action"]=="grant")
assert {
    "empty",
    "admin",
    "browse",
    "publish",
    "login",
    "reader_password",
    "reader_author_overlap",
    "update",
    "backup",
    "asset_upload",
    "asset_get",
    "asset_article_four",
    "withdraw_asset",
    "settle",
} <= d["metrics"].keys()
assert (
    d["attachment_bytes"] == 12 * 1024 * 1024
    and d["arch"] == sys.argv[1]
    and not d["emulation"]
    and d["checkpoint_restart_revoke"]
)
assert not any(
    int(x.split()[1])
    for x in d["events"]
    if x.startswith(("oom ", "oom_kill ", "max "))
)
peak = max(r["sample_max"]["cgroup_peak_since_start"] for r in d["metrics"].values())
assert peak < 256, "insufficient headroom under 320 MiB hard limit"
print("Native smoke passed. Container peak (MiB)", peak)
