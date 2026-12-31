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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import CONTRACT
from measure_evidence import ClockSampler, clock, error_code, stable_clock


class ProbeFailure(RuntimeError):
    def __init__(self, stage, code=None):
        super().__init__(stage)
        self.returncode = code


def check(ok, stage, code=None):
    if not ok:
        raise ProbeFailure(stage, code)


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
        proc.returncode,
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
                     "Content-Type":"application/json", "X-Lantern":"1", "X-Lantern-Contract":"<client-contract>"})
        r=conn.getresponse()
        r.read()
        return r.status,r.getheader("X-Lantern-Backup-Mode"),r.getheader("X-Lantern-Admission")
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
elif sys.argv[1]=="advance":
    body=json.dumps({"Action":"pair","Name":"Synthetic","Proof":secrets.token_hex(32)})
    if request("/api/v1/device/pair",body)[0]!=200: sys.exit(7)
else:
    if request("/api/v1/device/pair",'{"Action":"capabilities"}')[0]!=503: sys.exit(4)
admission="closed" if sys.argv[1]=="isolated" else "open"
if request("/readyz")!=(200,"disabled",admission): sys.exit(5)
for path in ("/admin/","/admin/NOTICE-ui.txt","/static/reader.css"):
    if request(path)[0]!=200: sys.exit(6)
""".replace("<client-contract>", CONTRACT)


def run(arch, root, report):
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
        "--env",
        "PUBLIC_URL=http://127.0.0.1:8844/",
        "--env",
        "LANTERN_PROFILE=small",
        "--env",
        "GOMAXPROCS=2",
        "--env",
        "BACKUP_DIR=",
        "--env",
        "LANTERN_BACKUP_MODE=disabled",
    ]
    writer = base + [
        "--pids-limit=96",
        "--cpus=1.5",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=16m",
        "--env",
        "GOMEMLIMIT=160MiB",
        "--memory=320m",
        "--memory-swap=320m",
        "--env",
        "LANTERN_GATE_DIR=/run/lantern-gate",
        "--mount",
        f"type=bind,src={root}/gate,dst=/run/lantern-gate,readonly",
    ]
    reader = base + [
        "--memory=160m",
        "--memory-swap=160m",
        "--pids-limit=48",
        "--cpus=1",
        "--env",
        "GOMEMLIMIT=96MiB",
    ]
    for leaf in ["data", "guard"]:
        mount = f"type=bind,src={root}/{leaf},dst=/{leaf}"
        writer += ["--mount", mount]
        reader += [
            "--mount",
            mount + ",readonly,bind-propagation=rprivate,bind-recursive=readonly",
        ]

    measurements = []
    report.update(image=image, writer_memory=measurements)
    positions = []

    def inspect(live, anchor=None):
        report["stage"] = "verify-live" if live else "verify-stopped"
        row = json.loads(
            docker(
                "run",
                "--rm",
                *reader,
                image,
                "-verify-live" if live else "-verify-stopped",
                *(["-witness-sequence", str(anchor["Sequence"])] if anchor else []),
            )
        )
        check(
            row["Policy"] == "disabled" and row["ABI"] == "original-volumes-v1",
            "wrong proof",
        )
        if anchor:
            known = row.pop("Anchor")
            check(
                known == {"Sequence": anchor["Sequence"], "Hash": anchor["Commit"]},
                "historical decision mismatch",
            )
        return row

    def cycle(claim):
        report["stage"] = "claim" if claim else "restart"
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
                probe.returncode,
            )
            row = inspect(True)
            check(row["Claimed"] is True and row["Sequence"] > 0, "claim missing")
            if claim:
                report["stage"] = "synthetic-pair"
                positions.append(row)
                advanced = subprocess.run(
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
                        "advance",
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=20,
                )
                check(
                    advanced.returncode == 0,
                    "synthetic advance failed",
                    advanced.returncode,
                )
                row = inspect(True, positions[0])
                check(row["Sequence"] > positions[0]["Sequence"], "no history advance")
            else:
                check(
                    row == inspect(True, positions[0]),
                    "restart lost the earlier decision",
                )
            proc = Path("/proc", str(pid))
            cg = Path("/sys/fs/cgroup") / (proc / "cgroup").read_text().strip().split(
                "::"
            )[-1].lstrip("/")
            events = {
                k: int(n)
                for k, n in map(
                    str.split, (cg / "memory.events").read_text().splitlines()
                )
            }
            memory = {
                k: int((cg / ("memory." + k)).read_text()) for k in ("current", "peak")
            }
            memory["rss_kib"] = int(
                next(
                    line.split()[1]
                    for line in (proc / "status").read_text().splitlines()
                    if line.startswith("VmRSS:")
                )
            )
            measurements.append(
                {
                    "phase": "claimed" if claim else "restarted",
                    "events": events,
                    **memory,
                }
            )
            check(memory["peak"] < 256 * 1024 * 1024, "insufficient writer headroom")
            check(
                all(events[k] == 0 for k in ("max", "oom", "oom_kill")),
                "memory event in writer",
            )
            report["stage"] = "writer-stop"
            docker("stop", "--timeout", "20", name)
            exit_code = int(docker("inspect", "-f", "{{.State.ExitCode}}", name))
            check(exit_code == 0, "dirty exit", exit_code)
        finally:
            original_error = sys.exc_info()[0] is not None
            try:
                docker("rm", "-f", name)
            except Exception as exc:
                report["cleanup_error"] = {
                    "phase": "writer-cleanup",
                    "code": error_code(exc),
                }
                if not original_error:
                    report["stage"] = "writer-cleanup"
                    raise
        after = fingerprint(root)
        check(
            row == inspect(False, positions[0]) and after == fingerprint(root),
            "changed after read-only check",
        )
        return row

    report["stage"] = "initialize"
    docker("run", "--rm", *writer, image, "-init")
    check(not inspect(False)["Claimed"], "unexpected claim")
    report["stage"] = "rejection-checks"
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
    return dict(
        arch=arch,
        image=image,
        network="none",
        business_volumes=2,
        read_only_live=True,
        read_only_stopped=True,
        claim=True,
        gate=True,
        restart=True,
        historical_decision_verified=True,
        rejected_operations=4,
        backup_files=0,
        writer_memory=measurements,
        writer_limits={"cpus": 1.5, "cgroup_mib": 320, "go_mib": 160, "pids": 96},
    )


def measured(arch, stage):
    first = clock()
    report = {
        "arch": arch,
        "business_volumes": 2,
        "outcome": "failed",
        "stage": "image-inspect",
    }
    sampler = ClockSampler(first, lambda: report["stage"])
    try:
        report.update(run(arch, stage, report))
    except Exception as exc:
        report["failure"] = {
            "category": "synthetic-operation-failed",
            "phase": report["stage"],
            "code": error_code(exc),
        }
        raise
    finally:
        stats = sampler.finish()
        report.update(clock=stats, start=first, end=stats["last"])
        if sys.exc_info()[0] is None and stable_clock(stats):
            report["outcome"] = "passed"
            report["stage"] = "complete"
        else:
            # Keep the original operation error even if the clock failed too.
            report.setdefault(
                "failure",
                {
                    "category": "unstable-or-incomplete-clock",
                    "phase": report["stage"],
                    "code": "clock-incomplete",
                    **stats.get("fault", {}),
                },
            )
        print(json.dumps(report, sort_keys=True))
    check(stable_clock(stats), "clock stepped or was not sampled reliably")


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
        measured(arch, Path(stage))
