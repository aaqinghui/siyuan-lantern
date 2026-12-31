"""Notify a local operator when both image jobs finish. No approvals, downloads or writes."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci import HOSTS, OWNER_ID
from contract import COMMIT, REPOSITORY_ID, Refuse, require, version
from release_check import get

PREPARE_ID = 474570290
IMAGES = {f"image ({a}, {h})": h for a, h in HOSTS.items()}


def ready(api, tag, commit, run, attempt):
    require(tag.startswith("v") and version(tag[1:]) > (0, 6, 1)
            and re.fullmatch(COMMIT, commit) and min(run, attempt) > 0, "wrong target")
    route = f"/actions/runs/{run}"
    listing = api(f"{route}/attempts/{attempt}/jobs?per_page=100")
    jobs = {job["name"]: job for job in listing["jobs"]}
    require(len(jobs) == len(listing["jobs"]) == listing["total_count"]
            and set(jobs) <= {"check", "index", *IMAGES}, "unexpected jobs")
    for name, job in jobs.items():
        require((job["head_sha"], job["run_id"], job["run_attempt"]) == (commit, run, attempt)
                and job["conclusion"] in (None, "success"), "wrong attempt or failed job")
        if name == "index":
            require(job["status"] in ("waiting", "queued", "pending", "requested")
                    and job["conclusion"] is None, "index already advanced")
    if not all(jobs.get(name, {}).get("conclusion") == "success" for name in ("check", *IMAGES)):
        return False
    for name, host in IMAGES.items():
        job = jobs[name]
        passed = [s["name"] for s in job["steps"] if s["conclusion"] == "success"]
        require(job["status"] == "completed" and job["labels"] == [host]
                and "Build, validate distribution rights and smoke the exact image" in passed
                and "Seal the exact smoke-tested configuration and layers" in passed
                and sum("actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9" in s
                        for s in passed) == 2, "missing image evidence")
    with ThreadPoolExecutor(max_workers=3) as pool:
        row, ref, wait = pool.map(api, (route, "/git/ref/tags/" + tag, route + "/pending_deployments"))
    require(row["id"] == run and row["run_attempt"] == attempt and row["head_sha"] == commit
            and row["head_branch"] == tag and row["event"] == "push"
            and row["status"] in ("waiting", "in_progress")
            and row["repository"]["id"] == row["head_repository"]["id"] == REPOSITORY_ID
            and row["actor"]["id"] == row["triggering_actor"]["id"] == OWNER_ID
            and row["workflow_id"] == PREPARE_ID and row["path"] == ".github/workflows/prepare.yml"
            and ref["object"]["type"] == "commit" and ref["object"]["sha"] == commit,
            "run or tag changed")
    if not wait:
        return False
    require([item["environment"]["name"] for item in wait] == ["private-package"],
            "unexpected approval")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("commit")
    parser.add_argument("run", type=int)
    parser.add_argument("attempt", type=int)
    args = parser.parse_args()
    deadline = time.monotonic() + 15 * 60
    while time.monotonic() < deadline:
        if ready(get, **vars(args)):
            print("\a两架构已完成，请启动独立交接核验。收到导入及回读凭据后再审批索引。", flush=True)
            print(args.tag, args.commit, args.run, args.attempt)
            return
        time.sleep(8)
    raise Refuse("watch expired")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit("交接提醒已停止，请核实原运行。错误类型 " + type(error).__name__)
