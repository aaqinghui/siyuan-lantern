"""Offline canaries for the critical path and trust boundaries."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

import browser
from contract import Refuse, sha
from github_release import Github
import handoff_watch as watch
from workflow_policy import flat_policy, no_secrets, parse, workflow, READ

ROOT = Path(__file__).resolve().parents[1]


class BrowserCache(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / "lantern-browser.tar"
        self.archive.write_bytes(b"synthetic image")
        self.lock = self.root / "lock"
        self.record = dict(inputs=browser.fingerprint(), archive=sha(self.archive.read_bytes()),
                           image="sha256:" + "f" * 64)
        self.lock.write_text(json.dumps(self.record))
        override = patch.object(browser, "LOCK", self.lock)
        override.start()
        self.addCleanup(override.stop)

    def test_approved_archive_only_and_fail_closed_setup(self):
        with patch("browser.subprocess.run") as run, patch("browser.probe") as probe:
            self.assertEqual(browser.restore(self.archive), self.record["image"])
            probe.assert_called_once_with(self.record["image"], self.record["inputs"])
            self.assertEqual(run.call_args.args[0][:2], ["docker", "load"])
            probe.side_effect = ValueError()
            self.assertEqual(browser.restore(self.archive), "")
            self.assertIn("--with-deps", run.call_args.args[0])
            self.archive.write_bytes(b"changed")
            run.reset_mock()
            self.assertEqual(browser.restore(self.archive), "")
            self.assertEqual(run.call_count, 1)
            self.assertIn("--with-deps", run.call_args.args[0])
            run.side_effect = subprocess.CalledProcessError(1, "install")
            with self.assertRaises(subprocess.CalledProcessError):
                browser.restore(self.archive)

    def test_required_image_never_substitutes_host_install(self):
        with patch("browser.subprocess.run") as run, patch("browser.probe") as probe:
            probe.side_effect = ValueError()
            with self.assertRaises(RuntimeError):
                browser.restore(self.archive, required=True)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][:2], ["docker", "load"])
            self.archive.write_bytes(b"changed")
            run.reset_mock()
            with self.assertRaises(RuntimeError):
                browser.restore(self.archive, required=True)
            run.assert_not_called()

    def test_missing_stale_or_invalid_never_loads(self):
        with patch("browser.subprocess.run") as run:
            self.archive.unlink()
            self.assertEqual(browser.restore(self.archive), "")
            for pin in ({}, dict(self.record, image="latest"), dict(self.record, inputs="0" * 64),
                        dict(self.record, archive="../x")):
                self.lock.write_text(json.dumps(pin))
                self.assertIsNone(browser.selected())
                self.assertEqual(browser.restore(self.archive), "")
            self.assertTrue(all("--with-deps" in c.args[0] for c in run.call_args_list))

    def test_every_input_invalidates(self):
        for name in browser.INPUTS:
            dest = self.root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((ROOT / name).read_bytes())
        self.assertEqual(browser.fingerprint(self.root), self.record["inputs"])
        for name in browser.INPUTS:
            path = self.root / name
            data = path.read_bytes()
            path.write_bytes(data + b" ")
            self.assertNotEqual(browser.fingerprint(self.root), self.record["inputs"])
            path.write_bytes(data)

    def test_test_failure_never_retries_on_host(self):
        (self.root / "lantern-browser.mode").write_text(self.record["image"])
        with patch.dict(os.environ, RUNNER_TEMP=str(self.root)), patch("sys.argv", ["", "browser-e2e"]), \
                patch("browser.docker", return_value=["docker"]), patch("browser.subprocess.call", return_value=32) as call:
            with self.assertRaises(SystemExit) as result:
                browser.main()
            self.assertEqual(result.exception.code, 32)
            call.assert_called_once_with(["docker", "npm", "run", "e2e"], cwd=browser.APP)


class ParallelGates(TestCase):
    def test_each_child_failure_blocks_delivery(self):
        for failed in ("race", "e2e", "backup", "browsers", "vet", "frontend", "modules"):
            script = """
            node() { if [ "$1" = -v ]; then echo v26.13.1; fi
                     if [ "$1" = tools/no-backup.mjs ] && [ "$fault" = backup ]; then return 37; fi; }
            go() { case "$1" in
              env) echo go1.27.4 ;;
              test) if [ "$fault" = race ]; then return 37; fi ;;
              vet) if [ "$fault" = vet ]; then return 37; fi ;;
              mod) if [ "$2" = download ] && [ "$fault" = modules ]; then return 37; fi ;;
            esac; }
            npm() { if [ "${2:-}" = e2e ] && [ "$fault" = e2e ]; then return 37; fi
                    if [ "${2:-}" = check ] && [ "$fault" = frontend ]; then return 37; fi; }
            python3() { if [ "${4:-}" = prepare ] && [ "$fault" = browsers ]; then return 37; fi; }
            RUNNER_OS=offline
            if [ "$fault" = browsers ]; then RUNNER_OS=Linux; RUNNER_TEMP=/tmp; fi
            source ops/check.sh
            """
            result = subprocess.run(["bash", "-c", script], cwd=ROOT, text=True,
                                    env={**os.environ, "fault": failed}, capture_output=True)
            with self.subTest(failed=failed):
                self.assertEqual(result.returncode, 37, result.stderr)
                self.assertNotIn("==> delivery", result.stdout)
                self.assertNotIn("==> operations", result.stdout)

    def test_proof_failure_blocks_promotion_even_if_other_reads_pass(self):
        barrier = Barrier(3, timeout=5)
        checked = []

        def verify(*args):
            name = Path(args[3]).name
            checked.append(name)
            barrier.wait()
            if name == "package.zip":
                raise Refuse("bad proof")

        with patch("github_release.run", side_effect=verify), self.assertRaises(Refuse):
            Github().verify(dict(commit="b" * 40, version="0.6.1"), b"a", b"b", b"c")
        self.assertCountEqual(checked, ["release.json", "package.zip", "draft-assets.json"])

    def test_seed_scope_and_cache_boundaries(self):
        seed = workflow("warm.yml")
        flat_policy(seed, {"seed": (READ, None)})
        no_secrets(seed)
        self.assertEqual(seed["on"], {"workflow_dispatch": ""})
        job = seed["jobs"]["seed"]
        self.assertEqual(job["if"], workflow("collect-053.yml")["jobs"]["archive"]["if"])
        self.assertEqual(job["strategy"], workflow("prepare.yml")["jobs"]["image"]["strategy"])
        action = parse((ROOT / ".github/actions/dependencies/action.yml").read_text())
        no_secrets(action)
        steps = action["runs"]["steps"]
        for step in steps + job["steps"]:
            if step.get("uses", "").startswith("actions/"):
                self.assertRegex(step["uses"], r"^actions/[a-z/-]+@[0-9a-f]{40}$")
        paths = [s for s in steps if "actions/cache@" in s.get("uses", "")]
        self.assertEqual(len(paths), 4)
        reads = [s for s in steps if "actions/cache/restore@" in s.get("uses", "")]
        self.assertEqual([s["with"] for s in reads], [paths[i]["with"] for i in (0, 1, 3)])
        self.assertTrue(all("inputs.role == 'native'" in s["if"] for s in reads))
        self.assertEqual({s["with"]["path"] for s in paths}, {
            "${{ steps.paths.outputs.npm }}", "${{ steps.paths.outputs.modules }}",
            "${{ steps.paths.outputs.build }}", "${{ runner.temp }}/zig-archive"})
        self.assertIn("inputs.role == 'common'", paths[2]["if"])
        self.assertNotIn("restore-keys", json.dumps(action))
        for name in ("prepare.yml", "promote.yml"):
            self.assertNotIn("lantern-browser", json.dumps(workflow(name)))


class HandoffNotice(TestCase):
    def test_only_completed_same_attempt_can_notify(self):
        commit = "c" * 40
        target = ("v0.6.2", commit, 321, 1)
        run = dict(id=321, run_attempt=1, head_sha=commit, head_branch=target[0],
                   event="push", status="waiting", repository=dict(id=1518319622),
                   head_repository=dict(id=1518319622), actor=dict(id=152708106),
                   triggering_actor=dict(id=152708106), workflow_id=474570290,
                   path=".github/workflows/prepare.yml")
        upload = "Run actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"
        steps = ["Build, validate distribution rights and smoke the exact image",
                 "Seal the exact smoke-tested configuration and layers", upload, upload]
        jobs = [dict(name=name, labels=[host], head_sha=commit, run_id=321, run_attempt=1,
                     status="completed", conclusion="success",
                     steps=[dict(name=s, conclusion="success") for s in steps])
                for name, host in {"check": "ubuntu-24.04", **watch.IMAGES}.items()]
        route = "/actions/runs/321"
        endpoints = {route: run, route + "/attempts/1/jobs?per_page=100": dict(jobs=jobs, total_count=3),
                     "/git/ref/tags/v0.6.2": dict(object=dict(type="commit", sha=commit)),
                     route + "/pending_deployments": [dict(environment=dict(name="private-package"))]}
        self.assertTrue(watch.ready(endpoints.__getitem__, *target))
        with patch.dict(jobs[1], conclusion=None, status="in_progress"):
            self.assertFalse(watch.ready(endpoints.__getitem__, *target))
        for row, values in [(jobs[-1], dict(conclusion="failure")), (jobs[1], dict(run_attempt=2)),
                            (jobs[1], dict(steps=[])), (run, dict(head_sha="f" * 40)),
                            (run, dict(workflow_id=1)), (run, dict(event="pull_request")),
                            (run, dict(triggering_actor=dict(id=1)))]:
            with patch.dict(row, values), self.assertRaises(Refuse):
                watch.ready(endpoints.__getitem__, *target)
        with self.assertRaises(Refuse):
            watch.ready({}.__getitem__, "v0.6.1", *target[1:])
