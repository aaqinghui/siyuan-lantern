"""Short synthetic Linux cgroup v2 test. Use only inside a disposable guest."""

import http.client, json, os, platform, re, socket, subprocess as sp, sys, threading, time, uuid
from pathlib import Path
from urllib.parse import urlencode, urlsplit
import concurrent.futures
import hashlib
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measure_evidence import ClockSampler, Trace, clock, error_code, stable_clock, volumes


def uid():
    return str(uuid.uuid4())


def docker(*arg):
    return sp.check_output(
        ["docker", "--host", "unix:///var/run/docker.sock", *arg],
        text=True,
        stderr=sp.DEVNULL,
        timeout=35,
    ).strip()


def ensure(value, label):
    if not value:
        raise RuntimeError(label)


arch, profile = sys.argv[1:3]
assert (
    os.environ.get("LANTERN_SHORT_GUEST") == "isolated"
    and arch in ("arm64", "amd64")
    and profile in ("baseline", "limited", "candidate")
)
qemu = arch == "amd64" and platform.machine() == "aarch64"
image = (
    ("lantern:local" if arch == "arm64" else "lantern:amd64-review")
    if profile != "candidate"
    else "lantern:ready-" + arch
)

handle = "lite-" + uid()[:12]
cold = os.environ.get("LANTERN_COLD_ONLY") == "yes"
evidence_root = os.environ.get("LANTERN_EVIDENCE_DIR") or tempfile.mkdtemp(
    prefix="lantern-results-"
)
trace = Trace(handle, evidence_root)
phase="image-inspect"
clock_sampler=ClockSampler(trace.start, lambda:phase)
trace.report.update(arch=arch, profile=profile, cold_only=cold, emulation=qemu)
try:
    image = docker("image", "inspect", image, "--format", "{{.Id}}")
except Exception as exc:
    trace.report["clock"]=clock_sampler.finish()
    trace.complete(False, failure={"category": "image-unavailable","phase":phase,"code":error_code(exc)})
    print(json.dumps(trace.report))
    sys.exit(1)
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
origin = "http://127.0.0.1:" + str(port)
vols = [handle + "-" + k for k in ("data", "guard", "backups")]
opt = [
    "--pull=never",
    "--platform",
    "linux/" + arch,
    "--read-only",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--tmpfs",
    "/tmp:noexec,nosuid,size=16m",
    "--cpus=1.5" if profile == "candidate" else "--cpus=2",
    "-e",
    "PUBLIC_URL=" + origin + "/",
]
for k, v in zip(("data", "guard", "backups"), vols):
    opt += ["-v", v + ":/" + k]
if profile != "baseline":
    opt += [
        "--memory=320m",
        "--memory-swap=320m",
        "-e",
        "GOMEMLIMIT=160MiB",
        "-e",
        "GOMAXPROCS=2",
        "-e",
        "LANTERN_PROFILE=small",
    ]
if qemu:
    opt += [
        "--entrypoint=/qemu",
        "-v",
        "/tmp/lantern-r3/qemu/usr/bin/qemu-x86_64-static:/qemu:ro",
    ]
cmd = [image] + (["/app/lantern"] if qemu else [])
phase = "boot"
samples = {}
end = threading.Event()
points = []
roots = {}
last_write = None
grant_target = None
grant_rights = []
last_headers = None
last_endpoint = None
cg = None
monitor_thread = None
failure = None
events = []
rollback = []
success = False
initialized = False
launched = False
memory_fault = {}


def event_lines():
    if cg is None:
        return []
    try:
        return [
            s
            for s in (cg / "memory.events").read_text().splitlines()
            if re.fullmatch(r"[a-z_]+ \d+", s)
        ]
    except OSError:
        return []


def capture(name):
    moment = clock()
    points.append(
        {
            "step": name,
            "time": moment,
            "commits": volumes(roots),
            "memory": event_lines(),
        }
    )
    trace.report["checkpoints"] = points
    trace.save()


def monitor():
    # Only the original writer's cgroup is sampled here. ClockSampler remains
    # active across shutdown, checkpoint, restart and the final offline read.
    while not end.is_set():
        try:
            st = (proc / "status").read_text()
            m = [
                int(re.search(x + r":\s*(\d+)", st)[1]) / 1024
                for x in ["VmRSS", "VmHWM"]
            ]
            m += [
                int((cg / k).read_text()) / 1048576
                for k in ["memory.current", "memory.peak"]
            ]
            s = (cg / "memory.stat").read_text()
            m += [m[2] - int(re.search(r"inactive_file (\d+)", s)[1]) / 1048576]
            samples.setdefault(phase, []).append(m)
        except Exception as exc:
            memory_fault.update(phase=phase,code=error_code(exc))
            return
        end.wait(0.02)


def mark(label):
    global phase
    phase = label
    time.sleep(0.1)


def exchange(path, body, headers):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=18)
    try:
        c.request("GET" if body is None else "POST", path, body, headers)
        r = c.getresponse()
        return r.status, r.read(), r.getheader("Set-Cookie", "").split(";")[0]
    finally:
        c.close()


def request(
    path, body=None, headers=None, expected=200, *, action=None, op=None, scope=None
):
    global last_write, last_headers, last_endpoint
    heads = {} if headers is None else headers
    classified = action or (
        "unclaimed-readyz"
        if path == "/readyz" and phase == "empty"
        else "probe"
        if path in ("/readyz", "/healthz")
        else "viewer"
    )
    item = trace.before(phase, classified, op, scope)
    if action and action not in (
        "query",
        "snapshot",
        "maintenanceStatus",
        "capabilities",
    ):
        last_write = item
        last_headers = heads
        last_endpoint = (
            "device/action" if path.startswith("/api/v1/device/") else "admin/action"
        )
    try:
        status, raw, cookie = exchange(path, body, heads)
    except Exception:
        trace.after(item, None, expected)
        raise
    trace.after(item, status, expected, raw if status >= 400 else None)
    ensure(item["result"] == "ok", "HTTP check failed")
    return raw, cookie


def diagnose():
    # No login or operation replay. Only the existing session may query the
    # original action and inspect current device rights on this same installation.
    if last_write is None:
        return

    def read_only(body):
        assert body["Action"] in ("query", "snapshot")
        if body["Action"] == "query":
            assert body["ID"] == last_write["op"]
            endpoint = last_endpoint
            heads = last_headers
        else:
            if not admin:
                raise RuntimeError("no author session")
            endpoint = "admin/action"
            heads = {
                "Origin": origin,
                "X-Lantern": "1",
                "Cookie": admin,
                "Content-Type": "application/json",
            }
        code, data, _ = exchange("/api/v1/" + endpoint, json.dumps(body), heads)
        return code, data

    trace.reconcile(last_write, read_only, actor, grant_target, grant_rights)


admin = ""
actor = ""
proof = uid() + uid()
pwd = uid()
reader = uid()


def api(endpoint, action, **fields):
    global admin
    body = {"Action": action, **fields}
    heads = {"Content-Type": "application/json", "X-Lantern": "1"}
    if endpoint.startswith("device/"):
        heads.update(
            {
                "X-Proof": proof,
                "X-Device": actor,
                "X-Lantern-Contract": "1.4-content1-rules3-birth-cells-checks-preview-edits-delete-witness-diff-guardrefs-selection",
            }
        )
    else:
        heads.update({"Origin": origin, "Cookie": admin})
    if endpoint == "admin/action":
        body.setdefault("ID", uid())
    b, c = request(
        "/api/v1/" + endpoint,
        json.dumps(body),
        heads,
        action=action,
        op=body.get("ID"),
        scope=("new" if body.get("Target") == "new" else "existing")
        if action == "grant"
        else None,
    )
    if endpoint == "identity":
        admin = c
    return json.loads(b)


def adm(a, **f):
    return api("admin/action", a, **f)


def dev(a, **f):
    return api("device/action", a, **f)


def grant(target):
    global grant_target, grant_rights
    grant_target = target
    grant_rights = ["view", "preview"] + (
        ["create"] if target == "new" else ["publish", "update", "sync"]
    )
    scope = "new" if target == "new" else "existing"
    capture("before-grant-" + scope)
    # Allocate once, before any network I/O. The ID is retained even after a lost reply.
    operation = uid()
    reply = adm(
        "grant",
        ID=operation,
        Actor=actor,
        Target=target,
        Grant={"Rights": grant_rights},
        Reauth=pwd,
    )
    ensure(
        reply.get("ID") == operation, "grant response did not match original operation"
    )
    capture("after-grant-" + scope)


def publish(source, target="new", text="初始", password="", attachment=None):
    intent = {"Target": target, "Kind": "book", "Root": "book", "Sources": [source]}
    if target == "new":
        intent.update(Single=True, Follow=True, Password=password)
    doc = {
        "Source": source,
        "Title": "合成文档",
        "Markdown": text + "  " + ("简短资料 " * 500),
        "Ancestors": ["book"],
        "Files": [],
    }
    task = uid()
    b = {"ID": task, "Intent": intent}
    p = dev("begin", Authorize=True, **b)
    o = dev("begin", Permit=p["Permit"], **b)
    if attachment is not None:
        fingerprint = hashlib.sha256(attachment).hexdigest()
        doc["Markdown"] += "\n\n[[file:0]]"
        doc["Files"] = [
            {"Name": "synthetic.txt", "Hash": fingerprint, "Size": len(attachment)}
        ]
        for i in range(0, len(attachment), 1 << 20):
            request(
                "/api/v1/device/upload?op="
                + task
                + "&hash="
                + fingerprint
                + "&part="
                + str(i >> 20),
                attachment[i : i + (1 << 20)],
                {
                    "Content-Type": "application/octet-stream",
                    "X-Device": actor,
                    "X-Proof": proof,
                    "X-Lantern": "1",
                    "X-Lantern-Contract": "1.4-content1-rules3-birth-cells-checks-preview-edits-delete-witness-diff-guardrefs-selection",
                },
                action="upload",
                op=task,
            )
    s = dev("stage", ID=task, Confirm=o["Confirm"], Docs=[doc])
    return dev("commit", ID=task, Confirm=s["Confirm"])


def login():
    api("identity", "login", Password=pwd)


def verify():
    data, cookie = request(
        protected,
        urlencode({"password": reader}),
        {"Content-Type": "application/x-www-form-urlencoded", "Origin": origin},
        303,
    )
    assert (
        cookie and "加密".encode() in request(protected, headers={"Cookie": cookie})[0]
    )


try:
    phase="initialize"
    docker("run", "--rm", "--network=none", *opt, *cmd, "-init")
    initialized = True
    roots = {
        name: Path(docker("volume", "inspect", "--format", "{{.Mountpoint}}", vol))
        for name, vol in zip(("data", "guard", "backups"), vols)
    }
    ensure(
        all(
            path.name == "_data" and path.parent.name == vol
            for path, vol in zip(roots.values(), vols)
        ),
        "unexpected fixture volume",
    )
    capture("initialized")
    phase="boot"
    docker("run", "--name", handle, "-d", "-p", f"127.0.0.1:{port}:8844", *opt, *cmd)
    launched = True
    pid = docker("inspect", "--format", "{{.State.Pid}}", handle)
    proc = Path("/proc", pid)
    cg = Path("/sys/fs/cgroup" + (proc / "cgroup").read_text().strip().split("::")[1])
    t = threading.Thread(target=monitor, daemon=True)
    t.start()
    monitor_thread = t
    for i in range(80):
        try:
            if request("/healthz")[0] == b"ready":
                break
        except OSError:
            time.sleep(0.1)
    mark("empty")
    time.sleep(1)
    if profile == "candidate":
        ensure(request("/healthz")[0] == b"ready", "unhealthy before claim")
        request("/readyz", expected=503)
        ensure(
            request("/healthz")[0] == b"ready",
            "readiness 503 not confined to unclaimed state",
        )
        trace.report["unclaimed_probe_verified"] = True
    mark("claim_pair_grant")
    claim = (proc / "root/guard/claim").read_text().strip()
    api(
        "identity",
        "claim",
        Name="合成测量",
        Zone="Asia/Shanghai",
        Proof=claim,
        Password=pwd,
    )
    p = api("device/pair", "pair", Name="轻量合成", Proof=proof)
    actor = p["Device"]
    adm("device", Actor=actor, Mode="active", Code=p["Code"], Reauth=pwd)
    grant("new")
    if profile == "candidate":
        assert (
            request("/readyz")[0] == b"ready"
            and b"Permission is hereby granted" in request("/admin/NOTICE-ui.txt")[0]
        )
    mark("publish")
    pub = publish("article")
    url = urlsplit(pub["URL"]).path
    protected = urlsplit(publish("secret", text="加密", password=reader)["URL"]).path
    grant(pub["Target"])
    if cold:
        diagnose()
        query, rights = trace.report["diagnostics"]
        ensure(
            query.get("same_id")
            and query.get("matches_action")
            and query.get("state") == "done"
            and rights.get("device_active")
            and rights.get("rights_match"),
            "grant not confirmed",
        )
        mark("cold_verified")
    else:
        mark("browse")
        for _ in range(5):
            assert "初始".encode() in request(url)[0]
            time.sleep(0.18)
        mark("admin")
        for _ in range(3):
            assert request("/admin/")[0]
            assert len(adm("snapshot")["Dest"]) == 2
            time.sleep(0.2)
        mark("login")
        login()
        time.sleep(0.25)
        mark("reader_password")
        verify()
        time.sleep(0.3)
        mark("reader_author_overlap")
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            one = pool.submit(verify)
            time.sleep(0.015)
            two = pool.submit(login)
            one.result()
            two.result()
        mark("update")
        publish("article", pub["Target"], "修订")
        assert "修订".encode() in request(url)[0]
        if profile == "candidate":
            mark("asset_upload")
            payload = b"sample-data\n" * (1 << 20)
            file_url = urlsplit(publish("filetest", attachment=payload)["URL"]).path
            page = request(file_url)[0].decode()
            match = re.search(r'download href="([^"]+/file/download/[^"]+)"', page)
            ensure(match is not None, "synthetic attachment link missing")
            download = urlsplit(match.group(1)).path
            mark("asset_article_four")
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                pages = [pool.submit(request, file_url) for _ in range(4)]
                ensure(
                    all(download.encode() in row.result()[0] for row in pages),
                    "article attachment visibility",
                )
            mark("asset_get")
            assert request(download)[0] == payload
            assert (
                request(download, headers={"Range": "bytes=32766-32770"}, expected=206)[
                    0
                ]
                == payload[32766:32771]
            )
        mark("backup")
        job = "mjob-" + uid()
        adm("backup", ID=job, Mode="background", Reauth=pwd)
        if profile == "candidate":
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                readers = [pool.submit(request, download) for _ in range(2)]
                ensure(
                    all(r.result()[0] == payload for r in readers),
                    "concurrent read mismatch",
                )
        for i in range(80):
            state = adm("maintenanceStatus", ID=job)["Job"]["State"]
            if state != "running":
                break
            time.sleep(0.1)
        assert state == "done"
        if profile == "candidate":
            mark("withdraw_asset")
            adm("withdraw", Source="filetest", Terminate=True, Reauth=pwd)
            request(download, expected=404)
            request(file_url, expected=404)
            request(download, headers={"Range": "bytes=0-7"}, expected=404)
        mark("settle")
        time.sleep(9)
        end.set()
        t.join()
        events = (cg / "memory.events").read_text().splitlines()
        rollback = []
        if profile == "candidate":
            phase="checkpoint-stop"
            docker("stop", "--time", "25", handle)
            phase="pre-checkpoint-inspect"
            docker("run", "--rm", *opt, *cmd, "-inspect")
            phase="checkpoint"
            ensure(
                docker("run", "--rm", *opt, *cmd, "-checkpoint") == "verified",
                "encrypted checkpoint",
            )
            phase="post-checkpoint-inspect"
            docker("run", "--rm", *opt, *cmd, "-inspect")
            phase="restart"
            docker("start", handle)
            for _ in range(100):
                try:
                    if request("/readyz")[0] == b"ready":
                        break
                except (OSError, RuntimeError):
                    time.sleep(0.15)
            assert (
                request("/readyz")[0] == b"ready" and "修订".encode() in request(url)[0]
            )
            login()
            assert len(adm("snapshot")["Maintenance"]["Points"]) == 2
            phase="restart-withdraw"
            adm("withdraw", Source="article", Terminate=True, Reauth=pwd)
            request(url, expected=404)
            request(download, expected=404)
            request(file_url, expected=404)
            if os.environ.get("LANTERN_COMPARE_IMAGES") == "review":
                phase="predecessor-check"
                docker("stop", "--time", "25", handle)
                for tag in (
                    "lantern:prior-" + arch,
                    "lantern:local" if arch == "arm64" else "lantern:amd64-review",
                ):
                    previous = docker("image", "inspect", tag, "--format", "{{.Id}}")
                    testcmd = [previous] + cmd[1:]
                    docker("run", "--rm", *opt, *testcmd, "-inspect")
                    ready = checkpoint = False
                    try:
                        checkpoint = (
                            docker("run", "--rm", *opt, *testcmd, "-checkpoint")
                            == "verified"
                        )
                    except sp.CalledProcessError:
                        pass
                    tmp = handle + "-previous"
                    try:
                        docker(
                            "run",
                            "--name",
                            tmp,
                            "-d",
                            "-p",
                            f"127.0.0.1:{port}:8844",
                            *opt,
                            *testcmd,
                        )
                        for _ in range(100):
                            try:
                                if request("/healthz")[0] == b"ready":
                                    break
                            except (OSError, RuntimeError):
                                time.sleep(0.15)
                        for _ in range(40 if checkpoint else 1):
                            try:
                                ready = request("/readyz")[0] == b"ready"
                                if ready:
                                    break
                            except (OSError, RuntimeError):
                                time.sleep(0.12)
                        login()
                        request(url, expected=404)
                        request(download, expected=404)
                        request(file_url, expected=404)
                        verify()
                        ensure(
                            bool(adm("snapshot")["Maintenance"]["Points"]),
                            "prior program could not read recovery points",
                        )
                    finally:
                        docker("stop", "--time", "25", tmp)
                        docker("rm", tmp)
                    docker("run", "--rm", *opt, *testcmd, "-inspect")
                    rollback.append(
                        {
                            "image": previous,
                            "inspect": True,
                            "readyz": ready,
                            "checkpoint": checkpoint,
                            "withdrawn_denied": True,
                            "protected_ok": True,
                        }
                    )
                ensure(
                    rollback[0]["readyz"]
                    and rollback[0]["checkpoint"]
                    and not rollback[1]["readyz"]
                    and not rollback[1]["checkpoint"],
                    "unexpected predecessor capability",
                )
    success = True
except BaseException as exc:
    failure = {
        "phase": phase,
        "code":error_code(exc),
        "category": type(exc).__name__
        if type(exc).__name__
        in {
            "OSError",
            "RuntimeError",
            "TimeoutError",
            "AssertionError",
            "CalledProcessError",
            "ConnectionError",
            "TimeoutExpired",
            "ConnectionResetError",
            "ConnectionRefusedError",
            "JSONDecodeError",
        }
        else "unexpected",
    }
    if last_write is not None:
        failure["original"] = last_write.copy()
    if trace.report["actions"] and trace.report["actions"][-1]["result"] != "ok":
        failure["failed_request"] = trace.report["actions"][-1].copy()
        if failure["failed_request"].get("http") is not None:
            failure["code"]=failure["failed_request"]["http"]
    trace.report.update(failure=failure, outcome="failed")
    trace.save()
    if launched:
        capture("failure-live")
        if not trace.report["diagnostics"]:
            diagnose()
finally:
    end.set()
    if monitor_thread:
        monitor_thread.join(timeout=2)
        if monitor_thread.is_alive():
            memory_fault.update(phase=phase,code="monitor-timeout")
    events = events or event_lines()
    keys = [
        "rss",
        "rss_peak_since_start",
        "cgroup",
        "cgroup_peak_since_start",
        "working",
    ]
    metrics = {
        k: {
            "samples": len(rows),
            "sample_max": {a: round(max(x), 2) for a, x in zip(keys, zip(*rows))},
            "last": {a: round(x, 2) for a, x in zip(keys, rows[-1])},
        }
        for k, rows in samples.items()
        if rows
    }
    trace.report.update(image=image, metrics=metrics, events=events, memory_fault=memory_fault)
    trace.save()
    offline = {"stopped": not launched, "inspect": False}
    offline_error=None
    if launched:
        phase="final-stop"
        try:
            docker("stop", "--time", "25", handle)
            offline["stopped"] = (
                docker("inspect", "--format", "{{.State.Running}}", handle) == "false"
            )
            offline["oom_killed"] = (
                docker("inspect", "--format", "{{.State.OOMKilled}}", handle) == "true"
            )
        except Exception as exc:
            offline["stop_error"] = True
            offline_error={"phase":phase,"code":error_code(exc),"category":"stop-failed"}
    if initialized and offline["stopped"]:
        phase="final-inspect"
        try:
            docker("run", "--rm", "--network=none", *opt, *cmd, "-inspect")
            offline["inspect"] = True
        except Exception as exc:
            offline["inspect_error"] = True
            offline_error=offline_error or {"phase":phase,"code":error_code(exc),"category":"inspect-failed"}
        phase="stopped-readback"
        capture("stopped")
    if offline_error is not None:
        offline["failure"]=offline_error
    commits = points[-1]["commits"] if points else {}
    clock_stats=clock_sampler.finish()
    trace.report["clock"]=clock_stats
    success = bool(
        success
        and events
        and not memory_fault
        and offline_error is None
        and stable_clock(clock_stats)
        and offline["inspect"]
        and not offline.get("oom_killed")
        and commits.get("consistent")
        and commits.get("guard", {}).get("clean")
        and not commits.get("data", {}).get("pending")
        and not commits.get("guard", {}).get("pending")
    )
    if not success and failure is None:
        if offline_error is not None:
            failure=offline_error
        elif memory_fault:
            failure={"category":"memory-sampling-failed", **memory_fault}
        elif not stable_clock(clock_stats):
            failure={"phase":phase,"category":"unstable-or-incomplete-clock","code":"clock-incomplete",**clock_stats.get("fault",{})}
        else:
            failure={"phase":phase,"category":"offline-or-monitor-failed","code":"incomplete-evidence"}
    summary = dict(
        checkpoint_restart_revoke=bool(success and profile == "candidate" and not cold),
        attachment_bytes=len(payload)
        if profile == "candidate" and not cold and "payload" in globals()
        else 0,
        rollback=rollback,
        platform=platform.platform(),
        units="MiB",
        period_ms=20,
        cpu_limit=1.5 if profile == "candidate" else 2,
        memory_limit_mib=320 if profile != "baseline" else None,
        go_memory_mib=160 if profile != "baseline" else None,
        offline=offline,
        failure=failure,
        volumes_retained=True,
    )
    trace.complete(success, **summary)
    if success:
        try:
            docker("rm", handle)
            for vol in vols:
                docker("volume", "rm", vol)
            summary["volumes_retained"] = False
        except Exception as exc:
            success = False
            summary["failure"] = {
                "phase": "cleanup",
                "code":error_code(exc),
                "category": "fixture-cleanup-incomplete",
            }
    print(json.dumps(trace.complete(success, **summary)), flush=True)
if not success:
    sys.exit(1)
