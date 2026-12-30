"""Collect exactly the verified local runtime module inputs for personal review.
Pre-download the Go and Vue source releases cited in MATERIALS.md to a scratch
directory. Only the four npm tarballs with pinned lockfile integrity are fetched.
"""
import base64
import gzip
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile

work = Path(sys.argv[1])
output = Path("artifacts")
go_release = "go1.27.4.src.tar.gz"
go_hash = "73cfb8571aec0c01177687db87163d46aa20e9779672772891aa17654d9a6099"
vue_hash = "74763912f79bb09bdf518465e15fd82c77a09e0c9aa5b31a87a48a915e5c5447"
lock = json.loads(Path("package-lock.json").read_text())["packages"]
modules = json.loads((output / "ui-modules.json").read_text())
subprocess.run(["go", "mod", "verify"], check=True)
files = {}
manifest = []


def record(name, path, link, version, checksum=None):
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if checksum and digest != checksum:
        raise ValueError("source mismatch " + name)
    if name in files:
        raise ValueError("duplicate")
    files[name] = raw
    manifest.append(dict(path=name, sha256=digest, source=link, version=version, size=len(raw)))


record(go_release, work / go_release, "https://go.dev/dl/" + go_release, "1.27.4", go_hash)
record("vue-core-3.5.48.tar.gz", work / "vue-core.tar.gz",
       "https://github.com/vuejs/core/tree/66fe123e2cf87e5e9ee752e0d90af2494ca3048c", "3.5.48", vue_hash)
for line in Path("go.sum").read_text().splitlines():
    name, version, checksum = line.split()
    if version.endswith("/go.mod"):
        continue
    module = json.loads(subprocess.check_output(["go", "mod", "download", "-json", name + "@" + version]))
    if module["Sum"] != checksum:
        raise ValueError("module checksum differs " + name)
    record("go/" + name + "@" + version + ".zip", Path(module["Zip"]),
           "https://proxy.golang.org/" + name + "/@v/" + version + ".zip", version)
    manifest[-1]["goSum"] = checksum
for m in modules:
    pkg = lock["node_modules/" + m["name"]]
    if not pkg["resolved"].startswith("https://registry.npmjs.org/@vue/") or m["version"] != pkg["version"]:
        raise ValueError("not a pinned Vue runtime input")
    target = work / pkg["resolved"].split("/")[-1]
    if not target.exists():
        subprocess.run(["curl", "--max-time", "35", "-fsSL", pkg["resolved"], "-o", str(target)], check=True)
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(target.read_bytes()).digest()).decode()
    if integrity != pkg["integrity"]:
        raise ValueError("npm checksum differs")
    record("npm/" + target.name, target, pkg["resolved"], pkg["version"])
    manifest[-1]["integrity"] = integrity
with (output / "application-sources.tar.gz").open("wb") as sink, gzip.GzipFile(
    filename="", mode="wb", fileobj=sink, mtime=0, compresslevel=1
) as gz, tarfile.open(mode="w", fileobj=gz) as archive:
    for name in sorted(files):
        item = tarfile.TarInfo(name)
        item.size = len(files[name])
        item.mode = 0o644
        archive.addfile(item, io.BytesIO(files[name]))
(output / "application-sources.json").write_text(json.dumps(manifest, indent=2) + "\n")
print("Verified runtime source inputs", len(manifest))
