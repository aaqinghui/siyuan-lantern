"""Offline validation of candidate reuse, independent proof checks and fail-closed gates."""
import copy
import tempfile
import unittest
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch

from contract import ASSETS, Refuse, canonical
import draft_candidate as draft
import deliver_event as event
from workflow_policy import others, workflow


class Candidate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inputs = dict(commit="e"*40, tree="a"*40, run=1, attempt=1, tag="v0.6.2",
                           role="release-draft", node="b"*64, platform="x86_64",
                           lock="c"*64, policy="d"*64)
        self.files = {name: "a"*64 for name in ASSETS}
        self.builder = Mock()

    def guard(self, mode="prepare", when=1, **changes):
        return draft.guard(mode, self.root, {**self.inputs, **changes}, when, self.builder,
                           lambda root: self.files)

    def test_once_and_no_second_upload(self):
        self.assertEqual(self.guard(), self.guard())
        self.builder.assert_called_once()
        self.guard("reserve")
        for mode in ("reserve","prepare"):
            with self.assertRaises(Refuse):
                self.guard(mode)
        self.builder.assert_called_once()

    def test_stale_or_different_inputs_proofs_and_bytes(self):
        with self.assertRaises(FileNotFoundError):
            self.guard("reserve")
        self.guard()
        for name in self.inputs:
            with self.subTest(name=name), self.assertRaises(Refuse):
                self.guard("reserve", **{name: "other"})
        for when in (0, 902):
            with self.assertRaises(Refuse):
                self.guard("reserve", when=when)
        for key in ASSETS:
            with patch.dict(self.files, {key: "f"*64}), self.assertRaises(Refuse):
                self.guard("reserve")
        self.assertFalse((self.root/"upload-intent").exists())
        self.builder.assert_called_once()

    def test_interrupted_build_never_resumes_blindly(self):
        self.builder.side_effect = Refuse("failed check")
        with self.assertRaises(Refuse):
            self.guard()
        with self.assertRaises(FileExistsError):
            self.guard()
        with self.assertRaises(FileNotFoundError):
            self.guard("reserve")
        self.builder.assert_called_once()

    def test_no_draft_without_identity_and_approval(self):
        docs = [workflow(n + ".yml") for n in ("check","prepare","collect-053")]
        for field, value in (("needs","image"),("environment","private-package")):
            changed = copy.deepcopy(docs)
            changed[1]["jobs"]["draft"][field] = value
            with self.assertRaises(Refuse):
                others(*changed)
        steps = docs[1]["jobs"]["draft"]["steps"]
        for step in steps:
            if "draft_candidate" in step.get("run",""):
                with patch.dict(step, {"if":"false"}), self.assertRaises(Refuse):
                    others(*docs)


class Event(unittest.TestCase):
    def test_both_verified_before_write_and_queue_rechecked(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            gh = Mock()
            gh.api.side_effect = lambda path: {"": {"id":event.REPOSITORY_ID},
                "actions/runs/1":{"workflow_id":event.PROMOTE_WORKFLOW_ID},
                "releases/tags/v0.6.1":{"id":2}, "compare/b...c":{"status":"ahead"}}[path]
            barrier = Barrier(2,timeout=4)
            def read(client, rid, **kwargs):
                barrier.wait()
                if rid == 2:
                    self.assertEqual(kwargs["predecessor"],"0.6.1")
                return {"commit":"b" if rid == 2 else "c"}
            with patch.object(event,"ROOT",root), patch.object(event,"context",return_value=(3,"c",1)), \
                 patch.object(event,"Github",return_value=gh), patch.object(event,"collect",side_effect=read), \
                 patch.object(event.packet,"release",return_value=({"commit":"c","previous":"0.6.1"},)), \
                 patch.object(event.packet,"event_for",return_value={"valid":True}), \
                 patch.object(Path,"read_bytes",return_value=canonical({"previous":"0.6.1"})):
                gh.pending.return_value = 4
                with self.assertRaises(Refuse):
                    event.stage()
                self.assertEqual(list(root.iterdir()), [])
                gh.pending.return_value = 3
                event.stage()
            self.assertEqual((root/"dispatch.json").read_bytes(),canonical({"valid":True}))
            self.assertEqual((root/"pair.json").read_bytes(),canonical([{"commit":"b"},{"commit":"c"}]))
