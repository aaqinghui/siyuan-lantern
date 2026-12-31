"""Fixed local operations for a pre-provisioned, single-writer service."""

from __future__ import annotations
import hashlib
from urllib.error import HTTPError
import ipaddress
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

from contract import (
    CAPS,
    CONTRACT,
    registry_repository,
    SHA,
    Refuse,
    canonical,
    parse_json,
    require,
)

DATA = Path("/srv/lantern/data")
GUARD = Path("/srv/lantern/guard")
BACKUPS = Path("/srv/lantern/backups")
ARCHIVE = Path("/mnt/lantern-recovery")
DRILL_ROOT = Path("/var/lib/lantern-update")
HERE = Path(__file__).resolve().parent
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
MIB = 1 << 20
GATE = Path("/srv/lantern/gate/maintenance")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        raise Refuse("unexpected redirect")


def local(args, env=None, raw=None, timeout=360):
    p = subprocess.run(
        args,
        input=raw,
        stdin=subprocess.DEVNULL if raw is None else None,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
    )
    require(p.returncode == 0, "local command failed")
    return p.stdout.strip()


def fsync_dir(folder):
    fd = os.open(folder, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def file_hash(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(256 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def memory_headroom(available, rollup):
    """Estimate only the private anonymous pages of the one process to be stopped."""
    # MemAvailable already accounts for reclaimable cache. VmRSS also contains
    # shared and file-backed pages. Subtract all non-anonymous RSS from the
    # private total for a conservative lower bound; never credit another unit.
    private = 0
    if rollup:
        try:
            sizes = {}
            for name in ("Rss", "Anonymous", "Private_Clean", "Private_Dirty"):
                hits = re.findall(r"(?m)^" + name + r":[ \t]+([0-9]+)[ \t]+kB$", rollup)
                if len(hits) != 1:
                    raise ValueError("invalid smaps rollup")
                sizes[name] = int(hits[0]) * 1024
            rss = sizes["Rss"]
            anon = sizes["Anonymous"]
            unique = sizes["Private_Clean"] + sizes["Private_Dirty"]
            if max(anon, unique) <= rss:
                private = max(0, unique - (rss - anon))
        except ValueError:
            pass
    credit = min(private, 160 * MIB)
    return credit, available >= 192 * MIB and available + credit >= 416 * MIB


def check_memory(pid):
    mem = Path("/proc/meminfo").read_text()
    available = int(re.search(r"(?m)^MemAvailable:\s+([0-9]+)\s+kB$", mem)[1]) * 1024
    try:
        rollup = (
            None if pid is None else Path("/proc", str(pid), "smaps_rollup").read_text()
        )
    except OSError:
        rollup = None
    _, admitted = memory_headroom(available, rollup)
    require(admitted, "insufficient memory headroom")


def archive_point(point, target):
    require(
        point.is_file() and not point.is_symlink() and point.stat().st_size > 0,
        "missing checkpoint",
    )
    ref = file_hash(point)
    final = target / (ref + ".lamp")
    if not final.exists():
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=target, delete=False) as f:
                temp = Path(f.name)
                with point.open("rb") as stream:
                    shutil.copyfileobj(stream, f, 256 * 1024)
                f.flush()
                os.fsync(f.fileno())
            require(file_hash(temp) == ref, "checkpoint copy mismatch")
            os.replace(temp, final)
            fsync_dir(target)
        finally:
            if temp:
                temp.unlink(missing_ok=True)
    require(
        not final.is_symlink() and file_hash(final) == ref,
        "checkpoint readback mismatch",
    )
    return ref


class Host:
    no_backup = False

    def __init__(self, cfg):
        mode = cfg.get("backup_mode", "enabled")
        require(mode in ("enabled", "disabled"), "unknown local backup policy")
        self.no_backup = mode == "disabled"
        self.registry = registry_repository(cfg.get("registry_host"))
        self.base = cfg["public_url"]
        u = urlsplit(self.base)
        require(
            u.scheme == "https"
            and u.hostname
            and u.hostname != cfg["registry_host"]
            and u.path == "/"
            and not u.query
            and not u.fragment
            and self.base == "https://" + u.hostname + "/"
            and re.fullmatch(r"[a-z0-9.-]+", u.hostname),
            "canonical HTTPS root required",
        )
        self.proxy = str(ipaddress.IPv4Address(cfg["proxy_ip"]))
        self.hermes = cfg["hermes_container"]
        require(
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", self.hermes),
            "invalid local container",
        )
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def compose(self, digest, *args):
        require(re.fullmatch("sha256:" + SHA, digest), "invalid image digest")
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/root",
            "PUBLIC_URL": self.base,
            "TRUSTED_PROXY": self.proxy,
            "LANTERN_IMAGE": self.registry + "@" + digest,
            "COMPOSE_DISABLE_ENV_FILE": "1",
        }
        return local(
            DOCKER
            + [
                "compose",
                "--env-file",
                "/dev/null",
                "-f",
                str(
                    HERE
                    / ("compose.no-backup.yaml" if self.no_backup else "compose.yaml")
                ),
                "-p",
                "lantern",
                *args,
            ],
            env,
        )

    def image(self, digest):
        require(re.fullmatch("sha256:" + SHA, digest), "invalid image digest")
        image = self.registry + "@" + digest
        row = parse_json(local(DOCKER + ["image", "inspect", image]))[0]
        c = row["Config"]
        require(
            image in row["RepoDigests"]
            and row["Os"] == "linux"
            and row["Architecture"] == "amd64"
            and c["User"] == "10001:10001"
            and c["Entrypoint"] == ["/app/lantern"]
            and not c.get("Cmd"),
            "unexpected image",
        )
        return row["Id"]

    def assert_running(self, digest):
        cid = self.compose(digest, "ps", "-q", "lantern").decode()
        require(re.fullmatch(r"[a-f0-9]{12,64}", cid), "one running instance required")
        row = parse_json(local(DOCKER + ["inspect", cid]))[0]
        require(
            row["Image"] == self.image(digest) and row["State"]["Running"],
            "running image drift",
        )
        binds = [m for m in row["Mounts"] if m["Type"] == "bind"]
        expected = {"/data": str(DATA), "/guard": str(GUARD)}
        if self.no_backup:
            expected["/run/lantern-gate"] = str(GATE.parent)
        else:
            expected["/backups"] = str(BACKUPS)
        require(
            len(binds) == len(expected)
            and {m["Destination"]: m["Source"] for m in binds} == expected,
            "volume identity changed",
        )
        values = row["Config"].get("Env", [])
        modes = [v for v in values if v.startswith("LANTERN_BACKUP_MODE=")]
        if self.no_backup:
            require(
                modes == ["LANTERN_BACKUP_MODE=disabled"]
                and [v for v in values if v.startswith("BACKUP_DIR=")]
                == ["BACKUP_DIR="]
                and [v for v in values if v.startswith("LANTERN_GATE_DIR=")]
                == ["LANTERN_GATE_DIR=/run/lantern-gate"]
                and all(
                    m["RW"] == (m["Destination"] != "/run/lantern-gate") for m in binds
                )
                and all(
                    m["Type"] == "bind"
                    or (m["Type"] == "tmpfs" and m["Destination"] == "/tmp")
                    for m in row["Mounts"]
                ),
                "unbacked runtime policy or mount mismatch",
            )
        else:
            require(
                modes in ([], ["LANTERN_BACKUP_MODE=enabled"]),
                "backed runtime mismatch",
            )
        return row["State"]["Pid"]

    def rollback_capable(self, digest):
        self.image(digest)
        # Help must advertise both offline operations before a live volume is touched.
        result = subprocess.run(
            DOCKER
            + [
                "run",
                "--rm",
                "--network=none",
                "--pull=never",
                "--read-only",
                "--cap-drop=ALL",
                self.registry + "@" + digest,
                "-h",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=30,
        )
        require(
            result.returncode == 0
            and all(
                re.search(rb"(?m)^\s*-" + flag + rb"\s", result.stdout)
                for flag in (
                    (b"verify-live", b"verify-stopped", b"witness-sequence")
                    if self.no_backup
                    else (b"inspect", b"checkpoint")
                )
            ),
            "rollback image does not implement the maintenance protocol",
        )

    def original(self, image, *, live, anchor=None):
        require(
            anchor is None or type(anchor) is int and 0 < anchor <= 2**63 - 1,
            "invalid known decision position",
        )
        require(
            self.no_backup and re.fullmatch("sha256:" + SHA, image),
            "explicit unbacked image check required",
        )
        # Neither the Docker socket, credentials nor backup directories enter
        # the verifier. Kernel-enforced read-only bind mounts include submounts.
        return parse_json(
            local(
                DOCKER
                + [
                    "run",
                    "--rm",
                    "--pull=never",
                    "--network=none",
                    "--read-only",
                    "--user=10001:10001",
                    "--cap-drop=ALL",
                    "--security-opt=no-new-privileges",
                    "--pids-limit=48",
                    "--memory=160m",
                    "--memory-swap=160m",
                    "--cpus=1",
                    "--env",
                    "GOMEMLIMIT=96MiB",
                    "--env",
                    "LANTERN_BACKUP_MODE=disabled",
                    "--env",
                    "BACKUP_DIR=",
                    "--env",
                    "DATA_DIR=/data",
                    "--env",
                    "GUARD_DIR=/guard",
                    "--env",
                    "PUBLIC_URL=" + self.base,
                    "--mount",
                    f"type=bind,src={DATA},dst=/data,readonly,bind-propagation=rprivate,bind-recursive=readonly",
                    "--mount",
                    f"type=bind,src={GUARD},dst=/guard,readonly,bind-propagation=rprivate,bind-recursive=readonly",
                    self.registry + "@" + image,
                    "-verify-live" if live else "-verify-stopped",
                    *(["-witness-sequence", str(anchor)] if anchor is not None else []),
                ],
                timeout=120,
            )
        )

    def volume_paths(self):
        paths = (DATA, GUARD) if self.no_backup else (DATA, GUARD, BACKUPS)
        for path in paths:
            st = path.stat()
            require(
                path.resolve() == path
                and path.is_dir()
                and st.st_uid == 10001
                and st.st_gid == 10001
                and not st.st_mode & 0o077,
                "unsafe or missing volume",
            )
        if self.no_backup:
            require(
                GATE.parent.is_dir()
                and GATE.parent.resolve() == GATE.parent
                and GATE.parent.stat().st_uid == 0
                and not GATE.parent.stat().st_mode & 0o022
                and GATE.parent.stat().st_mode & 0o001,
                "unsafe maintenance mount",
            )
            require(not os.path.samefile(DATA, GUARD), "overlapping volumes")
        return paths

    def prepare_first(self, target):
        require(
            self.no_backup and re.fullmatch("sha256:" + SHA, target), "wrong policy"
        )
        for path in self.volume_paths():
            require(not any(path.iterdir()), "first install requires empty volumes")
        check_memory(None)
        require(
            shutil.disk_usage("/var/lib").free >= 2048 * MIB, "insufficient image space"
        )
        local(
            DOCKER + ["pull", "--platform", "linux/amd64", self.registry + "@" + target]
        )
        self.rollback_capable(target)
        check_memory(None)
        for path in self.volume_paths():
            require(
                not any(path.iterdir()) and shutil.disk_usage(path).free >= 2048 * MIB,
                "unsafe initial volume",
            )

    def preflight(self, current, target, *, adopt=False):
        pid = self.assert_running(current)
        # A live two-volume adoption never stops its writer. The exact
        # running PID is still checked, but its pages cannot be credited.
        credit_pid = None if self.no_backup and (adopt or current == target) else pid
        paths = self.volume_paths()
        require(
            (DATA / "platform.db").is_file() and (GUARD / "journal.db").is_file(),
            "missing installation",
        )
        if not self.no_backup:
            require(
                ARCHIVE.is_mount()
                and ARCHIVE.resolve() == ARCHIVE
                and ARCHIVE.stat().st_dev != BACKUPS.stat().st_dev,
                "independent backup mount required",
            )
            paths += (ARCHIVE,)
        check_memory(credit_pid)
        used = int(local(["/usr/bin/du", "-sb", str(DATA)]).split()[0])
        for path in (*paths, Path("/var/lib/lantern-update")):
            require(
                shutil.disk_usage(path).free >= 3 * used + 2048 * MIB,
                "storage safety reserve",
            )
        require(
            shutil.disk_usage("/var/lib").free >= 2048 * MIB, "insufficient image space"
        )
        require(re.fullmatch("sha256:" + SHA, target), "invalid registry digest")
        local(
            DOCKER + ["pull", "--platform", "linux/amd64", self.registry + "@" + target]
        )
        self.image(target)
        self.rollback_capable(current)
        self.rollback_capable(target)
        # Pulling can wake the registry or consume page cache. Sample again
        # before isolation and reject if the running predecessor changed.
        require(self.assert_running(current) == pid, "predecessor changed during pull")
        check_memory(credit_pid)

    def isolate(self):
        require(
            GATE.parent.resolve() == GATE.parent
            and GATE.parent.is_dir()
            and not GATE.is_symlink(),
            "unsafe maintenance path",
        )
        if not GATE.exists():
            with GATE.open("xb") as f:
                f.write(b"maintenance")
                f.flush()
                # A non-root Caddy file matcher must be able to open this
                # fixed, non-secret marker despite the controller's 0077 umask.
                os.fchmod(f.fileno(), 0o644)
                os.fsync(f.fileno())
            fsync_dir(GATE.parent)
        require(
            GATE.is_file() and GATE.read_bytes() == b"maintenance",
            "untrusted maintenance state",
        )
        try:
            self.get("static/lantern-maintenance-probe")
        except HTTPError as exc:
            require(
                exc.code == 503
                and exc.headers.get("X-Lantern-Maintenance") == "closed",
                "maintenance gate inactive",
            )
            return
        raise Refuse("maintenance gate inactive")

    def reopen(self):
        GATE.unlink()
        fsync_dir(GATE.parent)

    def stop_known(self, allowed):
        candidate = next(iter(allowed))
        cid = self.compose(candidate, "ps", "-q", "lantern").decode()
        if not cid:
            return
        require(re.fullmatch(r"[a-f0-9]{12,64}", cid), "ambiguous live service")
        live = parse_json(local(DOCKER + ["inspect", cid]))[0]
        for digest in sorted(allowed):
            if live["Image"] == self.image(digest):
                self.assert_running(digest)
                self.stop(digest)
                return
        raise Refuse("unrecognized running image")

    def stop(self, digest):
        if self.no_backup:
            # Check again after the two potentially long read-only inspections.
            pid = self.assert_running(digest)
            require(
                GATE.is_file()
                and not GATE.is_symlink()
                and self.get("readyz", admission="closed") == b"ready"
                and GATE.is_file()
                and not GATE.is_symlink()
                and GATE.read_bytes() == b"maintenance"
                and self.assert_running(digest) == pid,
                "writer has not drained under the maintenance gate",
            )
        self.compose(digest, "stop", "--timeout", "300", "lantern")
        require(
            not self.compose(digest, "ps", "--status", "running", "-q", "lantern"),
            "service did not stop",
        )

    def inspect(self, digest):
        self.compose(
            digest,
            "run",
            "--rm",
            "--pull",
            "never",
            "--no-deps",
            "-T",
            "lantern",
            "-inspect",
        )

    def checkpoint(self, digest):
        require(not self.no_backup, "backup operations forbidden by host policy")
        before = set(BACKUPS.glob("*.lamp"))
        require(
            self.compose(
                digest,
                "run",
                "--rm",
                "--pull",
                "never",
                "--no-deps",
                "-T",
                "lantern",
                "-checkpoint",
            )
            == b"verified",
            "encrypted checkpoint failed",
        )
        created = set(BACKUPS.glob("*.lamp")) - before
        require(len(created) == 1, "ambiguous checkpoint")
        self.inspect(digest)
        return archive_point(created.pop(), ARCHIVE)

    def evidence(self, ref):
        require(not self.no_backup, "backup operations forbidden by host policy")
        require(
            re.fullmatch(SHA, ref)
            and ARCHIVE.is_mount()
            and ARCHIVE.resolve() == ARCHIVE
            and ARCHIVE.stat().st_dev != BACKUPS.stat().st_dev,
            "no independent restore point",
        )
        archive = ARCHIVE / (ref + ".lamp")
        require(
            not archive.is_symlink()
            and archive.is_file()
            and file_hash(archive) == ref,
            "archive identity changed",
        )
        return archive

    def rehearse(self, current, target, ref):
        require(not self.no_backup, "backup operations forbidden by host policy")
        # Never import over the live volumes. The service, not the controller, opens
        # the read-only key. The encrypted remote copy must decrypt into a fresh tree.
        archive = self.evidence(ref)
        key = GUARD / "backup.key"
        require(key.is_file() and not key.is_symlink(), "missing recovery key mount")
        with tempfile.TemporaryDirectory(dir=DRILL_ROOT, prefix="drill-") as name:
            root = Path(name)
            staged = root / "source.lamp"
            shutil.copyfile(archive, staged)
            require(file_hash(staged) == ref, "restore copy mismatch")
            os.chown(staged, 10001, 10001)
            staged.chmod(0o400)
            args = DOCKER + [
                "run",
                "--rm",
                "--network=none",
                "--pull=never",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--memory=320m",
                "--memory-swap=320m",
                "--cpus=1.5",
                "-e",
                "LANTERN_PROFILE=small",
                "-e",
                "GOMEMLIMIT=160MiB",
                "-e",
                "GOMAXPROCS=2",
            ]
            for leaf in ("data", "guard", "backups"):
                folder = root / leaf
                folder.mkdir(mode=0o700)
                os.chown(folder, 10001, 10001)
                args += ["--mount", f"type=bind,src={folder},dst=/{leaf}"]
            local(
                args
                + [
                    "--mount",
                    f"type=bind,src={staged},dst=/source.lamp,readonly",
                    "--mount",
                    f"type=bind,src={key},dst=/restore.key,readonly",
                    self.registry + "@" + target,
                    "-init",
                    "-import",
                    "/source.lamp",
                    "-key-file",
                    "/restore.key",
                ]
            )
            # Old binaries must read the candidate's newly written state before promotion.
            for image in dict.fromkeys((target, current)):
                self.rollback_capable(image)
                local(args + [self.registry + "@" + image, "-inspect"])
        return ref

    def start(self, digest):
        self.compose(
            digest,
            "up",
            "-d",
            "--no-build",
            "--pull",
            "never",
            "--no-deps",
            "--force-recreate",
            "lantern",
        )
        self.assert_running(digest)

    def get(self, path, body=None, *, admission=None):
        req = Request(
            self.base + path,
            data=body,
            headers={
                "Cache-Control": "no-cache",
                "Content-Type": "application/json",
                "X-Lantern": "1",
            },
        )
        with self.opener.open(req, timeout=5) as res:
            require(
                res.status == 200
                and "no-store" in res.headers.get("Cache-Control", ""),
                "cache or health problem",
            )
            if path == "readyz":
                mode = res.headers.get("X-Lantern-Backup-Mode")
                if self.no_backup:
                    expected = admission or ("closed" if GATE.exists() else "open")
                    require(
                        res.headers.get_all("X-Lantern-Admission") == [expected]
                        and res.headers.get_all("X-Lantern-Backup-Mode")
                        == ["disabled"],
                        "writer and gateway disagree on maintenance",
                    )
                require(
                    (mode == "disabled")
                    if self.no_backup
                    else (mode in (None, "enabled")),
                    "running storage policy mismatch",
                )
                require(
                    res.headers.get("X-Lantern-Contract") == CONTRACT,
                    "incompatible protocol",
                )
            return res.read(1024 * 1024)

    def healthy(self, digest):
        self.assert_running(digest)
        for attempt in range(60):
            try:
                require(
                    self.get("healthz") == b"ready" and self.get("readyz") == b"ready",
                    "not ready",
                )
                require(
                    b"NOTICE-ui.txt" in self.get("admin/")
                    and self.get("static/reader.css")
                    and b"Permission is hereby granted"
                    in self.get("admin/NOTICE-ui.txt"),
                    "static content mismatch",
                )
                self.assert_running(digest)
                return
            except (OSError, Refuse, ValueError):
                if attempt == 59:
                    raise Refuse("readiness failed")
                time.sleep(2)

    def business(self, digest):
        require(not GATE.exists(), "still in maintenance")
        self.assert_running(digest)
        info = parse_json(
            self.get("api/v1/device/pair", canonical({"Action": "capabilities"}))
        )
        require(
            info
            == {"Major": 1, "Minor": 4, "Content": 1, "Rules": 3, "Capabilities": CAPS},
            "live client negotiation failed",
        )
        assets = re.findall(
            rb'["\x27]/admin/(assets/[a-zA-Z0-9_-]+\.(?:css|js))["\x27]',
            self.get("admin/"),
        )
        require(
            {a.rsplit(b".", 1)[1] for a in assets} == {b"js", b"css"},
            "incomplete administration bundle",
        )
        for resource in assets:
            require(
                len(self.get("admin/" + resource.decode("ascii"))) > 0,
                "missing administration bundle",
            )
        try:
            self.get("static/lantern-maintenance-probe")
        except HTTPError as exc:
            require(
                exc.code == 404 and not exc.headers.get("X-Lantern-Maintenance"),
                "maintenance still intercepting requests",
            )
            return
        raise Refuse("unexpected response from unassigned visitor route")

    def market(self, meta, package, mode):
        msg = canonical({"meta": meta, "mode": mode}) + package
        result = local(
            DOCKER
            + [
                "exec",
                "-i",
                self.hermes,
                "python3",
                "-I",
                "-B",
                "/opt/lantern-market/market.py",
            ],
            raw=msg,
            timeout=180,
        )
        require(
            result
            in (
                (b"withdrawn",)
                if mode == "confirm-withdrawal"
                else (b"absent", b"verified")
            ),
            "store response not confirmed",
        )
        return result.decode()
