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


def check_images(host, images, *, live, floor=None, exact=None):
    """The two binaries must independently read the same original commit."""
    require(disabled(host), "wrong host policy")
    result = None
    for image in dict.fromkeys(images):
        current = check_proof(host.original(image, live=live))
        if floor is not None:
            require(
                current["Install"] == floor["Install"]
                and (current["Sequence"] > floor["Sequence"] or current == floor),
                "installation, sequence or commit changed",
            )
        require(result is None or result == current, "original volume readers disagree")
        require(exact is None or exact == current, "unexpected write during isolation")
        result = current
    require(result is not None, "missing volume readers")
    return result


def verify_active(host, state):
    bound = persisted(host, state)
    image = state["active"]["image"]
    return check_images(host, [image], live=True, floor=bound)


def prepare(gh, host, state, action, meta, adopt):
    policy(meta)
    floor = persisted(host, state)
    previous = action if adopt else state["active"]
    if not adopt:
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
    return check_images(
        host, [previous["image"], action["image"]], live=True, floor=floor
    )


def activate(host, state, phase, action, binding, baseline, adopt):
    key = action["receipt"]
    targets = {**state.get("store_targets", {}), key: binding}
    target = action["image"]
    witness = {"receipt": key, "proof": baseline}
    if adopt:
        # Never initialize, stop or re-claim a running installation.
        host.business(target)
        check_images(host, [target], live=True, exact=baseline)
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
        phase("healthy", pending=None, switch_check=None)
    except Exception:
        # An interrupted writer is never replaced or reset by this policy.
        try:
            host.isolate()
        finally:
            phase("isolated")
        raise Refuse(
            "interrupted forward switch; leave original volumes isolated"
        ) from None
