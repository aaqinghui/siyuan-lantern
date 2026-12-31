"""Bounded transport for a promoted, direct successor and its real signed predecessor."""
from __future__ import annotations
import base64
from datetime import datetime, timezone
import re
from contract import (ASSETS, COMMIT, PLUGIN, PROMOTE_WORKFLOW_ID, REPO, REPOSITORY_ID,
                      STORAGE, canonical, parse_json, release_record, require, sha, version)

LIMIT = 8 << 20
LIFETIME = 1800
OWNER = 152708106
MEDIA = "application/vnd.lantern.release-event.v1+json"
ROUTE = "/v2/siyuan-lantern-events/"
TAG = "dispatch-v1"


def encode(raw):
    return base64.b64encode(raw).decode("ascii")


def decode(text, maximum):
    require(type(text) is str and 0 < len(text) <= 4 * ((maximum + 2) // 3), "event part length")
    raw = base64.b64decode(text, validate=True)
    require(len(raw) <= maximum and encode(raw) == text, "bad event part")
    return raw


def epoch(text):
    require(type(text) is str and text.endswith("Z"), "UTC time required")
    return int(datetime.fromisoformat(text[:-1] + "+00:00").astimezone(timezone.utc).timestamp())


def release(row):
    """Rebuild GitHub's five-asset record from the actual file bytes, never from a status flag."""
    require(set(row) == {"commit", "release", "files", "proofs"} and
            set(row["files"]) == ASSETS and set(row["proofs"]) == {"zip", "manifest", "receipt"},
            "incomplete delivery")
    r = row["release"]
    require(set(r) == {"id", "tag_name", "published_at", "draft", "prerelease", "immutable", "assets"}
            and len(r["assets"]) == 5 and all(set(a) == {"name", "id", "digest", "size", "state"}
                                               for a in r["assets"]), "unexpected release record")
    epoch(r["published_at"])
    blobs = {name: decode(raw, LIMIT if name == "package.zip" else 1 << 20)
             for name, raw in row["files"].items()}
    raw, package = blobs.pop("release.json"), blobs.pop("package.zip")
    meta, receipt = release_record(r, row["commit"], raw, package, blobs)
    require(canonical(meta) == raw and canonical(meta.get("storage")) == canonical(STORAGE),
            "unknown migration or noncanonical release")
    return meta, raw, package, receipt


def descriptor(record):
    meta, raw, package, receipt = record
    return dict(release_id=parse_json(receipt)["release_id"], commit=meta["commit"],
                version=meta["version"], index=meta["index"], images=meta["images"],
                package=sha(package), receipt=sha(receipt))


def event_for(rows, run_id, issued):
    require(type(rows) is list and len(rows) == 2 and type(run_id) is int and run_id > 0
            and type(issued) is int and issued > 0, "invalid event identity")
    inputs = [release(row) for row in rows]
    before, after = map(descriptor, inputs)
    require(version(before["version"]) < version(after["version"]) and
            before["version"] == inputs[1][0]["previous"] and
            before["release_id"] != after["release_id"] and before["commit"] != after["commit"],
            "non-direct or repeated release")
    published = epoch(rows[1]["release"]["published_at"])
    require(published <= issued <= published + LIFETIME and
            epoch(rows[0]["release"]["published_at"]) < published, "stale publication")
    return dict(schema=1, repository=REPO, repository_id=REPOSITORY_ID, owner_id=OWNER,
                workflow_id=PROMOTE_WORKFLOW_ID, run_id=run_id, event="published", plugin=PLUGIN,
                before=before, after=after, issued=issued, expires=issued + LIFETIME,
                pair_sha256=sha(canonical(rows)))


def fresh(event, now):
    require(type(now) is int and type(event["issued"]) is int and
            event["issued"] <= now < event["expires"] == event["issued"] + LIFETIME,
            "not current")


def authenticate(content, verifier, now):
    require(type(content) is bytes and 0 < len(content) <= LIMIT, "packet size")
    packet = parse_json(content)
    require(set(packet) == {"event", "pair", "signature"} and canonical(packet) == content,
            "noncanonical event")
    event = packet["event"]
    fresh(event, now)
    target = event["after"]
    version(target["version"])
    require(re.fullmatch(COMMIT, target["commit"]) and
            event["pair_sha256"] == sha(canonical(packet["pair"])), "payload mismatch")
    verifier("dispatch.json", canonical(event), decode(packet["signature"], 512 << 10),
             "promote", target, event)
    expected = event_for(packet["pair"], event["run_id"], event["issued"])
    require(canonical(expected) == canonical(event), "signed identity drift")
    verified = []
    for row in packet["pair"]:
        item = release(row)
        identity = descriptor(item)
        for name, data, purpose, workflow in (
            ("release.json", item[1], "manifest", "prepare"),
            ("package.zip", item[2], "zip", "prepare"),
            ("draft-assets.json", item[3], "receipt", "prepare"),
            ("promotion.json", item[3], "receipt", "promote"),
        ):
            verifier(name, data, decode(row["proofs"][purpose], 512 << 10), workflow, identity, None)
        verified.append(item)
    return event, verified
