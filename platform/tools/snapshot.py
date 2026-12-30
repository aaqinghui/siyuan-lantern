"""Build the review snapshot from the checked application source only."""

import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import tempfile

app = Path(__file__).resolve().parents[1]
out = app / "artifacts"
excluded = {
    ".git",
    "var",
    "node_modules",
    "artifacts",
    "test-results",
    "dist",
    "package.zip",
    "lantern",
    "__pycache__",
    ".env",
    ".DS_Store",
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def audited_files():
    evidence = json.loads((out / "inventory.json").read_text())
    if evidence["scope"] != "personal" or evidence["problems"] or evidence["scopes"]["personal"]:
        raise ValueError("run npm run inventory and resolve source findings")
    records = {}
    for row in evidence["inventory"]:
        name = row["path"]
        if name.startswith(("dist/admin/", "package.zip/")):
            continue
        path = PurePosixPath(name)
        file = app / path
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in name
            or "\n" in name
            or "\r" in name
            or str(path) != name
            or excluded.intersection(path.parts)
            or file.is_symlink()
            or not file.is_file()
            or file.resolve() != file
            or name in records
        ):
            raise ValueError("unexpected source material")
        raw = file.read_bytes()
        if digest(raw) != row["sha256"]:
            raise ValueError("source changed since inventory: " + name)
        records[name] = raw
    if (app.parent / ".git").exists():
        actual = (
            subprocess.check_output(
                ["git", "ls-files", "-co", "--exclude-standard", "-z", "--", "."],
                cwd=app,
            )
            .decode()
            .rstrip("\0")
            .split("\0")
        )
        if sorted(actual) != sorted(records):
            raise ValueError("inventory and local source disagree")
    for required in [
        "LICENSE",
        "go.mod",
        "package.json",
        "plugin/plugin.json",
        "README.md",
        "MATERIALS.md",
        "ACCEPTANCE.md",
        "plugin/src/host.d.ts",
        "verification/origins.json",
        "verification/application-sources.json",
        "verification/NOTICE-musl.txt",
        "verification/NOTICE-zig.txt",
        "verification/NOTICE-musl-zig.txt",
        "tools/link_audit.py",
        "verification/runtime.json",
        "tools/runtime_image.py",
    ]:
        if required not in records:
            raise ValueError("missing source " + required)
    return {"platform/" + k: records[k] for k in sorted(records)}


def freeze():
    files = audited_files()
    archive = out / "lantern-source.tar.gz"
    with tempfile.TemporaryDirectory(dir=out) as scratch:
        tmp = Path(scratch) / archive.name
        with tmp.open("wb") as sink, gzip.GzipFile(
            filename="", mode="wb", fileobj=sink, mtime=0
        ) as gz, tarfile.open(mode="w", fileobj=gz, format=tarfile.USTAR_FORMAT) as tar:
            for name, raw in files.items():
                info = tarfile.TarInfo(name)
                info.size, info.mode, info.mtime = len(raw), 0o644, 0
                tar.addfile(info, io.BytesIO(raw))
        with tarfile.open(tmp, mode="r:gz") as check:
            if check.getnames() != list(files):
                raise ValueError("archive manifest mismatch")
            for member in check:
                if not member.isfile() or check.extractfile(member).read() != files[member.name]:
                    raise ValueError("archive payload mismatch")
        sums = Path(scratch) / "SOURCE-SHA256SUMS"
        sums.write_text("".join(digest(b) + "  " + n + "\n" for n, b in files.items()))
        tmp.replace(archive)
        sums.replace(out / sums.name)
    print("Verified", len(files), "source files. SHA-256", digest(archive.read_bytes()))


if __name__ == "__main__":
    freeze()
