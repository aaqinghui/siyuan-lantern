"""Build a minimal image context and verify an actual Docker export, without extracting it."""

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
import io
import os
import tempfile

META = json.loads(Path("verification/runtime.json").read_text())
PROJECT = Path("../LICENSE")


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def prepare(out, arch, loader):
    row = META[arch]
    check(out.is_dir() and (out / "lantern").is_file(), "missing build")
    check(
        sha(Path("verification/NOTICE-musl.txt").read_bytes())
        == META["copyrightSha256"],
        "musl notice",
    )
    check(
        sha(Path("verification/NOTICE-zig.txt").read_bytes())
        == META["zig"]["notice_sha256"],
        "Zig notice",
    )
    (out / "lib").mkdir()
    lib = out / "lib" / row["loader"]
    if loader:
        shutil.copyfile(loader, lib)
    else:
        docker = ["docker", "--host", "unix:///var/run/docker.sock"]
        subprocess.run(
            docker + ["pull", "--platform", "linux/" + arch, META["base"]], check=True
        )
        cid = subprocess.check_output(
            docker + ["create", "--platform", "linux/" + arch, META["base"]], text=True
        ).strip()
        try:
            subprocess.run(
                docker + ["cp", cid + ":/lib/" + row["loader"], str(lib)], check=True
            )
        finally:
            subprocess.run(docker + ["rm", cid], check=True)
    check(
        not lib.is_symlink() and sha(lib.read_bytes()) == row["sha256"],
        "unexpected dynamic loader",
    )
    lib.chmod(0o755)
    for leaf in ("data", "guard", "backups"):
        (out / "volumes" / leaf).mkdir(mode=0o700, parents=True)
    for src in ["reader", "dist/admin"]:
        public = out / src
        shutil.copytree(src, public)
        # A private checkout may use umask 0077. Normalize only the published
        # static copies in the scratch context, never source files or volumes.
        for item in (public, *public.rglob("*")):
            item.chmod(0o755 if item.is_dir() else 0o644)
    for src in [
        "artifacts/NOTICE-ui.txt",
        "verification/NOTICE-musl.txt",
        "verification/NOTICE-zig.txt",
        "verification/NOTICE-musl-zig.txt",
    ]:
        shutil.copyfile(src, out / Path(src).name)
    (out / "NOTICE-project.txt").write_bytes(PROJECT.read_bytes())
    shutil.copyfile("deploy/Dockerfile.runtime", out / "Dockerfile")


def verify(archive, arch):
    row = META[arch]
    expected = {
        "licenses/NOTICE-project.txt": PROJECT.read_bytes(),
        "licenses/NOTICE-ui.txt": Path("artifacts/NOTICE-ui.txt").read_bytes(),
        "licenses/NOTICE-musl.txt": Path("verification/NOTICE-musl.txt").read_bytes(),
        "licenses/NOTICE-zig.txt": Path("verification/NOTICE-zig.txt").read_bytes(),
        "licenses/NOTICE-musl-zig.txt": Path(
            "verification/NOTICE-musl-zig.txt"
        ).read_bytes(),
    }
    for src in ["reader", "dist/admin"]:
        for f in Path(src).rglob("*"):
            if f.is_file():
                expected["app/" + f.as_posix()] = f.read_bytes()
    files, dirs = {}, set()
    with tarfile.open(archive, "r:*") as tar:
        check(len(tar.getnames()) == len(set(tar.getnames())), "duplicate image member")
        manifests = json.load(tar.extractfile("manifest.json"))
        check(len(manifests) == 1, "expected one platform")
        manifest = manifests[0]
        config = json.load(tar.extractfile(manifest["Config"]))
        cfg = config["config"]
        check(
            config["os"] == "linux" and config["architecture"] == arch,
            "wrong architecture",
        )
        check(
            cfg["User"] == "10001:10001"
            and cfg["Entrypoint"] == ["/app/lantern"]
            and cfg["WorkingDir"] == "/app"
            and not cfg.get("Cmd"),
            "runtime configuration",
        )
        allowed_env = {
            "DATA_DIR=/data",
            "GUARD_DIR=/guard",
            "BACKUP_DIR=/backups",
            "LISTEN=0.0.0.0:8844",
        }
        env = set(cfg["Env"])
        check(
            env == allowed_env
            or env
            == allowed_env
            | {"PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"},
            "image environment",
        )
        for layer in manifest["Layers"]:
            raw = tar.extractfile(layer).read()
            if layer.startswith("blobs/sha256/"):
                check(sha(raw) == layer.split("/")[-1], "layer digest")
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as inner:
                for entry in inner:
                    path = PurePosixPath(entry.name)
                    check(
                        not path.is_absolute()
                        and ".." not in path.parts
                        and "\\" not in entry.name,
                        "unsafe layer entry",
                    )
                    if path.parts[:2] in (("app", "reader"), ("app", "dist")):
                        check(
                            entry.mode & (0o001 if entry.isdir() else 0o004)
                            and not entry.mode & 0o022,
                            "unreadable or writable public static path",
                        )
                    if entry.isdir():
                        if str(path) in ("data", "guard", "backups"):
                            check(
                                (entry.uid, entry.gid) == (10001, 10001),
                                "wrong volume owner",
                            )
                            dirs.add(str(path))
                        continue
                    check(
                        entry.isfile()
                        and str(path) not in files
                        and entry.name == str(path)
                        and not entry.mode & 0o6000,
                        "non-regular, duplicate or privileged file",
                    )
                    files[str(path)] = inner.extractfile(entry).read()
    loader = "lib/" + row["loader"]
    check(dirs == {"data", "guard", "backups"}, "volume initialization")
    check(
        set(files) == set(expected) | {"app/lantern", "licenses/NOTICE-go.txt", loader},
        "extra or missing file",
    )
    check(all(files[k] == v for k, v in expected.items()), "web or notice mismatch")
    check(
        sha(files[loader]) == row["sha256"]
        and sha(files["licenses/NOTICE-musl.txt"]) == META["copyrightSha256"]
        and sha(files["licenses/NOTICE-zig.txt"]) == META["zig"]["notice_sha256"],
        "musl mismatch",
    )
    with tempfile.TemporaryDirectory() as temp:
        binary = Path(temp, "service")
        binary.write_bytes(files["app/lantern"])
        info = subprocess.check_output(["go", "version", "-m", str(binary)], text=True)
        lines = [x.strip().split("\t") for x in info.splitlines()[1:]]
        deps = sorted(str(x[1]) + " " + x[2] for x in lines if x[0] == "dep")
        target = subprocess.check_output(
            [
                "go",
                "list",
                "-deps",
                "-tags",
                "sqlite_fts5",
                "-f",
                "{{with .Module}}{{if not .Main}}{{.Path}} {{.Version}}{{end}}{{end}}",
                ".",
            ],
            env={**os.environ, "GOOS": "linux", "GOARCH": arch, "CGO_ENABLED": "1"},
            text=True,
        )
        approved = sorted(set(target.splitlines()) - {""})
        sums = set(Path("go.sum").read_text().splitlines())
        check(
            all(" ".join(x[1:]) in sums for x in lines if x[0] == "dep"),
            "Go checksum or replacement",
        )
        check(
            deps == approved
            and "go1.27.4" in info
            and "GOOS=linux" in info
            and "GOARCH=" + arch in info
            and "CGO_ENABLED=1" in info
            and "-tags=sqlite_fts5" in info
            and "local/lantern" in info,
            "Go build metadata",
        )
        notice = Path(temp, "notice")
        subprocess.run(
            ["go", "run", "tools/notices.go", "linux", arch, str(notice)], check=True
        )
        check(
            files["licenses/NOTICE-go.txt"] == notice.read_bytes(),
            "Go notices mismatch",
        )
    link = json.loads(Path("artifacts", "link-" + arch + ".json").read_bytes())
    check(
        link["arch"] == arch
        and link["final_sha256"] == sha(files["app/lantern"])
        and link["interpreter"] == "/lib/" + row["loader"]
        and link["needed"] == ["libc.so"]
        and not link["static_archive_members"]
        and link["startup"] == "crt1.o"
        and sha(files["licenses/NOTICE-musl-zig.txt"])
        == META["zig"]["musl_notice_sha256"],
        "link evidence differs from actual image",
    )
    output = {
        "link": link,
        "arch": arch,
        "files": {name: sha(raw) for name, raw in sorted(files.items())},
        "go": deps,
        "runtime": {
            **row,
            "musl_version": META["version"],
            "musl_source": META["source"],
            "aports": META["aports"],
            "aports_sha256": META["aports_sha256"],
            "zig": META["zig"],
        },
        "ui": json.loads(Path("artifacts/ui-modules.json").read_text()),
    }
    Path("artifacts", "sbom-" + arch + ".json").write_text(
        json.dumps(output, indent=2) + "\n"
    )
    print("Verified", arch, len(files), "regular files and", len(deps), "Go modules")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("prepare", "verify"))
    parser.add_argument("arch", choices=("arm64", "amd64"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--loader", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.path, args.arch, args.loader)
    else:
        verify(args.path, args.arch)
