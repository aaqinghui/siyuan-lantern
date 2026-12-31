"""Structural tests for the workflow permission boundary. No workflow evaluation or network."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from contract import require


# Psych's syntax tree keeps GitHub's "on" key and quoted expressions intact.
# Do not deserialize arbitrary YAML tags, silently merge mappings or accept duplicate keys.
PARSER = r"""
require 'psych'
require 'json'
def decode(n)
  raise if (n.respond_to?(:anchor) && n.anchor) || (n.respond_to?(:tag) && n.tag)
  case n
  when Psych::Nodes::Scalar
    n.value
  when Psych::Nodes::Sequence
    n.children.map { |x| decode(x) }
  when Psych::Nodes::Mapping
    n.children.each_slice(2).each_with_object({}) do |(k,v),out|
      key = decode(k)
      raise unless key.is_a?(String) && key != "<<" && !out.key?(key)
      out[key] = decode(v)
    end
  else
    raise
  end
end
docs = Psych.parse_stream(STDIN.read).children
raise unless docs.size == 1
puts JSON.generate(decode(docs.first.root))
"""

READ = {"contents": "read"}
AUTHORIZE = {**READ, "actions": "read", "attestations": "write", "id-token": "write"}
DRAFT = {"contents": "write", "attestations": "write", "id-token": "write"}
ELIGIBLE = """github.repository == 'aaqinghui/siyuan-lantern' &&
github.repository_id == '1518319622' && github.repository_id == vars.LANTERN_REPOSITORY_ID &&
github.event.action == 'published' && github.event.sender.id == github.event.repository.owner.id &&
github.actor == github.repository_owner && github.triggering_actor == github.repository_owner &&
github.ref_protected && !github.event.release.draft && !github.event.release.prerelease &&
startsWith(github.ref, 'refs/tags/v') && !contains(github.ref_name, '-') && !contains(github.ref_name, '+')"""
DELIVER = """needs.authorize.result == 'success' && needs.authorize.outputs.event_id != '' &&
vars.LANTERN_EVENTS_ENABLED == '1' && github.run_attempt == '1' &&
github.event.action == 'published' && github.ref_protected &&
startsWith(github.ref, 'refs/tags/v') && github.event.release.tag_name == github.ref_name &&
!github.event.release.draft && !github.event.release.prerelease &&
!contains(github.ref_name, '-') && !contains(github.ref_name, '+')"""
SECRET = re.compile(r"\bsecrets\b", re.I)


def parse(text):
    p = subprocess.run(
        ["ruby", "--disable-gems", "-e", PARSER],
        input=text,
        text=True,
        capture_output=True,
        timeout=10,
    )
    require(p.returncode == 0, "unsupported or ambiguous workflow YAML")
    return json.loads(p.stdout)


def workflow(name):
    return parse(
        (Path(__file__).resolve().parents[1] / ".github/workflows" / name).read_text()
    )


def no_secrets(node):
    require(not SECRET.search(json.dumps(node)), "unexpected access to secrets")


def exact_condition(actual, expected):
    require(
        " ".join(actual.split()) == " ".join(expected.split()),
        "event condition changed",
    )


def flat_policy(doc, expected):
    require(set(doc["jobs"]) == set(expected), "unexpected jobs")
    for name, (permissions, environment) in expected.items():
        job = doc["jobs"][name]
        require(
            job.get("permissions", doc["permissions"]) == permissions
            and job.get("environment") == environment,
            "unexpected job scope",
        )
    raw = json.dumps(doc).lower()
    require(
        "ghcr.io" not in raw
        and "pull_request_target" not in raw
        and '"packages"' not in raw,
        "package or privileged PR access",
    )


def event_profile(profile):
    require(
        profile["event_delivery"]
        == {
            "environment": "release-events",
            "secret_names": ["LANTERN_EVENT_PASSWORD", "LANTERN_OCI_HOST"],
            "tag_policy": {"name": "v*", "type": "tag"},
            "can_admins_bypass": False,
            "wait_timer": 0,
            "reviewers": [],
        },
        "delivery requires a dedicated tag-only environment",
    )


def promotion(doc):
    require(
        doc["on"] == {"release": {"types": ["published"]}} and doc["permissions"] == {},
        "only stable publication may promote",
    )
    flat_policy(
        doc,
        {"authorize": (AUTHORIZE, "production"), "deliver": (READ, "release-events")},
    )
    require(
        set(doc) == {"name", "on", "permissions", "concurrency", "jobs"},
        "unreviewed promotion globals",
    )
    no_secrets({k: v for k, v in doc.items() if k != "jobs"})
    auth, send = doc["jobs"]["authorize"], doc["jobs"]["deliver"]
    no_secrets(auth)
    require(
        set(auth)
        == {
            "if",
            "runs-on",
            "timeout-minutes",
            "environment",
            "permissions",
            "steps",
            "outputs",
        },
        "unexpected production settings",
    )
    require(
        all(
            s.get("with", {}).get("path") == "${{ runner.temp }}/lantern.event"
            for s in auth["steps"]
            if "upload-artifact@" in s.get("uses", "")
        ),
        "only the signed event may leave production",
    )
    exact_condition(auth["if"], ELIGIBLE)
    exact_condition(send["if"], DELIVER)
    require(
        auth["runs-on"] == send["runs-on"] == "ubuntu-24.04"
        and send["needs"] == "authorize"
        and auth["outputs"]
        == {"event_id": "${{ steps.event_file.outputs.artifact-id }}"},
        "delivery must depend on the authenticated artifact",
    )
    require(
        set(send)
        == {
            "if",
            "needs",
            "runs-on",
            "environment",
            "timeout-minutes",
            "permissions",
            "steps",
        }
        and len(send["steps"]) == 3,
        "unexpected delivery inputs",
    )
    checkout, fetch, deposit = send["steps"]
    require(
        checkout
        == {
            "uses": "actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803",
            "with": {"persist-credentials": "false"},
        }
        and fetch
        == {
            "uses": "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333",
            "with": {
                "artifact-ids": "${{ needs.authorize.outputs.event_id }}",
                "merge-multiple": "true",
                "digest-mismatch": "error",
                "path": "${{ runner.temp }}",
            },
        },
        "untrusted delivery setup",
    )
    require(
        set(deposit) == {"name", "run", "env"}
        and deposit["run"] == "python3 -I -B ops/deliver_event.py send"
        and deposit["env"]
        == {
            "RUNNER_ENVIRONMENT": "${{ runner.environment }}",
            "EVENT_HOST": "${{ secrets.LANTERN_OCI_HOST }}",
            "EVENT_PASSWORD": "${{ secrets.LANTERN_EVENT_PASSWORD }}",
        },
        "only the fixed event sender may consume the two delivery inputs",
    )
    no_secrets({**send, "steps": [checkout, fetch, {"name": deposit["name"]}]})
    dispatch = [s for s in auth["steps"] if s.get("id") == "dispatch"]
    require(
        len(dispatch) == 1
        and dispatch[0].get("run") == "python3 -I -B ops/deliver_event.py stage",
        "missing event preparation",
    )
    exact_condition(
        dispatch[0]["if"],
        "steps.receipt.outputs.sign == 'true' && vars.LANTERN_EVENTS_ENABLED == '1' && github.run_attempt == '1'",
    )
    require(
        sum(
            s.get("if") == "steps.receipt.outputs.sign == 'true'"
            and "actions/attest@" in s.get("uses", "")
            for s in auth["steps"]
        )
        == 1,
        "missing unique receipt signing step",
    )


def others(check, prepare, archive):
    require(
        check["permissions"] == READ
        and prepare["permissions"] == archive["permissions"] == {},
        "unexpected workflow defaults",
    )
    inspect = {**READ, "actions": "read"}
    flat_policy(check, {
        "evidence": (inspect, None), "test": (READ, None), "verify": (READ, None),
    })
    exact_condition(check["jobs"]["evidence"]["if"],
                    "github.event_name == 'push' && github.ref == 'refs/heads/main'")
    require(check["jobs"]["verify"]["needs"] == ["evidence", "test"]
            and check["jobs"]["verify"]["if"] == "always()",
            "both protected checks must aggregate all results")
    flat_policy(archive, {"archive": ({**READ, "attestations": "read"}, None)})
    require(archive["on"] == {"workflow_dispatch": ""}, "history must be manual only")
    exact_condition(
        archive["jobs"]["archive"]["if"],
        """github.repository == 'aaqinghui/siyuan-lantern' &&
        github.repository_id == '1518319622' && github.event.sender.id == 152708106 &&
        github.actor == 'aaqinghui' && github.triggering_actor == github.actor &&
        github.ref == 'refs/heads/main' && github.ref_protected && github.run_attempt == '1'""",
    )
    require(
        archive["jobs"]["archive"]["runs-on"] == "ubuntu-24.04", "wrong archive runner"
    )
    require(
        "*.json" not in json.dumps(prepare) and ".tar" not in json.dumps(prepare),
        "image archives are forbidden",
    )
    no_secrets(check)
    no_secrets(archive)
    require(prepare["on"] == {"push": {"tags": ["v*"]}}, "wrong preparation event")
    flat_policy(
        prepare,
        {
            "check": (inspect, None),
            "image": (READ, "private-package"),
            "index": (READ, "private-package"),
            "draft": (DRAFT, "release-draft"),
        },
    )
    draft = prepare["jobs"]["draft"]
    require(draft["needs"] == "index" and prepare["jobs"]["index"]["needs"] == "image"
            and prepare["jobs"]["image"]["needs"] == "check", "missing protected dependency")
    steps = draft["steps"]
    commands = [step.get("run", "") for step in steps]
    positions = [commands.index("python3 -I -B ops/draft_candidate.py " + mode)
                 if "python3 -I -B ops/draft_candidate.py " + mode in commands else -1
                 for mode in ("prepare", "reserve")]
    publications = [i for i, cmd in enumerate(commands) if "gh release create" in cmd]
    require(positions[0] >= 0 and positions[1] == positions[0] + 2
            and "actions/attest@" in steps[positions[0]+1].get("uses", "")
            and publications == [positions[1]+1]
            and all("if" not in s and "continue-on-error" not in s for s in steps),
            "draft must attest and recheck before its single upload")
    no_secrets({k: v for k, v in prepare.items() if k != "jobs"})
    temp = "${{ runner.temp }}/verified/"
    arch = "${{ matrix.arch }}"
    upload = "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"
    download = "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333"
    def artifact(name, path, **extra):
        return {"uses": upload, "with": {
            "name": name, "path": path, "if-no-files-found": "error",
            "retention-days": "1", **extra,
        }}
    allowed = {
        "image": [
            artifact("sealed-" + arch, temp + "image.age", archive="true", **{"compression-level": "0"}),
            artifact(arch, temp + arch + "/image.json\n" + temp + arch + "/sbom-" + arch + ".json\n"),
        ],
        "index": [artifact("index", temp + "index/oci.json")],
    }
    for name, job in prepare["jobs"].items():
        no_secrets({k: v for k, v in job.items() if k != "steps"})
        users = [s for s in job["steps"] if SECRET.search(json.dumps(s))]
        uploads = [s for s in job["steps"] if "upload-artifact@" in s.get("uses", "")]
        require(uploads == allowed.get(name, []), "unexpected handoff artifact")
        downloads = [s for s in job["steps"] if "download-artifact@" in s.get("uses", "")]
        names = {"index": ["amd64", "arm64"], "draft": ["amd64", "arm64", "index"]}.get(name, [])
        require(downloads == [
            {"uses": download, "with": {
                "name": a, "path": temp + a, "digest-mismatch": "error"
            }} for a in names
        ], "only named current-run metadata may enter protected jobs")
        if name != "index":
            require(not users, "unprivileged stage gained secrets")
            continue
        require(
            len(users) == 1
            and set(users[0]) == {"name", "env", "run"}
            and users[0]["run"] == "python3 -I -B ops/push_image.py index"
            and users[0]["env"]
            == {
                "LANTERN_OCI_HOST": "${{ secrets.LANTERN_OCI_HOST }}",
                "LANTERN_OCI_PASSWORD": "${{ secrets.LANTERN_OCI_PASSWORD }}",
            },
            "private image capability drift",
        )
        no_secrets(users[0]["name"])
