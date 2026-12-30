"""Hermes-side adapter. Install root-owned alongside contract.py, outside the app."""

from __future__ import annotations
from pathlib import Path
import time
import fcntl
import os
import re
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import (
    canonical,
    PLUGIN,
    REPO,
    SHA,
    MAX_ZIP,
    Refuse,
    check_zip,
    parse_json,
    require,
    sha,
    version,
)

CONFIG = Path("/etc/lantern-market/catalog.json")
PUBLISHER = "/opt/data/scripts/market-publish.sh"


HISTORY = Path("/opt/data/lantern-observations")


class Observations:
    """Hermes persists sightings before a response can be lost in transit.

    Scope the file to the repository and package version. A different receipt
    for that same version is a conflict, not permission to create it again.
    """

    def __init__(self, root, meta):
        receipt = meta.get("receipt_sha256")
        rid = meta.get("release_id")
        require(
            isinstance(receipt, str)
            and re.fullmatch(SHA, receipt)
            and type(rid) is int
            and rid > 0,
            "release identity missing",
        )
        require(
            root.resolve() == root
            and root.is_dir()
            and root.stat().st_uid == os.geteuid()
            and not root.stat().st_mode & 0o077,
            "unsafe market observation directory",
        )
        subject = {name: meta[name] for name in ("repository", "plugin", "version")}
        self.path = root / (sha(canonical(subject)) + ".json")
        self.data = canonical(
            {
                **subject,
                "receipt": receipt,
                "release": rid,
                "sha256": meta["sha256"],
                "commit": meta["commit"],
            }
        )

    def seen(self):
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return False
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and not info.st_mode & 0o077
            and self.path.read_bytes() == self.data,
            "conflicting or incomplete observation",
        )
        return True

    def remember(self):
        if self.seen():
            return
        # O_EXCL makes an interrupted marker fail closed on the next process.
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(self.data)
            f.flush()
            os.fsync(f.fileno())
        fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise Refuse("redirect refused")


class CatalogRows(list):
    """The verified current entries plus the complete validated target history."""

    def __init__(self):
        super().__init__()
        self.history = ()


class Hermes:
    def __init__(self, config):
        self.config = config
        self.base = config["origin"]
        u = urlsplit(self.base)
        require(
            u.scheme == "https"
            and u.hostname
            and not u.username
            and not u.password
            and not u.path
            and not u.query
            and not u.fragment,
            "market requires an HTTPS origin",
        )
        self.auth_file = Path(config["read_credential"])
        self.opener = build_opener(ProxyHandler({}), RejectRedirect())

    def request(self, path, limit, method="GET", body=None):
        dest = urljoin(self.base + "/", path)
        u = urlsplit(dest)
        require(
            u.scheme == "https"
            and u.netloc == urlsplit(self.base).netloc
            and not u.fragment
            and not u.username
            and not u.password
            and not u.query
            and u.path.startswith("/")
            and ".." not in u.path,
            "untrusted asset origin",
        )
        info = self.auth_file.lstat()
        require(
            stat.S_ISREG(info.st_mode)
            and not info.st_mode & 0o077
            and info.st_uid in (0, os.geteuid()),
            "unsafe read credential permissions",
        )
        token = self.auth_file.read_text().strip()
        require(
            token and "\n" not in token and "\r" not in token, "read credential missing"
        )
        headers = {
            "Authorization": "Bearer " + token,
            "Accept": "application/json, application/zip",
            "Cache-Control": "no-cache",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = Request(dest, method=method, headers=headers, data=body)
        with self.opener.open(req, timeout=15) as result:
            require(result.status == 200, "market read failed")
            raw = result.read(limit + 1)
            require(len(raw) <= limit, "market response too large")
            require(
                not result.headers.get("Link")
                and not result.headers.get("Content-Range"),
                "unexpected paginated response",
            )
            return raw

    def first_listing(self, v, digest):
        # unavailable can mean permission loss, deletion, or no active version.
        # Only a separate, short-lived operator check can authorize the first upload.
        decision = self.config.get("first_listing")
        return (
            isinstance(decision, dict)
            and set(decision) == {"version", "sha256", "checked_at", "evidence_sha256"}
            and decision["version"] == v
            and decision["sha256"] == digest
            and type(decision["checked_at"]) is int
            and 0 <= time.time() - decision["checked_at"] <= 600
            and bool(re.fullmatch(SHA, decision["evidence_sha256"]))
        )

    def rows(self, route, previous=None):
        require(route in ("catalog", "updates"), "invalid market read")
        updates = route == "updates"
        if updates:
            version(previous)
        body = (
            canonical({"installed": [{"name": PLUGIN, "version": previous}]})
            if updates
            else None
        )
        data = parse_json(
            self.request(
                "/api/v1/" + route, 4 << 20, "POST" if updates else "GET", body
            )
        )
        key = "results" if updates else "plugins"
        # The verified service contract returns a complete unpaginated collection.
        # Never infer absence from a partial page or a changed response envelope.
        require(
            isinstance(data, dict)
            and set(data) == {key}
            and isinstance(data[key], list),
            "unknown or paginated response",
        )
        records = data[key]
        require(not updates or len(records) == 1, "exactly one update result required")
        names = set()
        rows = CatalogRows()

        def release(row):
            ver, digest = row["version"], row["sha256"]
            version(ver)
            require(
                re.fullmatch(SHA, digest)
                and type(row["size"]) is int
                and 0 < row["size"] <= MAX_ZIP,
                "invalid market version",
            )
            return ver, digest, row["size"]

        for item in records:
            name = item["name"]
            require(
                isinstance(name, str)
                and name
                and name == name.strip()
                and name.casefold() not in names,
                "duplicate market entry",
            )
            names.add(name.casefold())
            require(
                name.casefold() != PLUGIN or name == PLUGIN, "ambiguous plugin identity"
            )
            if updates:
                require(
                    name == PLUGIN and item.get("installed") == previous,
                    "wrong update subject",
                )
            if name != PLUGIN:
                continue
            if updates and item.get("status") == "unavailable":
                require(not item.get("latest"), "conflicting unavailable result")
                return []
            if updates:
                require(
                    item.get("status") in ("current", "update"),
                    "delisted or unknown update",
                )
            latest = release(item["latest"])
            v, digest, size = latest
            if updates:
                require(
                    item["status"]
                    == ("update" if version(v) > version(previous) else "current"),
                    "inconsistent update result",
                )
            else:
                versions = [release(x) for x in item["versions"]]
                require(
                    len(versions) == len({x[0] for x in versions})
                    and versions
                    and versions[0] == latest
                    and sorted(versions, key=lambda x: version(x[0]), reverse=True)
                    == versions,
                    "ambiguous version history",
                )
                rows.history = tuple(versions)
            rows.append(
                (
                    v,
                    digest,
                    "/api/v1/plugins/" + PLUGIN + "/versions/" + v + "/download",
                    size,
                )
            )
        return rows

    def upload(self, raw):
        with tempfile.TemporaryDirectory(prefix="lantern-release-") as d:
            p = Path(d, "package.zip")
            p.write_bytes(raw)
            p.chmod(0o400)
            # This fixed helper handles the existing session + CSRF multipart contract.
            env = {k: os.environ[k] for k in ("HOME", "LANG", "TZ") if k in os.environ}
            env.update(PATH="/usr/local/bin:/usr/bin:/bin", REPO=REPO)
            return subprocess.run(
                ["/bin/bash", PUBLISHER, "--zip", str(p)],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=120,
            ).returncode


def publish(client, meta, raw, mode, observations=None):
    require(
        mode in ("preflight", "publish", "verify", "confirm-withdrawal"),
        "invalid store operation",
    )
    v = meta["version"]
    base = meta.get("store_previous")
    overridden = "store_previous" in meta
    if base is not None:
        require(
            isinstance(base, dict)
            and set(base) == {"version", "sha256"}
            and re.fullmatch(SHA, base["sha256"]),
            "bad store predecessor",
        )
    older = base["version"] if base else meta["previous"]
    forbidden = meta.get("withdrawn_versions", [])
    require(
        isinstance(forbidden, list)
        and len(forbidden) == len(set(forbidden))
        and all(version(old) < version(v) for old in forbidden),
        "invalid withdrawal history",
    )
    require(not base or older not in forbidden, "withdrawn store predecessor")
    require(
        meta["repository"] == REPO
        and meta["plugin"] == PLUGIN
        and version(older) < version(v),
        "wrong store target",
    )
    if mode == "confirm-withdrawal":
        require(
            overridden and not raw and observations is not None,
            "withdrawal requires a reviewed predecessor and durable history",
        )
    else:
        check_zip(raw, v, meta["sha256"])

    def observed():
        return observations is not None and observations.seen()

    def read(which, installed=None):
        items = client.rows(which, installed)
        history = getattr(items, "history", ())
        # Record even a historical sighting before querying the second endpoint.
        # A higher latest version or a later catalog rollback cannot erase it.
        visible = [*items, *history]
        if observations is not None and any(item[0] == v for item in visible):
            observations.remember()
        if base:
            require(
                all(item[1] == base["sha256"] for item in visible if item[0] == older),
                "verified predecessor bytes changed",
            )
        require(
            not any(item[0] in forbidden for item in visible),
            "withdrawn version reappeared",
        )
        return items

    if mode == "confirm-withdrawal":
        # This path can only read catalog/updates and make the no-write marker durable.
        # No package bytes, remote command, or permission to upload are supplied.
        rows = read("catalog")
        updates = read("updates", older)
        require(len(rows) <= 1 and len(updates) <= 1, "ambiguous withdrawal")
        if base is None:
            require(not rows and not updates, "empty market not confirmed")
        else:
            require(
                rows
                and updates
                and rows[0][:2] == updates[0][:2] == (older, base["sha256"])
                and rows[0][3:] == updates[0][3:],
                "withdrawal predecessor mismatch",
            )
        require(
            all(item[0] != v for item in getattr(rows, "history", ())),
            "withdrawn version remains in history",
        )
        observations.remember()
        return "withdrawn"

    def inspect():
        for attempt in range(2):
            rows = read("catalog")
            updates = read("updates", older)
            require(len(rows) <= 1 and len(updates) <= 1, "ambiguous store visibility")
            for item in rows + updates:
                require(version(item[0]) <= version(v), "newer store release")
                if item[0] == v:
                    require(
                        item[1] == meta["sha256"]
                        and (len(item) == 3 or item[3] == len(raw)),
                        "same version with different bytes",
                    )
            if attempt:
                require(
                    rows and updates and rows[0][0] == v and updates[0][0] == v,
                    "visible version disappeared",
                )
            if not rows and not updates:
                require(
                    mode != "verify" and not observed() and overridden and base is None,
                    "previously visible entry missing",
                )
                require(
                    client.first_listing(v, meta["sha256"]),
                    "absence or access loss needs an independent first-listing check",
                )
                return False
            if not rows or not updates:
                if attempt == 0 and (rows or updates)[0][0] == v:
                    continue
                raise Refuse("catalog and updates disagree")
            require(
                rows[0][:2] == updates[0][:2] and rows[0][3:] == updates[0][3:],
                "catalog and updates disagree",
            )
            if rows[0][0] != v:
                require(
                    mode != "verify" and not observed(), "visible version regressed"
                )
                require(
                    base and rows[0][:2] == (older, base["sha256"]),
                    "missing or changed store predecessor",
                )
                payload = client.request(rows[0][2], MAX_ZIP)
                require(
                    sha(payload) == base["sha256"]
                    and (len(rows[0]) == 3 or len(payload) == rows[0][3]),
                    "store predecessor download mismatch",
                )
                return False
            download = rows[0][2]
            require(
                isinstance(download, str)
                and download
                and sha(client.request(download, MAX_ZIP)) == meta["sha256"],
                "published bytes mismatch",
            )
            return True
        raise Refuse("inconsistent store visibility")

    if observed():
        mode = "verify"
    if inspect():
        return "verified"
    if mode == "preflight":
        return "absent"
    require(mode == "publish" and not observed(), "removed or missing catalog entry")
    try:
        client.upload(raw)
    except (subprocess.TimeoutExpired, OSError):
        pass
    # Even a successful helper exit needs independent readback. Never retry a POST here.
    require(inspect(), "upload outcome unclear")
    return "verified"


def main():
    os.umask(0o077)
    header = sys.stdin.buffer.readline(8193)
    require(len(header) <= 8192 and header.endswith(b"\n"), "invalid request")
    spec = parse_json(header)
    data = sys.stdin.buffer.read(MAX_ZIP + 1)
    require(len(data) <= MAX_ZIP, "too large")
    # Persistent only on the trusted Hermes data volume, never in the ZIP or Git.
    HISTORY.mkdir(mode=0o700, exist_ok=True)
    journal = Observations(HISTORY, spec["meta"])
    with (HISTORY / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(
            publish(
                Hermes(parse_json(CONFIG.read_bytes())),
                spec["meta"],
                data,
                spec["mode"],
                journal,
            )
        )


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("Market operation not verified")
