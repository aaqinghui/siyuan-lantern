"""One release, three direct GETs and four independently checked statements."""
import http.client
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import REPO, REPOSITORY_ID, canonical, parse_json, require, sha

TAG = "v0.5.3"
COMMIT = "39f569ab3ba1110aa7a1c2af8bb5c30b74007768"
RID = 505197525
OWNER = 152708106
RUNS = {"prepare": 52941973638, "promote": 52945758554}
RECEIPT = "b1e28024cd808f1e2069bdc36da06947842e128f1204118f23d3afb2290470c0"
# Immutable asset IDs, lengths and SHA-256 values from the original signed receipt.
ASSETS = {
    "SHA256SUMS": {
        "id": 977315252,
        "sha256": "96cc6a7103157362de8fcb892f6fb73108cf0d3fa9624e12a449c69180771138",
        "size": 321
    },
    "package.zip": {
        "id": 977315249,
        "sha256": "cfecf118316d0812c448b322f1b7eb5a754688e8991efc93c39225be31170914",
        "size": 35031
    },
    "release.json": {
        "id": 977315248,
        "sha256": "a3cb0ef58b8d672a66d61fd42acb12233d6e7802c6443aeaba9893bd84913c54",
        "size": 909
    },
    "sbom-amd64.json": {
        "id": 977315247,
        "sha256": "7528b45de70b67b78fe3e20722d1c51013799a0a23dae593fdf1bfbe9d8f35be",
        "size": 4946
    },
    "sbom-arm64.json": {
        "id": 977315253,
        "sha256": "aea4655f7c954aba58973f702cb9ab595344eb08d8e99539c1d0286369b262ed",
        "size": 4918
    }
}
LIMIT = 512 << 10


def subjects():
    receipt = canonical(dict(assets=ASSETS, repository=REPO, tag=TAG, commit=COMMIT, release_id=RID))
    require(sha(receipt) == RECEIPT, "historical receipt changed")
    result = {name: ASSETS[name]["sha256"] for name in ("release.json", "package.zip")}
    result["receipt.json"] = RECEIPT
    require(len(set(result.values())) == 3, "duplicate subjects")
    for name, digest in result.items():
        data = receipt if name == "receipt.json" else Path(name).read_bytes()
        require(sha(data) == digest and (name == "receipt.json" or len(data) == ASSETS[name]["size"]),
                "historical subject mismatch")
    return result, receipt


def read_once(digest, token, count):
    conn = http.client.HTTPSConnection("api.github.com", timeout=25)
    try:
        conn.request("GET", "/repos/" + REPO + "/attestations/sha256:" + digest + "?per_page=100",
                     headers={"Authorization": "Bearer " + token, "User-Agent": "lantern-053",
                              "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"})
        r = conn.getresponse()
        require(r.status == 200 and not r.getheader("Link") and not r.getheader("Location"),
                "request refused, paginated or redirected; no retry")
        raw = r.read(2 * LIMIT + 1)
        require(len(raw) <= 2 * LIMIT, "incomplete or oversized response")
    finally:
        conn.close()
    page = parse_json(raw)
    require(isinstance(page, dict) and set(page) <= {"attestations", "total_count"}
            and type(page.get("total_count", count)) is int and page.get("total_count", count) == count
            and isinstance(page.get("attestations"), list) and len(page["attestations"]) == count,
            "missing, excess or incomplete attestation page")
    lines, seen = [], set()
    for row in page["attestations"]:
        b = row.get("bundle")
        require(row.get("repository_id") == REPOSITORY_ID and isinstance(b, dict)
                and b.get("verificationMaterial") and isinstance(b.get("dsseEnvelope"), dict),
                "inline proof required; URL-only or foreign result refused")
        envelope = b["dsseEnvelope"]
        require(envelope.get("payload") and envelope.get("signatures")
                and envelope["payload"] not in seen, "duplicate or invalid signed statement")
        seen.add(envelope["payload"])
        lines.append(canonical(b))
    require(sum(map(len, lines)) <= LIMIT, "bundle exceeds receiver limit")
    return b"".join(lines)


def verify(name, digest, signer):
    path = Path("sha256:" + digest + ".jsonl")
    env = {"HOME": str(Path.cwd()), "GH_CONFIG_DIR": str(Path.cwd() / "config"),
           "GH_NO_UPDATE_NOTIFIER": "1", "GH_PROMPT_DISABLED": "1", "PATH": "/usr/bin:/bin",
           "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}
    subject = name
    if name == "receipt.json":
        subject = "draft-assets.json" if signer == "prepare" else "promotion.json"
        Path(subject).write_bytes(Path(name).read_bytes())
    args = ["./gh", "attestation", "verify", subject, "--bundle", str(path),
            "--custom-trusted-root", "trusted_root.jsonl", "--repo", REPO,
            "--signer-workflow", REPO + "/.github/workflows/" + signer + ".yml",
            "--source-ref", "refs/tags/" + TAG, "--source-digest", COMMIT,
            "--cert-oidc-issuer", "https://token.actions.githubusercontent.com",
            "--deny-self-hosted-runners", "--format", "json"]
    p = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=40)
    require(p.returncode == 0, "signature or trusted-root verification failed")
    results = parse_json(p.stdout)
    require(isinstance(results, list) and len(results) == 1, "ambiguous verified result")
    verified = results[0]["verificationResult"]
    cert = verified["signature"]["certificate"]
    run = "https://github.com/" + REPO + "/actions/runs/" + str(RUNS[signer])
    require(str(cert["sourceRepositoryIdentifier"]) == str(REPOSITORY_ID)
            and str(cert["sourceRepositoryOwnerIdentifier"]) == str(OWNER)
            and cert["runInvocationURI"] in (run, run + "/attempts/1")
            and cert["runnerEnvironment"] == "github-hosted" and verified["verifiedTimestamps"]
            and any(s["digest"].get("sha256") == digest for s in verified["statement"]["subject"]),
            "unexpected workflow run, issuer identity or subject")


def main():
    os.umask(0o077)
    require(REPO == "aaqinghui/siyuan-lantern" and REPOSITORY_ID == 1518319622
            and os.environ["GITHUB_REPOSITORY"] == REPO and os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch"
            and os.environ["GITHUB_RUN_ATTEMPT"] == "1" and os.environ["GITHUB_REF"] == "refs/heads/main"
            and os.environ["GITHUB_REF_PROTECTED"] == "true"
            and os.environ["GITHUB_REPOSITORY_ID"] == str(REPOSITORY_ID)
            and os.environ["GITHUB_ACTOR"] == os.environ["GITHUB_TRIGGERING_ACTOR"] == "aaqinghui",
            "unexpected execution context")
    os.chdir(Path(os.environ["RUNNER_TEMP"]) / "lantern-053")
    files, receipt = subjects()
    if sys.argv[1:] == ["fetch"]:
        token = os.environ.pop("GH_TOKEN")
        require(token and not any(Path("sha256:" + h + ".jsonl").exists() for h in files.values()),
                "missing job identity or duplicate download")
        for name, digest in files.items():
            data = read_once(digest, token, 2 if name == "receipt.json" else 1)
            with Path("sha256:" + digest + ".jsonl").open("xb") as f:
                f.write(data)
        return
    require(sys.argv[1:] == ["verify"] and "GH_TOKEN" not in os.environ, "invalid verification mode")
    Path("receipt.json").write_bytes(receipt)
    for name, digest in files.items():
        verify(name, digest, "prepare")
    verify("receipt.json", RECEIPT, "promote")
    with tarfile.open("verified.tar", "x", format=tarfile.USTAR_FORMAT) as output:
        for digest in files.values():
            path = Path("sha256:" + digest + ".jsonl")
            data = path.read_bytes()
            info = tarfile.TarInfo(path.name)
            info.mode, info.size = 0o600, len(data)
            output.addfile(info, io.BytesIO(data))


if __name__ == "__main__":
    from contract import Refuse
    try:
        main()
    except Refuse as exc:
        sys.exit("Stopped: " + str(exc))
    except Exception as exc:
        sys.exit("Stopped without retry: " + type(exc).__name__)
