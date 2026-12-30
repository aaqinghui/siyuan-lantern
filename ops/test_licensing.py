"""Check the exact release identity, packaging boundaries and permission records."""

import copy
import io
import json
from unittest import TestCase
import zipfile

from contract import AUTHOR, REPO, MIT_SHA256, Refuse, sha, canonical, check_zip
from gate import check_authority, approvals
from test_release import RAW, V, ROOT


def repack(transform):
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(RAW)) as source, zipfile.ZipFile(out, "w") as dest:
        for info in source.infolist():
            content = source.read(info)
            dest.writestr(info, transform(info.filename, content))
    return out.getvalue()


class LicenseBoundary(TestCase):
    def test_preserved_mit_and_host_identity(self):
        data = check_zip(RAW, V, sha(RAW))
        m = json.loads(data["plugin.json"])
        notice = (ROOT / "LICENSE").read_bytes()
        self.assertEqual(sha(notice), MIT_SHA256)
        self.assertEqual(m["author"], AUTHOR)
        self.assertEqual(m["url"], "https://github.com/" + REPO)
        self.assertEqual((ROOT / "platform/LICENSE").read_bytes(), notice)
        self.assertEqual(data["README.md"].count(notice), 1)
        self.assertIn(b"Copyright (c) 2026 aaqinghui", notice)
        self.assertIn(b"including without limitation", notice)
        self.assertNotIn(b"NOTICE-go.txt", data["README.md"])

    def test_bad_notice_or_spoofed_metadata_is_rejected_even_if_rehashed(self):
        for field, bad in (
            ("author", "other"),
            ("url", "https://example.invalid/lantern"),
        ):
            with self.subTest(field=field):
                blob = repack(
                    lambda n, b: (
                        canonical({**json.loads(b), field: bad})
                        if n == "plugin.json"
                        else b
                    )
                )
                with self.assertRaises(Refuse):
                    check_zip(blob, V, sha(blob))
        for replacement in (b"", b"MIT without permission text"):
            blob = repack(
                lambda n, b: (
                    b.replace((ROOT / "LICENSE").read_bytes(), replacement)
                    if n == "README.md"
                    else b
                )
            )
            with self.assertRaises(Refuse):
                check_zip(blob, V, sha(blob))

    def test_scopes_are_bound_to_real_statements_and_private_image_channels(self):
        rules = json.loads((ROOT / "review/rights.json").read_bytes())
        files = sha((ROOT / "review/files.json").read_bytes())
        terms = (ROOT / "LICENSE").read_bytes()
        manifest = json.loads((ROOT / "platform/plugin/plugin.json").read_bytes())
        for name in (
            "source",
            "plugin",
            "store",
            "service",
            "image-arm64",
            "image-amd64",
        ):
            check_authority(name, rules, terms)
            approvals(name, rules, files, manifest, terms)
        with self.assertRaises(Refuse):
            check_authority("distribution", rules, terms)
        for f in ("license_sha256", "contributions_sha256"):
            with self.assertRaises(Refuse):
                check_authority("source", {**rules, f: "0" * 64}, terms)
        forged = copy.deepcopy(rules)
        forged["approvals"]["distribution"] = forged["approvals"]["plugin"]
        with self.assertRaises(Refuse):
            check_authority("distribution", forged, terms)
        forged = copy.deepcopy(rules)
        forged["approvals"]["store"]["evidence_sha256"] = "0" * 64
        with self.assertRaises(Refuse):
            check_authority("store", forged, terms)
