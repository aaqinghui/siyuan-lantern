"""Actions-only packaging and scoped transport. No server credential in the signing job."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import event_packet as packet
from contract import (ASSETS, REPO, REPOSITORY_ID, PROMOTE_WORKFLOW_ID, canonical, parse_json,
                      require, sha)
from github_release import Github, run
from registry import Registry, MANIFEST, descriptor
from ci import evidence

ROOT = Path(os.environ.get("RUNNER_TEMP", "/nonexistent"))


def context():
    env = os.environ
    require(env["GITHUB_REPOSITORY"] == REPO and env["GITHUB_REPOSITORY_ID"] == str(REPOSITORY_ID)
            and env["GITHUB_EVENT_NAME"] == "release" and env["GITHUB_REF_PROTECTED"] == "true"
            and env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"] == "aaqinghui"
            and env["GITHUB_RUN_ATTEMPT"] == "1" and env["RUNNER_ENVIRONMENT"] == "github-hosted",
            "invalid sender")
    event = parse_json(Path(env["GITHUB_EVENT_PATH"]).read_bytes())
    rel = event["release"]
    require(event["action"] == "published" and event["sender"]["id"] == packet.OWNER
            and not rel["draft"] and not rel["prerelease"] and env["GITHUB_REF"] == "refs/tags/" + rel["tag_name"],
            "not an owner publication")
    return rel["id"], env["GITHUB_SHA"], int(env["GITHUB_RUN_ID"])


def proofs(data):
    with tempfile.TemporaryDirectory(dir=ROOT) as d:
        p = Path(d, "subject")
        p.write_bytes(data)
        run("gh", "attestation", "download", str(p), "--repo", REPO, "--limit", "100", cwd=d)
        value = Path(d, "sha256:" + sha(data) + ".jsonl").read_bytes()
        require(0 < len(value) <= 512 << 10, "missing or oversized proof set")
        return packet.encode(value)


def collect(gh, rid, *, predecessor=None):
    remote = gh.api("releases/" + str(rid))
    bundle, files = gh.snapshot(rid)
    gh.verify(*bundle)
    meta, raw, package, receipt = bundle
    require(gh.receipt_count(receipt) >= 2, "missing promotion")
    require(predecessor is None or predecessor == meta["version"], "wrong predecessor version")
    evidence(lambda x: gh.api(x.lstrip("/")), meta["commit"], predecessor=predecessor)
    release = {k: remote[k] for k in ("id", "tag_name", "draft", "prerelease", "published_at", "immutable")}
    release["assets"] = [{k: a[k] for k in ("name", "size", "digest", "id", "state")} for a in remote["assets"]]
    # The independently fetched metadata above is reconciled with all five
    # verified bytes again by packet.release. Never reuse a mutable draft.
    require(set(files) == ASSETS, "incomplete immutable release")
    with ThreadPoolExecutor(max_workers=3) as pool:
        bundles = {key: pool.submit(proofs, data)
                   for key, data in (("manifest", raw), ("zip", package), ("receipt", receipt))}
        row = dict(commit=meta["commit"], release=release,
                   files={k: packet.encode(v) for k, v in files.items()},
                   proofs={k: v.result() for k, v in bundles.items()})
    require(packet.release(row) == bundle, "changed release during collection")
    return row


def stage():
    rid, commit, run_id = context()
    gh = Github()
    require(gh.api("")["id"] == REPOSITORY_ID and gh.api("actions/runs/" + str(run_id))["workflow_id"]
            == PROMOTE_WORKFLOW_ID, "unexpected workflow")
    # Read-only, after promotion. The reviewed predecessor is only a hint
    # until the signed current manifest confirms it. No writes before join.
    previous = parse_json(Path("review/compatibility.json").read_bytes())["previous"]
    from contract import version
    version(previous)
    with ThreadPoolExecutor(max_workers=2) as pool:
        latest = pool.submit(collect, gh, rid)
        older = gh.api("releases/tags/v" + previous)
        prior = pool.submit(collect, gh, older["id"], predecessor=previous)
        current, before = latest.result(), prior.result()
    meta = packet.release(current)[0]
    require(meta["commit"] == commit and meta["previous"] == previous
            and gh.pending(previous) == rid, "queue changed")
    require(gh.api("compare/" + before["commit"] + "..." + commit)["status"] == "ahead",
            "unrelated predecessor")
    pair = [before, current]
    (ROOT / "pair.json").write_bytes(canonical(pair))
    (ROOT / "dispatch.json").write_bytes(canonical(packet.event_for(pair, run_id, int(time.time()))))


def seal():
    rid, commit, run_id = context()
    header = (ROOT / "dispatch.json").read_bytes()
    event = parse_json(header)
    pair = parse_json((ROOT / "pair.json").read_bytes())
    require(canonical(packet.event_for(pair, run_id, event["issued"])) == header and
            event["after"]["release_id"] == rid and event["after"]["commit"] == commit, "unsigned drift")
    signature = proofs(header)
    result = canonical({"event": event, "pair": pair, "signature": signature})
    require(len(result) <= packet.LIMIT, "oversized delivery")
    packet.fresh(event, int(time.time()))
    (ROOT / "lantern.event").write_bytes(result)


class Delivery(Registry):
    base = packet.ROUTE
    user = "lantern-delivery"


def send():
    rid, commit, run_id = context()
    data = (ROOT / "lantern.event").read_bytes()
    require(len(data) <= packet.LIMIT, "oversized delivery")
    event = parse_json(data)["event"]
    require(event["run_id"] == run_id and event["after"]["release_id"] == rid and
            event["after"]["commit"] == commit, "different publication")
    packet.fresh(event, int(time.time()))
    channel = Delivery(os.environ["EVENT_HOST"], os.environ["EVENT_PASSWORD"])
    # Config and payload are public signed data only. Commit one fixed wake tag last.
    config = canonical({"schema": 1, "event": sha(data)})
    manifest = canonical({"schemaVersion": 2, "mediaType": MANIFEST,
                          "config": descriptor(packet.MEDIA, config),
                          "layers": [descriptor(packet.MEDIA, data)]})
    channel.denied(packet.ROUTE + "manifests/" + packet.TAG)
    channel._blob(config)
    channel._blob(data)
    packet.fresh(event, int(time.time()))
    channel._manifest(packet.TAG, manifest, MANIFEST)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        {"stage": stage, "seal": seal, "send": send}[sys.argv[1]]()
    except Exception as exc:
        sys.exit("Delivery stopped; inspect by release ID, never replay blindly: " + type(exc).__name__)
