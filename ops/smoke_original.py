"""Native, short, two-volume smoke in a disposable Linux runner only."""

from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import subprocess
import sys
import tempfile


def check(ok, stage):
    if not ok:
        raise RuntimeError(stage)


def docker(*args, reject=False):
    proc = subprocess.run(
        ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=45,
    )
    check(
        (proc.returncode == 1) if reject else (proc.returncode == 0),
        "unexpected container result",
    )
    return proc.stdout.strip()


def fingerprint(root):
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


# Only a fresh synthetic proof crosses stdin. Never print a request, session,
# response body, password, deployment proof or any user data.
CLIENT = """
import http.client, json, secrets, sys, time
def request(path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", 8844, timeout=5)
    try:
        conn.request("POST" if body else "GET",path,body,{"Origin":"http://127.0.0.1:8844",
                     "Content-Type":"application/json", "X-Lantern":"1"})
        r=conn.getresponse()
        r.read()
        return r.status,r.getheader("X-Lantern-Backup-Mode")
    finally:
        conn.close()
for i in range(50):
    try:
        if request("/healthz")[0]==200: break
    except OSError:
        pass
    time.sleep(.1)
else:
    sys.exit(1)
if sys.argv[1]=="claim":
    if request("/readyz")[0]!=503: sys.exit(2)
    data={"Action":"claim","Proof":sys.stdin.read(),"Password":secrets.token_hex(24),
          "Name":"Synthetic","Zone":"Asia/Shanghai"}
    if request("/api/v1/identity",json.dumps(data))[0]!=200: sys.exit(3)
else:
    if request("/api/v1/device/pair",'{"Action":"capabilities"}')[0]!=503: sys.exit(4)
if request("/readyz")!=(200,"disabled"): sys.exit(5)
for path in ("/admin/","/admin/NOTICE-ui.txt","/static/reader.css"):
    if request(path)[0]!=200: sys.exit(6)
"""


def run(arch, root):
    tag = "lantern:ready-" + arch
    image = docker("image", "inspect", "-f", "{{.Id}}", tag).decode()
    check(image.startswith("sha256:") and len(image) == 71, "image identity")
    name = "lantern-original-" + secrets.token_hex(10)
    for d in ["data", "guard", "gate"]:
        p = root / d
        p.mkdir(mode=0o755 if d == "gate" else 0o700)
        if d != "gate":
            os.chown(p, 10001, 10001)
        else:
            p.chmod(0o755)
    base = [
        "--pull=never",
        "--network=none",
        "--read-only",
        "--user=10001:10001",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=48",
        "--env",
        "PUBLIC_URL=http://127.0.0.1:8844/",
        "--env",
        "LANTERN_PROFILE=small",
        "--env",
        "GOMAXPROCS=2",
        "--env",
        "GOMEMLIMIT=96MiB",
        "--env",
        "BACKUP_DIR=",
        "--env",
        "LANTERN_BACKUP_MODE=disabled",
    ]
    writer = base + [
        "--memory=320m",
        "--memory-swap=320m",
        "--env",
        "LANTERN_GATE_DIR=/run/lantern-gate",
        "--mount",
        f"type=bind,src={root}/gate,dst=/run/lantern-gate,readonly",
    ]
    reader = base + ["--memory=160m", "--memory-swap=160m"]
    for leaf in ["data", "guard"]:
        mount = f"type=bind,src={root}/{leaf},dst=/{leaf}"
        writer += ["--mount", mount]
        reader += [
            "--mount",
            mount + ",readonly,bind-propagation=rprivate,bind-recursive=readonly",
        ]

    def inspect(live):
        row = json.loads(
            docker(
                "run",
                "--rm",
                *reader,
                image,
                "-verify-live" if live else "-verify-stopped",
            )
        )
        check(
            row["Policy"] == "disabled" and row["ABI"] == "original-volumes-v1",
            "wrong proof",
        )
        return row

    def cycle(claim):
        docker("run", "-d", "--name", name, *writer, image)
        try:
            pid = int(docker("inspect", "-f", "{{.State.Pid}}", name))
            check(pid > 1, "writer missing")
            proof = (root / "guard/claim").read_bytes() if claim else b""
            probe = subprocess.run(
                [
                    "nsenter",
                    "--target",
                    str(pid),
                    "--net",
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    CLIENT,
                    "claim" if claim else "isolated",
                ],
                input=proof,
                timeout=20,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            check(
                probe.returncode == 0,
                "local synthetic HTTP stage " + str(probe.returncode),
            )
            row = inspect(True)
            check(row["Claimed"] is True and row["Sequence"] > 0, "claim missing")
            docker("stop", "--timeout", "20", name)
            check(
                docker("inspect", "-f", "{{.State.ExitCode}}", name) == b"0",
                "dirty exit",
            )
        finally:
            docker("rm", "-f", name)
        after = fingerprint(root)
        check(
            row == inspect(False) and after == fingerprint(root),
            "changed after read-only check",
        )
        return row

    docker("run", "--rm", *writer, image, "-init")
    check(not inspect(False)["Claimed"], "unexpected claim")
    before = fingerprint(root)
    for args in (
        ["-checkpoint"],
        ["-init", "-import", "/unavailable", "-key-file", "/unavailable"],
        ["-init"],
    ):
        docker("run", "--rm", *writer, image, *args, reject=True)
    docker(
        "run",
        "--rm",
        *writer,
        "--env",
        "LANTERN_BACKUP_MODE=enabled",
        image,
        "-inspect",
        reject=True,
    )
    check(before == fingerprint(root), "rejected operation changed volumes")
    first = cycle(True)
    (root / "gate/maintenance").write_text("maintenance")
    (root / "gate/maintenance").chmod(0o644)
    check(cycle(False) == first, "continuity failed on restart")
    check(
        not any(
            p.name == "backup.key" or p.suffix == ".lamp" or p.name == "backups"
            for p in root.rglob("*")
        ),
        "backup material created",
    )
    print(
        json.dumps(
            dict(
                arch=arch,
                image=image,
                network="none",
                business_volumes=2,
                read_only_live=True,
                read_only_stopped=True,
                claim=True,
                gate=True,
                restart=True,
                rejected_operations=4,
                backup_files=0,
            ),
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    arch = {"aarch64": "arm64", "x86_64": "amd64"}.get(platform.machine())
    check(
        sys.platform == "linux"
        and arch
        and sys.argv[1:] == [arch]
        and os.geteuid() == 0
        and os.environ.get("LANTERN_SHORT_GUEST") == "isolated",
        "isolated native Linux only",
    )
    with tempfile.TemporaryDirectory(prefix="lantern-original-", dir="/tmp") as stage:
        run(arch, Path(stage))
