"""Strictly forward, no-copy installation on the two original volumes."""

from __future__ import annotations
import re

from contract import CONTRACT, SHA, STORAGE, Refuse, canonical, require, sha


def disabled(host):
    return getattr(host, "no_backup", False) is True


def policy(meta):
    require(
        canonical(meta.get("storage")) == canonical(STORAGE)
        and meta.get("contract") == CONTRACT
        and type(meta.get("data")) is int
        and meta["data"] == 1,
        "unverified or migrating storage policy",
    )


def check_proof(row):
    require(
        isinstance(row, dict)
        and set(row)
        == {
            "Policy",
            "ABI",
            "Contract",
            "Format",
            "Install",
            "Commit",
            "Sequence",
            "Claimed",
        }
        and row["Policy"] == "disabled"
        and row["ABI"] == STORAGE["inspection"]
        and row["Contract"] == CONTRACT
        and type(row["Format"]) is int
        and row["Format"] == STORAGE["data"]
        and type(row["Sequence"]) is int
        and row["Sequence"] > 0
        and row["Claimed"] is True
        and all(
            isinstance(row[k], str) and re.fullmatch(SHA, row[k])
            for k in ("Install", "Commit")
        ),
        "original volumes are unclaimed or incompatible",
    )
    return row


def persisted(host, state):
    """Legacy state is backed. Only an empty, explicit adoption can choose a policy."""
    if state == {"phase": "adopt"}:
        return None
    if not disabled(host):
        require(
            state.get("backup_mode", "enabled") == "enabled"
            and "volume_check" not in state,
            "installed backup policy changed",
        )
        return None
    row = state.get("volume_check")
    require(
        state.get("backup_mode") == "disabled"
        and not (
            {
                "backup_sha256",
                "drill_sha256",
                "recovery_receipt",
                "candidate_recovery",
                "rollback_recovery",
                "rollback",
            }
            & state.keys()
        )
        and isinstance(row, dict)
        and set(row) == {"receipt", "proof"}
        and row["receipt"] == state["active"]["receipt"]
        and re.fullmatch(SHA, row["receipt"]),
        "original volume binding missing or mixed with backups",
    )
    return check_proof(row["proof"])


def hold_interrupted(host, state):
    if disabled(host) and state["phase"] in (
        "switching",
        "volumes-verified",
        "opening",
        "isolated",
    ):
        host.isolate()
        raise Refuse("interrupted forward switch; operator inspection required")


class Conflict(Refuse):
    """A readable installed head contradicts its accepted decision history."""


def inspect(host, image, *, live, floor):
    # Request the exact saved position as part of the same verified journal
    # traversal as the head. An increasing counter alone cannot prove lineage.
    if floor is None:
        return check_proof(host.original(image, live=live))
    raw = host.original(image, live=live, anchor=floor["Sequence"])
    if not isinstance(raw, dict):
        raise Conflict("invalid original volume response")
    row = dict(raw)
    known = row.pop("Anchor", None)
    try:
        current = check_proof(row)
    except Refuse as err:
        raise Conflict("invalid original volume witness") from err
    expected = {"Sequence": floor["Sequence"], "Hash": floor["Commit"]}
    if (
        canonical(known) != canonical(expected)
        or current["Install"] != floor["Install"]
        or current["Sequence"] < floor["Sequence"]
        or current["Sequence"] == floor["Sequence"]
        and current != floor
        or current["Sequence"] > floor["Sequence"]
        and current["Commit"] == floor["Commit"]
    ):
        raise Conflict("installation or witnessed decision history changed")
    return current


def check_images(host, images, *, live, floor=None, exact=None):
    """The two binaries must independently read the same original commit."""
    require(disabled(host), "wrong host policy")
    result = None
    for image in dict.fromkeys(images):
        current = inspect(
            host, image, live=live, floor=floor if floor is not None else exact
        )
        require(result is None or result == current, "original volume readers disagree")
        require(exact is None or exact == current, "unexpected write during isolation")
        result = current
    require(result is not None, "missing volume readers")
    return result


def quarantine(host, state, save):
    # Do not replace the last good witness with a contradictory observation.
    state["phase"] = "isolated"
    try:
        host.isolate()
    finally:
        save(state)


def verify_active(host, state, save=None, *, prior=None, advance=True):
    """A read-only plan passes no writer. Reviews pin their state hash until commit."""
    bound = persisted(host, state)
    active = state["active"]
    if prior is not None:
        # This is an in-process observation, never an approval-file input.
        require(prior["receipt"] == active["receipt"], "reviewed receipt changed")
        seen = check_proof(prior["proof"])
        require(
            seen["Install"] == bound["Install"]
            and (seen == bound or seen["Sequence"] > bound["Sequence"]),
            "reviewed witness predates the saved head",
        )
        bound = seen
    try:
        proof = check_images(host, [active["image"]], live=True, floor=bound)
    except Conflict:
        if save is not None:
            state["volume_check"] = {"receipt": active["receipt"], "proof": bound}
            quarantine(host, state, save)
        raise
    if save is not None and advance and proof != state["volume_check"]["proof"]:
        state["volume_check"] = {"receipt": active["receipt"], "proof": proof}
        save(state)
    return proof


def review_witness(host, state, save, prior=None):
    # Keep the signed state hash intact on a successful read. Only a confirmed
    # contradiction can close the gate and persist an isolated state here.
    proof = verify_active(host, state, save, prior=prior, advance=False)
    return {"receipt": state["active"]["receipt"], "proof": proof}


def prepare(gh, host, state, action, meta, adopt, save):
    policy(meta)
    persisted(host, state)
    if adopt:
        if state["phase"] == "adopting":
            require(state["active"] == action, "cannot rebind initial adoption")
            return verify_active(host, state, save)
        require(state == {"phase": "adopt"}, "invalid first observation")
        baseline = check_images(host, [action["image"]], live=True)
        # A retry after interruption must not accept a new installation as
        # the baseline. This phase does not authorize polling or publication.
        state.update(
            phase="adopting",
            backup_mode="disabled",
            active=action,
            volume_check={"receipt": action["receipt"], "proof": baseline},
        )
        save(state)
        return baseline
    previous = state["active"]
    # Reverify even when advancing from a reviewed store withdrawal.
    bundle = gh.fetch(previous["release"])
    gh.verify(*bundle)
    policy(bundle[0])
    require(
        sha(bundle[-1]) == previous["receipt"]
        and bundle[0]["images"]["amd64"] == previous["image"]
        and bundle[0]["version"] == previous["version"] == meta["previous"],
        "unverified direct predecessor",
    )
    baseline = verify_active(host, state, save)
    # A candidate-only failure never takes a healthy incumbent offline.
    check_images(host, [action["image"]], live=True, exact=baseline)
    return baseline


def activate(host, state, phase, action, binding, baseline, adopt, save):
    key = action["receipt"]
    targets = {**state.get("store_targets", {}), key: binding}
    target = action["image"]
    witness = {"receipt": key, "proof": baseline}
    if adopt:
        # Never initialize, stop or re-claim a running installation.
        host.business(target)
        # Real business progress remains subject to the original exact-head
        # rule: preserve the proven newer floor and retry the same release.
        current = verify_active(host, state, save)
        require(current == baseline, "adoption advanced; retry the same release")
        phase(
            "healthy",
            backup_mode="disabled",
            store_targets=targets,
            active=action,
            volume_check=witness,
        )
        return
    previous = state["active"]
    old = previous["image"]
    readers = [old, target]
    phase("switching", store_targets=targets, pending=action, switch_check=baseline)
    try:
        host.isolate()
        host.healthy(old)
        check_images(host, readers, live=True, exact=baseline)
        host.stop(old)
        check_images(host, readers, live=False, exact=baseline)
        phase("volumes-verified")
        host.start(target)
        host.healthy(target)
        check_images(host, readers, live=True, exact=baseline)
        phase("opening", active=action, prior=previous, volume_check=witness)
        host.reopen()
        host.business(target)
        # Opening can admit legitimate new commits. Verify their ancestry
        # before leaving this guarded block or discarding the pending switch.
        proof = verify_active(host, state)
        phase(
            "healthy",
            pending=None,
            switch_check=None,
            volume_check={"receipt": key, "proof": proof},
        )
    except Exception:
        # An interrupted writer is never replaced or reset by this policy.
        try:
            host.isolate()
        finally:
            phase("isolated")
        raise Refuse(
            "interrupted forward switch; leave original volumes isolated"
        ) from None
