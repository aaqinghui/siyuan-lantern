"""Pull-only, replay-safe deployment. Install this controller separately from releases."""

from __future__ import annotations
from contextlib import contextmanager
import argparse
import re
import time
import stat
import fcntl
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import (
    CONTRACT,
    SHA,
    COMMIT,
    REPO,
    PLUGIN,
    PROMOTE_WORKFLOW_ID,
    Refuse,
    canonical,
    parse_json,
    require,
    sha,
    version,
)
import original
from github_release import Github
from host import Host, fsync_dir, GATE

STATE = Path("/var/lib/lantern-update")
SETTINGS = Path("/etc/lantern-update/host.json")


def atomic(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(canonical(value))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fsync_dir(path.parent)


def _verified_point(point, release):
    require(
        isinstance(point, dict)
        and point.get("receipt") == release["receipt"]
        and isinstance(point.get("backup_sha256"), str)
        and re.fullmatch(SHA, point["backup_sha256"])
        and point["backup_sha256"] == point.get("drill_sha256"),
        "recovery evidence missing",
    )
    return dict(point)


def _current_point(state):
    current = state["active"]
    # Settled R4 state stored these two values directly on the active installation.
    point = {
        "receipt": state.get("recovery_receipt", current["receipt"]),
        "backup_sha256": state.get("backup_sha256"),
        "drill_sha256": state.get("drill_sha256"),
    }
    return _verified_point(point, current)


def _activate_point(point, release):
    verified = _verified_point(point, release)
    return {
        "recovery_receipt": verified["receipt"],
        "backup_sha256": verified["backup_sha256"],
        "drill_sha256": verified["drill_sha256"],
    }


def _candidate_point(state):
    pending = state.get("pending")
    point = state.get("candidate_recovery")
    require(
        pending
        and isinstance(point, dict)
        and point.get("receipt") == pending["receipt"],
        "missing pre-switch recovery point or candidate identity",
    )
    return point


def _confirmed_base(state, active):
    key = active["receipt"]
    row = state.get("store_seen", {}).get(key)
    target = state.get("store_targets", {}).get(key)
    require(
        row
        and target
        and row["release"] == active["release"]
        and row["version"] == active["version"]
        and re.fullmatch(SHA, row["package"])
        and all(
            row[field] == target.get(field)
            for field in ("release", "version", "package", "commit")
        ),
        "no verified market predecessor",
    )
    return {"version": active["version"], "sha256": row["package"]}


def _skips(state):
    records = state.get("unpromoted_skips", {})
    require(isinstance(records, dict), "invalid release exclusion journal")
    for key, r in records.items():
        require(
            isinstance(r, dict)
            and r.get("action") == "skip-unpromoted"
            and type(r.get("release_id")) is int
            and str(r["release_id"]) == key
            and r["release_id"] > 0
            and type(r.get("approved_at")) is int
            and type(r.get("exclusive_until")) is int
            and 30 <= r["exclusive_until"] - r["approved_at"] <= 600
            and isinstance(r.get("freeze"), dict)
            and r["freeze"].get("workflow_id") == PROMOTE_WORKFLOW_ID
            and isinstance(r["freeze"].get("updated_at"), str)
            and r["freeze"]["updated_at"]
            and re.fullmatch(SHA, r["freeze"].get("runs_sha256", ""))
            and re.fullmatch(COMMIT, r.get("commit", ""))
            and all(
                re.fullmatch(SHA, r.get(name, ""))
                for name in (
                    "receipt_sha256",
                    "active_receipt",
                    "evidence_sha256",
                    "state_sha256",
                )
            )
            and version(r["previous"]) < version(r["version"]),
            "invalid release exclusion",
        )
    return records


def _next_release(gh, state):
    active = state["active"]
    rejected = state.get("quarantined", [])
    skipped = _skips(state)
    if skipped:
        return gh.pending(active["version"], rejected, skipped)
    return gh.pending(active["version"], rejected)


def _skip_candidate(gh, host, state, release_id, *, save=None, prior=None):
    """Plans are read-only. Reviewed conflicts isolate the current installation."""
    require(
        state.get("phase") in ("settled", "withdrawn")
        and not state.get("pending")
        and not state.get("rollback")
        and type(release_id) is int
        and release_id > 0,
        "only an unused next release may be reviewed",
    )
    original.persisted(host, state)
    active = state["active"]
    verify_local_release(active)
    _confirmed_base(state, active)
    require(
        active["release"] != release_id
        and release_id not in state.get("quarantined", [])
        and str(release_id) not in _skips(state)
        and _next_release(gh, state) == release_id,
        "not the first pending stable release",
    )
    current = gh.fetch(active["release"])
    gh.verify(*current)
    require(
        sha(current[-1]) == active["receipt"]
        and current[0]["version"] == active["version"]
        and current[0]["images"]["amd64"] == active["image"],
        "active release identity changed",
    )
    bundle = gh.fetch(release_id)
    meta = bundle[0]
    key = sha(bundle[-1])
    require(
        meta["contract"] == active["contract"] == CONTRACT
        and meta["data"] == active["data"] == 1
        and meta["previous"] == active["version"]
        and version(meta["version"]) > version(active["version"])
        and re.fullmatch(COMMIT, meta["commit"]),
        "skip would lose a required transition",
    )
    # store_targets is journaled with switching, before isolation or startup.
    for table in ("store_targets", "store_seen"):
        for receipt, row in state.get(table, {}).items():
            require(
                receipt != key
                and row["release"] != release_id
                and row["version"] != meta["version"]
                and row["commit"] != meta["commit"],
                "previously attempted or visible release",
            )
    for row in (active, state.get("prior")):
        if row:
            require(
                row["release"] != release_id
                and row["receipt"] != key
                and row["version"] != meta["version"],
                "previously active release",
            )
    require(key not in state.get("withdrawn_releases", {}), "withdrawn release")
    checked = None
    if original.disabled(host):
        original.policy(current[0])
        original.policy(meta)
        checked = original.review_witness(host, state, save, prior)
    else:
        host.evidence(_current_point(state)["backup_sha256"])
    host.healthy(active["image"])
    host.business(active["image"])
    freeze = gh.confirm_unpromoted(bundle)
    require(_next_release(gh, state) == release_id, "release queue changed")
    return (
        {
            "action": "skip-unpromoted",
            "state_sha256": sha(canonical(state)),
            "active_receipt": active["receipt"],
            "release_id": release_id,
            "version": meta["version"],
            "previous": meta["previous"],
            "commit": meta["commit"],
            "receipt_sha256": key,
            "freeze": freeze,
        },
        bundle,
        checked,
    )


def skip_plan(gh, host, state, release_id):
    plan, bundle, _ = _skip_candidate(gh, host, state, release_id)
    gh.recheck_unpromoted(bundle, plan["freeze"])
    return plan


def skip_reviewed(gh, host, state, save, path, now=None, *, prior=None):
    info = path.lstat()
    require(
        stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o077,
        "unsafe skip review permissions",
    )
    entry = parse_json(path.read_bytes())
    require(
        entry.get("action") == "skip-unpromoted"
        and entry.get("state_sha256") == sha(canonical(state))
        and type(entry.get("approved_at")) is int
        and re.fullmatch(SHA, entry.get("evidence_sha256", "")),
        "skip review missing",
    )

    def inside_window():
        current = time.time() if now is None else now
        # An independent owner must guarantee exclusive change control until
        # this deadline. Leave 30 s for the local atomic write and fsync.
        return (
            type(entry.get("exclusive_until")) is int
            and entry["approved_at"] <= current <= entry["exclusive_until"] - 30
            and entry["exclusive_until"] <= entry["approved_at"] + 600
        )

    require(inside_window(), "exclusive owner window missing or expired")
    if original.disabled(host) and prior is None:
        prior = check_recovery_input(host, state, "skip-unpromoted", save)
    plan, bundle, checked = _skip_candidate(
        gh, host, state, entry.get("release_id"), save=save, prior=prior
    )
    require(
        set(entry) == set(plan) | {"approved_at", "evidence_sha256", "exclusive_until"}
        and all(entry[name] == value for name, value in plan.items()),
        "expired or changed skip review",
    )
    fresh = {
        **state,
        "unpromoted_skips": {**_skips(state), str(entry["release_id"]): entry},
    }
    if checked is not None:
        fresh["volume_check"] = checked
    # The queue lookup and approval comparison above may have taken time.
    # Under state_lock and the owner freeze, recheck BOTH remote observations
    # around signature reads. Nothing below can reach GitHub or the host.
    gh.recheck_unpromoted(bundle, plan["freeze"])
    require(
        inside_window() and entry["state_sha256"] == sha(canonical(state)),
        "exclusive window or reviewed state changed before commit",
    )
    save(fresh)
    state.update(fresh)
    return "unpromoted release excluded by review; predecessor unchanged"


def _from_settled(gh, host, state, save, requested=None):
    original.persisted(host, state)
    # Persist the read-only phase before any provider call. A queued release must
    # never cause an unverified, withdrawn or substituted current package to be skipped.
    _skips(
        state
    )  # Reject incomplete legacy exclusions before changing the saved phase.
    active = dict(state["active"])
    state["phase"] = "verifying"
    save(state)
    result = _apply(gh, host, state, save, active["release"])
    require(
        state["phase"] == "settled" and state["active"] == active,
        "active release not reverified",
    )
    _confirmed_base(state, active)
    automatic = requested is None
    if automatic:
        requested = _next_release(gh, state)
    if requested is None or requested == active["release"]:
        return result
    return _apply(gh, host, state, save, requested, queue_checked=automatic)


def reconcile(gh, host, state, save, release_id, adopt=False, retry_store=False):
    original.persisted(host, state)
    if state.get("phase") == "settled" and not adopt:
        return _from_settled(gh, host, state, save, release_id)
    return _apply(gh, host, state, save, release_id, adopt, retry_store)


def _apply(
    gh,
    host,
    state,
    save,
    release_id,
    adopt=False,
    retry_store=False,
    *,
    queue_checked=False,
):
    original.persisted(host, state)
    require(
        state.get("phase")
        in {
            "settled",
            "healthy",
            "publishing",
            "verifying",
            "adopt",
            "adopting",
            "withdrawn",
        }
        and adopt == (state.get("phase") in ("adopt", "adopting")),
        "interrupted deployment requires inspection",
    )
    require(
        release_id not in state.get("quarantined", [])
        and str(release_id) not in _skips(state),
        "quarantined release cannot be selected",
    )
    args = gh.fetch(release_id)
    meta, raw, package, receipt = args
    gh.verify(*args)
    if original.disabled(host):
        original.policy(meta)
    v = meta["version"]
    require(
        not any(
            v == r["version"]
            or meta["commit"] == r["commit"]
            or sha(receipt) == r["receipt_sha256"]
            for r in _skips(state).values()
        ),
        "reviewed release identity cannot be reused",
    )
    target = meta["images"]["amd64"]
    key = sha(receipt)
    action = {
        "version": v,
        "image": target,
        "release": release_id,
        "receipt": key,
        "contract": meta["contract"],
        "data": meta["data"],
    }

    if adopt:
        require(
            state == {"phase": "adopt"}
            or (
                original.disabled(host)
                and state["phase"] == "adopting"
                and state["active"] == action
                and not state.get("pending")
                and not state.get("store_targets")
            ),
            "cannot adopt twice or change the first release",
        )

    def phase(name, **kwargs):
        state.update(phase=name, **kwargs)
        save(state)

    # The receipt binds the immutable release ID, tag, commit and all five asset
    # IDs and digests. A previously seen version can never regain upload authority.
    observation = {
        "release": release_id,
        "version": v,
        "commit": meta["commit"],
        "package": meta["sha256"],
    }
    retired = state.get("withdrawn_releases", {})
    if key in retired:
        require(retired[key]["identity"] == observation, "withdrawn identity changed")
        return "withdrawn release remains blocked"
    blocked = [item["identity"]["version"] for item in retired.values()]
    require(v not in blocked, "withdrawn version cannot be replaced")
    store_meta = {
        **meta,
        "release_id": release_id,
        "receipt_sha256": key,
        "withdrawn_versions": blocked,
    }
    # Retried and resumed promotions must use the same predecessor as preflight.
    old = state.get("active")
    binding = {**observation, "service_previous": meta["previous"]}
    prior_binding = state.get("store_targets", {}).get(key)
    if prior_binding is not None:
        require(
            all(prior_binding.get(field) == value for field, value in binding.items()),
            "store binding changed",
        )
        if "store_previous" in prior_binding:
            binding["store_previous"] = prior_binding["store_previous"]
    if old and version(v) > version(old["version"]):
        require(
            queue_checked or _next_release(gh, state) == release_id,
            "earlier stable release requires review",
        )
        if state["phase"] == "withdrawn":
            record = retired.get(old["receipt"])
            require(
                record
                and record["identity"] == state["store_seen"].get(old["receipt"])
                and record["identity"]["version"] == old["version"],
                "missing reviewed withdrawal",
            )
            base = record["store_previous"]
        else:
            base = _confirmed_base(state, old)
        require(binding.get("store_previous", base) == base, "market predecessor drift")
        binding["store_previous"] = base
    elif adopt:
        binding["store_previous"] = None
    elif "store_previous" not in binding:
        # Reconstruct an older binding only from an approved withdrawal or an
        # already verified record, never from a version string in the catalog.
        predecessor = [
            (r, entry)
            for r, entry in state.get("store_seen", {}).items()
            if entry["version"] == meta["previous"]
        ]
        if predecessor:
            require(len(predecessor) == 1, "ambiguous previous release")
            identity, entry = predecessor[0]
            binding["store_previous"] = (
                retired[identity]["store_previous"]
                if identity in retired
                else {"version": entry["version"], "sha256": entry["package"]}
            )
    if "store_previous" in binding:
        store_meta["store_previous"] = binding["store_previous"]
    seen = state.get("store_seen", {})
    require(
        isinstance(seen, dict) and (key not in seen or seen[key] == observation),
        "invalid market observation",
    )
    for observed_key, row in seen.items():
        require(
            observed_key == key
            or (row["release"] != release_id and row["version"] != v),
            "changed market identity",
        )

    def remember():
        state.setdefault("store_seen", {})[key] = observation

    if not adopt:
        if version(v) < version(old["version"]):
            return "older release ignored"
        if v == old["version"]:
            require(old == action, "same version with changed identity")
            if prior_binding != binding:
                # Upgrade an R3 unresolved state only after authenticating its exact release.
                state.setdefault("store_targets", {})[key] = binding
                save(state)
        else:
            require(
                state["phase"] in ("settled", "withdrawn")
                and meta["previous"] == old["version"]
                and old["data"] == meta["data"] == 1
                and old["contract"] == meta["contract"] == CONTRACT,
                "missing transition or incompatible rollback",
            )
    if adopt or v != old["version"]:
        previous = target if adopt else old["image"]
        if adopt and original.disabled(host):
            host.preflight(previous, target, adopt=True)
        else:
            host.preflight(previous, target)
        host.healthy(previous)
        if original.disabled(host):
            baseline = original.prepare(gh, host, state, action, meta, adopt, save)
        try:
            status = host.market(
                store_meta, package, "verify" if key in seen else "preflight"
            )
            if status == "verified":
                remember()
                if adopt and original.disabled(host):
                    save(state)
            require(
                (status == "absent" and key not in seen)
                or (adopt and status == "verified"),
                "plugin visible before service transition",
            )
        except Exception:
            if not adopt:
                # Visibility changed between the first check and candidate preflight.
                phase("verifying" if state["phase"] == "settled" else state["phase"])
            raise
        if original.disabled(host):
            original.activate(
                host, state, phase, action, binding, baseline, adopt, save
            )
        else:
            # Candidate inputs are tentative until preflight succeeds. Persist the
            # predecessor and the pending receipt in the same atomic state write.
            # Observations are independent and must survive a failed preflight.
            phase(
                "switching",
                store_targets={**state.get("store_targets", {}), key: binding},
                pending=action,
                rollback=None if adopt else old,
                rollback_recovery=None if adopt else _current_point(state),
                candidate_recovery={
                    "receipt": key,
                    "backup_sha256": None,
                    "drill_sha256": None,
                },
            )
            started = False
            host.isolate()
            try:
                host.stop(previous)
                host.inspect(previous)
                digest = host.checkpoint(previous)
                require(re.fullmatch(SHA, digest), "invalid checkpoint reference")
                phase(
                    "checkpoint",
                    candidate_recovery={
                        **_candidate_point(state),
                        "backup_sha256": digest,
                    },
                )
                require(
                    host.rehearse(previous, target, digest) == digest,
                    "independent restore failed",
                )
                phase(
                    "drilled",
                    candidate_recovery={
                        **_candidate_point(state),
                        "drill_sha256": digest,
                    },
                )
                host.inspect(target)
                started = True
                host.start(target)
                host.healthy(target)
            except Exception:
                phase("recovering")
                try:
                    if started:
                        host.stop(target)
                    host.rollback_capable(previous)
                    host.inspect(previous)
                    host.start(previous)
                    host.healthy(previous)
                    host.reopen()
                    host.business(previous)
                except Exception:
                    phase("isolated")
                    host.isolate()
                    raise Refuse(
                        "cannot prove rollback compatibility; keep isolated"
                    ) from None
                if adopt:
                    phase("adoption-failed")
                else:
                    phase(
                        "rolled-back",
                        active=old,
                        **_activate_point(state["rollback_recovery"], old),
                    )
                raise Refuse("previous service restored; review required") from None
            phase(
                "switch-verified",
                active=action,
                prior=old,
                **_activate_point(_candidate_point(state), action),
            )
            try:
                host.reopen()
                host.business(target)
            except Exception:
                phase("isolated")
                host.isolate()
                raise Refuse("post-maintenance business check failed") from None
            phase(
                "healthy",
                pending=None,
                candidate_recovery=None,
                rollback=None,
                rollback_recovery=None,
            )
    # Never manufacture a checkpoint or accept one as a volume witness.
    if original.disabled(host):
        original.verify_active(host, state, save)
    else:
        host.evidence(_current_point(state)["backup_sha256"])
    host.healthy(target)
    host.business(target)
    fresh = gh.fetch(release_id)
    require(fresh[-1] == receipt, "release changed during rollout")
    gh.verify(*fresh)
    if key in state.get("store_seen", {}) or state["phase"] == "verifying":
        require(key in state.get("store_seen", {}), "missing market observation")
        if state["phase"] != "verifying":
            phase("verifying")
        require(
            host.market(store_meta, package, "verify") == "verified",
            "previously visible version disappeared",
        )
        phase("settled")
        return "existing listing verified"
    if state["phase"] == "publishing":
        if not retry_store:
            require(
                host.market(store_meta, package, "verify") == "verified",
                "unknown market outcome",
            )
            remember()
            phase("settled")
            return "store reconciled"
        review = state.get("last_review", {})
        require(
            review.get("action") == "retry-store"
            and review.get("attempt") == state.get("upload_attempt"),
            "upload retry needs a new review",
        )
        status = host.market(store_meta, package, "preflight")
        if status == "verified":
            remember()
            phase("verifying")
            require(
                host.market(store_meta, package, "verify") == "verified",
                "listing changed after retry check",
            )
            phase("settled")
            return "store reconciled"
        require(status == "absent", "ambiguous retry")
    if original.disabled(host):
        # A store retry or slow provider check must not reuse a stale witness.
        original.verify_active(host, state, save)
    phase("publishing", upload_attempt=state.get("upload_attempt", 0) + 1)
    require(
        host.market(store_meta, package, "publish") == "verified", "market not verified"
    )
    remember()
    phase("settled")
    return "service and store verified"


def verify_local_release(row):
    require(
        isinstance(row, dict)
        and type(row.get("release")) is int
        and row["release"] > 0
        and re.fullmatch(SHA, row.get("receipt", ""))
        and re.fullmatch("sha256:" + SHA, row.get("image", ""))
        and row.get("contract") == CONTRACT
        and row.get("data") == 1,
        "invalid or incompatible local release",
    )
    version(row["version"])


def check_recovery_input(host, state, op, save=None, *, prior=None):
    # Also called by the CLI before consuming approval or changing the saved phase.
    checked = None
    original.persisted(host, state)
    if original.disabled(host):
        require(
            op in ("retry-store", "ack-withdrawal", "skip-unpromoted"),
            "no restore or rollback on original volumes",
        )
        require(
            state.get("phase") in ("settled", "withdrawn", "verifying", "publishing"),
            "not a reviewable state",
        )
        checked = original.review_witness(host, state, save, prior)
    if op == "ack-withdrawal":
        require(
            state.get("phase") in ("verifying", "publishing"),
            "only an unresolved publication can be retired",
        )
        current = state["active"]
        verify_local_release(current)
        key = current["receipt"]
        binding = state.get("store_targets", {}).get(key)
        require(
            binding
            and binding["release"] == current["release"]
            and binding["version"] == current["version"]
            and re.fullmatch(COMMIT, binding["commit"])
            and re.fullmatch(SHA, binding["package"])
            and version(binding["service_previous"]) < version(binding["version"])
            and key not in state.get("withdrawn_releases", {}),
            "unbound store release",
        )
    if op == "resume-target":
        point = _candidate_point(state).get("backup_sha256")
        require(
            isinstance(point, str) and re.fullmatch(SHA, point),
            "missing pre-switch recovery point",
        )
        host.evidence(point)
    if op == "bind-first-point":
        require(
            state.get("phase")
            in ("switching", "adoption-failed", "recovering", "isolated")
            and state.get("rollback") is None
            and not _candidate_point(state).get("backup_sha256")
            and state.get("pending")
            and not state.get("active"),
            "not an interrupted first adoption",
        )
    if op in ("restore-previous", "ack-rollback"):
        previous = state.get("rollback")
        pending = state.get("pending")
        verify_local_release(previous)
        verify_local_release(pending)
        point = _verified_point(state.get("rollback_recovery"), previous)
        host.evidence(point["backup_sha256"])
        require(
            version(previous["version"]) < version(pending["version"])
            and previous["release"] != pending["release"]
            and state.get("active") in (previous, pending),
            "broken local rollback chain",
        )
    return checked


def accept_review(path, state, operation, save, now=None, host=None):
    """Consume a local root-owned review bound to this exact persisted phase."""
    now = time.time() if now is None else now
    info = path.lstat()
    require(
        stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o077,
        "unsafe review permissions",
    )
    entry = parse_json(path.read_bytes())
    fields = {"action", "approved_at", "state_sha256", "evidence_sha256"}
    if operation == "ack-withdrawal":
        fields.add("store_previous")
        previous = entry.get("store_previous")
        require(
            previous is None
            or (
                isinstance(previous, dict)
                and set(previous) == {"version", "sha256"}
                and re.fullmatch(SHA, previous["sha256"])
                and version(previous["version"]) < version(state["active"]["version"])
            ),
            "invalid reviewed store predecessor",
        )
    if operation == "bind-first-point":
        fields.add("point_sha256")
        require(
            re.fullmatch(SHA, entry.get("point_sha256", "")) and host is not None,
            "missing reviewed point",
        )
        host.evidence(entry["point_sha256"])
    require(
        set(entry) == fields
        and entry["action"] == operation
        and entry["state_sha256"] == sha(canonical(state))
        and re.fullmatch(SHA, entry["evidence_sha256"])
        and type(entry["approved_at"]) is int
        and 0 <= now - entry["approved_at"] <= 600,
        "stale or mismatched review",
    )
    state["last_review"] = {
        "action": operation,
        "attempt": state.get("upload_attempt"),
        "store_previous": entry.get("store_previous"),
        "active_receipt": state.get("active", {}).get("receipt"),
        "evidence_sha256": entry["evidence_sha256"],
        "bound_state": entry["state_sha256"],
        "point_sha256": entry.get("point_sha256"),
        "approved_at": entry["approved_at"],
    }
    save(state)


def recover(gh, host, state, save, op, *, prior=None):
    current = state["phase"]
    checked = check_recovery_input(host, state, op, save, prior=prior)
    if op == "bind-first-point":
        approval = state.get("last_review", {})
        ref = approval.get("point_sha256")
        require(
            approval.get("action") == op
            and isinstance(ref, str)
            and re.fullmatch(SHA, ref),
            "reviewed first checkpoint missing",
        )
        host.evidence(ref)
        state["candidate_recovery"] = {
            **_candidate_point(state),
            "backup_sha256": ref,
            "drill_sha256": None,
        }
        save(state)
        return "independent point bound; service untouched"
    if op == "ack-withdrawal":
        active = state["active"]
        key = active["receipt"]
        review = state.get("last_review", {})
        require(
            review.get("action") == op
            and review.get("active_receipt") == key
            and "store_previous" in review
            and review.get("attempt") == state.get("upload_attempt")
            and re.fullmatch(SHA, review.get("evidence_sha256", "")),
            "withdrawal review missing",
        )
        binding = state["store_targets"][key]
        identity = {k: binding[k] for k in ("release", "version", "commit", "package")}
        known = state.get("store_seen", {}).get(key)
        require(
            known is None or known == identity,
            "observed version conflicts with withdrawal",
        )
        before = review["store_previous"]
        meta = {
            "repository": REPO,
            "plugin": PLUGIN,
            "version": binding["version"],
            "previous": binding["service_previous"],
            "commit": binding["commit"],
            "sha256": binding["package"],
            "receipt_sha256": key,
            "release_id": binding["release"],
            "store_previous": before,
            "withdrawn_versions": [
                r["identity"]["version"]
                for r in state.get("withdrawn_releases", {}).values()
            ],
        }
        host.healthy(active["image"])
        host.business(active["image"])
        require(
            host.market(meta, b"", "confirm-withdrawal") == "withdrawn",
            "withdrawal not confirmed",
        )
        if checked is not None:
            state["volume_check"] = original.review_witness(host, state, save, checked)
        state.setdefault("store_seen", {})[key] = identity
        state.setdefault("withdrawn_releases", {})[key] = {
            "identity": identity,
            "store_previous": before,
            "evidence_sha256": review["evidence_sha256"],
            "approved_at": review["approved_at"],
        }
        state["phase"] = "withdrawn"
        save(state)
        return (
            "withdrawal recorded; old ZIP permanently blocked; service remains active"
        )
    if op == "retry-store":
        require(current == "publishing", "no uncertain upload")
        if checked is not None and checked != state["volume_check"]:
            state["volume_check"] = checked
            save(state)
        return reconcile(
            gh, host, state, save, state["active"]["release"], retry_store=True
        )
    if op == "ack-rollback":
        require(
            current == "rolled-back" and state.get("rollback"), "no completed rollback"
        )
        old = state["rollback"]
        require(state.get("active") == old, "rollback identity drift")
        host.rollback_capable(old["image"])
        host.healthy(old["image"])
        host.business(old["image"])
        state.setdefault("quarantined", []).append(state["pending"]["release"])
        restored_phase = (
            "withdrawn"
            if old["receipt"] in state.get("withdrawn_releases", {})
            else "settled"
        )
        state.update(
            phase=restored_phase,
            active=old,
            pending=None,
            rollback=None,
            candidate_recovery=None,
            rollback_recovery=None,
            **_activate_point(state["rollback_recovery"], old),
        )
        save(state)
        return "rollback acknowledged; rejected release quarantined"
    require(
        current
        in {
            "switching",
            "checkpoint",
            "drilled",
            "switch-verified",
            "recovering",
            "isolated",
            "adoption-failed",
        },
        "not an interrupted service switch",
    )
    target = state["pending"]
    previous = state.get("rollback")
    require(
        op in ("restore-previous", "resume-target")
        and (previous or op != "restore-previous"),
        "no eligible rollback",
    )
    chosen = previous if op == "restore-previous" else target
    # Restoring a verified installed digest does not depend on the failed release remaining online.
    if op == "resume-target":
        args = gh.fetch(target["release"])
        gh.verify(*args)
        require(
            sha(args[-1]) == target["receipt"]
            and args[0]["images"]["amd64"] == target["image"],
            "changed promotion",
        )
    image = chosen["image"]
    host.rollback_capable(image)
    host.isolate()
    host.stop_known({o["image"] for o in (target, previous) if o})
    host.inspect(image)
    if op == "resume-target":
        ref = _candidate_point(state)["backup_sha256"]
        require(
            host.rehearse(previous["image"] if previous else image, image, ref) == ref,
            "restore drill failed",
        )
        state["candidate_recovery"] = {**_candidate_point(state), "drill_sha256": ref}
        save(state)
    host.start(image)
    host.healthy(image)
    try:
        host.reopen()
        host.business(image)
    except Exception:
        host.isolate()
        raise
    if op == "restore-previous":
        state.update(
            phase="rolled-back",
            active=chosen,
            **_activate_point(state["rollback_recovery"], chosen),
        )
    else:
        state.update(
            phase="healthy",
            active=chosen,
            pending=None,
            rollback=None,
            rollback_recovery=None,
            candidate_recovery=None,
            **_activate_point(_candidate_point(state), chosen),
        )
    save(state)
    return "service recovered; market unchanged"


@contextmanager
def state_lock():
    # Opening the existing directory for flock leaves even rejected recovery
    # attempts free of lock-file creation or other persistent side effects.
    descriptor = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)


def poll(gh, host, state, save):
    original.persisted(host, state)
    original.hold_interrupted(host, state)
    current = state["phase"]
    if current == "settled":
        return _from_settled(gh, host, state, save)
    if current == "withdrawn":
        active = state["active"]
        release_id = _next_release(gh, state)
        if release_id is None:
            return "withdrawn release blocked; awaiting a higher stable release"
        return _apply(gh, host, state, save, release_id, queue_checked=True)
    else:
        require(
            current in ("publishing", "healthy", "verifying"),
            "operator inspection required",
        )
        release_id = state["active"]["release"]
    return reconcile(gh, host, state, save, release_id)


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--adopt",
        type=int,
        metavar="RELEASE_ID",
        help="one-time trusted installation only",
    )
    group.add_argument(
        "--recover",
        choices=(
            "resume-target",
            "bind-first-point",
            "restore-previous",
            "ack-rollback",
            "ack-withdrawal",
            "retry-store",
            "skip-unpromoted",
        ),
    )
    group.add_argument("--plan-skip", type=int, metavar="RELEASE_ID")
    group.add_argument("--review-status", action="store_true")
    group.add_argument(
        "--plan-first",
        type=int,
        metavar="RELEASE_ID",
        help="verify the first installation digest without starting or initializing",
    )
    group.add_argument(
        "--prepare-first",
        type=int,
        metavar="RELEASE_ID",
        help="authenticate and preflight empty original volumes; never initialize",
    )
    parser.add_argument(
        "--require-no-backup",
        action="store_true",
        help="reject a missing or different local storage policy",
    )
    args = parser.parse_args()
    os.umask(0o077)
    require(
        os.geteuid() == 0
        and STATE.resolve() == STATE
        and STATE.stat().st_uid == 0
        and not STATE.stat().st_mode & 0o077,
        "unsafe state directory",
    )
    with state_lock():
        state_path = STATE / "state.json"
        if args.review_status:
            status = parse_json(state_path.read_bytes())
            print(status["phase"], sha(canonical(status)))
            return
        cfg = parse_json(SETTINGS.read_bytes())
        local_only = args.recover in (
            "restore-previous",
            "ack-rollback",
            "ack-withdrawal",
            "bind-first-point",
        )
        require(
            type(cfg.get("repository_id")) is int and cfg["repository_id"] > 0,
            "missing local repository binding",
        )
        gh = None
        host = Host(cfg)
        require(
            args.require_no_backup == original.disabled(host),
            "controller mode must match the explicit installation policy",
        )

        def save(row):
            row["repository_id"] = cfg["repository_id"]
            atomic(state_path, row)

        def load_state():
            info = state_path.lstat()
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == 0
                and not info.st_mode & 0o077,
                "unsafe deployment state",
            )
            row = parse_json(state_path.read_bytes())
            require(
                row.get("repository_id") == cfg["repository_id"],
                "repository identity changed",
            )
            original.persisted(host, row)
            return row

        # Re-close an interrupted opening even if the provider is offline.
        if (
            original.disabled(host)
            and state_path.exists()
            and args.plan_skip is None
            and args.plan_first is None
        ):
            original.hold_interrupted(host, load_state())
        prior = None
        if args.recover:
            state = load_state()
            prior = check_recovery_input(host, state, args.recover, save)
        if not local_only:
            gh = Github()
            require(
                gh.api("")["id"] == cfg["repository_id"], "repository identity changed"
            )
        if args.plan_skip is not None or args.recover == "skip-unpromoted":
            require(not GATE.exists(), "maintenance marker must be reviewed")
            state = load_state()
            if args.plan_skip is not None:
                print(
                    canonical(skip_plan(gh, host, state, args.plan_skip))
                    .decode()
                    .strip()
                )
            else:
                print(
                    skip_reviewed(
                        gh,
                        host,
                        state,
                        save,
                        SETTINGS.with_name("recovery.json"),
                        prior=prior,
                    )
                )
            return
        if args.recover:
            accept_review(
                SETTINGS.with_name("recovery.json"),
                state,
                args.recover,
                save,
                host=host,
            )
            print(recover(gh, host, state, save, args.recover, prior=prior))
            return
        require(not GATE.exists(), "maintenance marker must be reviewed")
        if args.plan_first is not None or args.prepare_first is not None:
            require(not state_path.exists(), "already initialized")
            bundle = gh.fetch(
                args.plan_first if args.plan_first is not None else args.prepare_first
            )
            gh.verify(*bundle)
            if original.disabled(host):
                original.policy(bundle[0])
            if args.prepare_first is not None:
                require(
                    original.disabled(host), "only for fresh unbacked installations"
                )
                host.prepare_first(bundle[0]["images"]["amd64"])
            print("Verified", bundle[0]["version"], bundle[0]["images"]["amd64"])
            return
        if args.adopt is not None:
            state = {"phase": "adopt"}
            if state_path.exists():
                state = load_state()
                require(
                    original.disabled(host)
                    and state["phase"] == "adopting"
                    and state["active"]["release"] == args.adopt,
                    "already initialized",
                )
            release_id = args.adopt
        else:
            state = load_state()
            print(poll(gh, host, state, save))
            return
        print(
            reconcile(
                gh,
                host,
                state,
                save,
                release_id,
                args.adopt is not None,
                False,
            )
        )


if __name__ == "__main__":
    try:
        main()
    except Refuse as err:
        sys.exit("Stopped: " + str(err))
    except Exception:
        sys.exit(
            "Stopped safely. Inspect the local deployment phase and release metadata."
        )
