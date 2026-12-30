"""Record actual Zig/LLD inputs and verify the final Linux binary, without modifying it.

Called as a CC wrapper during the final Go external link, then as a verifier.
Raw linker arguments and paths are confined to the build's temporary directory.
Only per-target summaries with hashes and logical component names leave it.
"""

from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import struct
import subprocess
import sys
import tempfile


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(p):
    return sha(Path(p).read_bytes())


def elf(data):
    """Inspect ELF64 little-endian section metadata. No toolchain-specific host binaries."""
    check(data[:6] == b"\x7fELF\x02\x01", "unexpected ELF format")
    header = struct.unpack_from("<16sHHIQQQIHHHHHH", data)
    machine = header[2]
    base = header[6]
    step, count, names = header[-3:]
    check(
        step == 64 and 0 < names < count <= 4096 and base + step * count <= len(data),
        "bad section metadata",
    )
    table = [
        struct.unpack_from("<IIQQQQIIQQ", data, base + i * step) for i in range(count)
    ]

    def body(section):
        offset, length = section[4:6]
        check(offset + length <= len(data), "truncated ELF section")
        return data[offset : offset + length]

    strings = body(table[names])

    def text(raw, i):
        return raw[i : raw.index(b"\0", i)].decode("ascii")

    sections = {text(strings, s[0]): s for s in table if s[1] != 8}
    interp = body(sections[".interp"]).rstrip(b"\0").decode("ascii")
    dynamic = body(sections[".dynamic"])
    dynstr = body(sections[".dynstr"])
    needed = [text(dynstr, v) for k, v in struct.iter_unpack("<qQ", dynamic) if k == 1]
    return machine, interp, needed, sections


def link():
    args = sys.argv[2:]
    zig = os.environ["ZIG"]
    target = os.environ["ZCPU"]
    check(target in ("aarch64", "x86_64"), "unknown architecture")
    command = [zig, "cc", "-target", target + "-linux-musl", "-dynamic"]
    if "-o" not in args or not any(Path(x).name == "go.o" for x in args):
        os.execv(zig, command + args)
    result = subprocess.run(
        command + ["-v", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    check(result.returncode == 0, "external link failed")
    lines = [
        s
        for s in result.stdout.decode().splitlines()
        if s.startswith("ld.lld ") and "go.o" in s
    ]
    check(len(lines) == 1, "cannot identify final LLD invocation")
    invocation = shlex.split(lines[0])
    check(
        invocation[0] == "ld.lld" and invocation.count("-o") == 1,
        "unexpected link command",
    )
    idx = invocation.index("-o") + 1
    binary = Path(invocation[idx])
    out = Path(os.environ["LANTERN_LINK_DIR"])
    replay = out / "replay"
    invocation[idx] = str(replay)
    with tempfile.TemporaryDirectory(dir=out) as d:
        report = Path(d, "sections")
        why = Path(d, "extraction")
        subprocess.run(
            [zig, *invocation, "--Map=" + str(report), "--why-extract=" + str(why)],
            check=True,
        )
        check(digest(binary) == digest(replay), "linker replay differs")
        rows = why.read_text().splitlines()
        check(
            len(rows) == 1 and rows[0].split() == ["reference", "extracted", "symbol"],
            "static archive contribution needs review",
        )
        blocks = report.read_text().splitlines()
        check(
            any("crt1.o:(.text._start_c)" in line for line in blocks)
            and not any(".a(" in line for line in blocks),
            "startup object or archive contributions changed",
        )
    inputs = [
        Path(x)
        for x in invocation
        if re.search(r"\.(?:a|o|so)$", x) and Path(x).is_file()
    ]
    other = [x for x in inputs if not re.fullmatch(r"\d+\.o", x.name)]
    check(
        sorted(x.name for x in other)
        == ["crt1.o", "go.o", "libc.so", "libcompiler_rt.a"],
        "additional final link inputs need review",
    )
    summary = {
        "link_sha256": digest(replay),
        "static_archive_members": [],
        "startup": "crt1.o",
        "inputs": {x.name: digest(x) for x in other},
        "cgo_objects": len(inputs) - len(other),
    }
    (out / "link.json").write_text(json.dumps(summary, sort_keys=True) + "\n")


def finish(arch, binary):
    out = Path(os.environ["LANTERN_LINK_DIR"])
    meta = json.loads(Path("verification/runtime.json").read_bytes())
    summary = json.loads((out / "link.json").read_bytes())
    replay = (out / "replay").read_bytes()
    data = Path(binary).read_bytes()
    check(
        len(replay) == len(data) and sha(replay) == summary["link_sha256"],
        "missing final link evidence",
    )
    machine, interpreter, needed, sections = elf(data)
    check(
        machine == {"arm64": 183, "amd64": 62}[arch]
        and interpreter == "/lib/" + meta[arch]["loader"]
        and needed == ["libc.so"],
        "ELF runtime differs from the verified loader",
    )
    # Go writes its normal post-link metadata. Every other byte, including all
    # executable code, must match the independently replayed external link.
    offset = 0
    fields = []
    for name in sorted(
        (".note.go.buildid", ".go.fipsinfo"), key=lambda k: sections[k][4]
    ):
        section = sections[name]
        pos, n = section[4:6]
        check(
            not section[2] & 4
            and n <= 512
            and pos >= offset
            and data[offset:pos] == replay[offset:pos],
            "unexpected post-link change",
        )
        if data[pos : pos + n] != replay[pos : pos + n]:
            fields.append(name)
        offset = pos + n
    check(data[offset:] == replay[offset:], "unexpected post-link data")
    zig = Path(os.environ["ZIG"]).resolve()
    root = zig.parent / "lib/libc/musl"
    cpu = {"arm64": "aarch64", "amd64": "x86_64"}[arch]
    selected = {
        "crt/crt1.c": digest(root / "crt/crt1.c"),
        "arch/" + cpu + "/crt_arch.h": digest(root / "arch" / cpu / "crt_arch.h"),
    }
    check(
        all(meta["zig"]["startup_sources"].get(k) == v for k, v in selected.items()),
        "startup sources changed",
    )
    check(
        digest(root / "COPYRIGHT") == meta["zig"]["musl_notice_sha256"]
        and digest(zig.parent / "LICENSE") == meta["zig"]["notice_sha256"],
        "toolchain notice drift",
    )
    summary.update(
        arch=arch,
        final_sha256=sha(data),
        interpreter=interpreter,
        needed=needed,
        post_link_metadata=fields,
        startup_sources=selected,
    )
    Path("artifacts", "link-" + arch + ".json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n"
    )
    (out / "replay").unlink()
    print("Verified external link, final ELF, runtime and startup notices:", arch)


if __name__ == "__main__":
    if sys.argv[1] == "cc":
        link()
    elif len(sys.argv) == 4 and sys.argv[1] == "finish":
        finish(sys.argv[2], sys.argv[3])
    else:
        sys.exit("expected cc or finish")
