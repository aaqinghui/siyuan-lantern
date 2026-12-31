"""Synthetic Actions responses only. No runner, credentials or network required."""

from datetime import datetime, timedelta, timezone
import json
import subprocess
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from ci import CHECK_ID, HOSTS, MAIN, OWNER_ID, PR, check_approved_run, matching_pr
from ci import PREVIOUS_053, RUN_053, TREE_053, evidence
from contract import ASSETS, REPO, REPOSITORY_ID, Refuse, canonical
from deliver_event import collect
from workflow_policy import workflow

BASE, HEAD, MERGE = ("b" * 40, "c" * 40, "a" * 40)


def fixture(commit=MERGE, *, pr=False, reuse=True):
    run = dict(
        id=44, run_number=7, run_attempt=1, check_suite_id=48,
        workflow_id=CHECK_ID, path=".github/workflows/check.yml",
        event="pull_request" if pr else "push", head_sha=commit,
        head_branch="feature" if pr else "main", display_title="CI main " + BASE,
        repository={"id": REPOSITORY_ID}, head_repository={"id": REPOSITORY_ID},
        actor={"id": OWNER_ID}, triggering_actor={"id": OWNER_ID},
        created_at=datetime.now(timezone.utc).isoformat(),
        status="completed", conclusion="success",
    )
    jobs = []

    def add(name, host, step):
        number = len(jobs) + 10
        jobs.append(dict(
            name=name, id=number, labels=[host], run_id=44, run_attempt=1,
            head_sha=commit, status="completed", conclusion="success",
            check_run_url=f"https://api.github.com/repos/{REPO}/check-runs/{number}",
            html_url=f"https://github.com/{REPO}/actions/runs/44/job/{number}",
            steps=[{"name": step, "conclusion": "success"}],
        ))

    for arch, host in HOSTS.items():
        add(f"verify ({arch}, {host})", host, "Require verified tree")
    if not pr:
        add("evidence", HOSTS["amd64"], "Verify merge parents and reviewed PR")
        jobs[-1]["steps"].append(dict(
            name="Record same tree", conclusion="success" if reuse else "skipped"
        ))
    if pr or not reuse:
        add("test common", HOSTS["amd64"], "Common suite")
        if pr:
            jobs[-1]["steps"].append(dict(name="Confirm tested PR tree", conclusion="success"))
        for arch, host in HOSTS.items():
            add("test " + arch, host, "Native image and smoke")
        for job in jobs:
            if job["name"].startswith("test "):
                job["steps"].append(dict(name="Verify checkout and execution inputs", conclusion="success"))
    return {
        (PR if pr else MAIN) + commit: {"total_count": 1, "workflow_runs": [run]},
        "/actions/runs/44/jobs": {"total_count": len(jobs), "jobs": jobs},
    }


class PredecessorTests(TestCase):
    def setUp(self):
        self.data = fixture(PREVIOUS_053)
        self.run_row = self.data[MAIN + PREVIOUS_053]["workflow_runs"][0]
        self.run_row["head_commit"] = {"id": PREVIOUS_053, "tree_id": TREE_053}
        self.run_row["id"] = RUN_053
        listing = self.data.pop("/actions/runs/44/jobs")
        self.data[f"/actions/runs/{RUN_053}/jobs"] = listing
        self.jobs = listing["jobs"]
        self.jobs.pop()  # No evidence job before the change.
        listing["total_count"] = 2
        for job, arch in zip(self.jobs, HOSTS):
            job["run_id"] = RUN_053
            job["steps"] = [
                dict(name="Run bash ops/check.sh", conclusion="success"),
                dict(name=f'Run bash ops/native.sh "{arch}"', conclusion="success"),
            ]

    def collect_release(self, data, commit, version, previous=None):
        gh = Mock()
        remote = dict(id=1, tag_name="v" + version, published_at="", assets=[],
                      draft=False, prerelease=False, immutable=True)
        gh.api.side_effect = lambda path: remote if path == "releases/1" else data["/" + path]
        receipt = canonical({"assets": {name: {"id": 1} for name in ASSETS}})
        bundle = (dict(version=version, commit=commit), b"manifest", b"zip", receipt)
        gh.snapshot.return_value = bundle, {name: b"asset" for name in ASSETS}
        gh.receipt_count.return_value = 2
        with (patch("deliver_event.run", return_value=b"asset"),
              patch("deliver_event.proofs", return_value="proof"),
              patch("deliver_event.packet.release", return_value=bundle)):
            row = collect(gh, 1, predecessor=previous)
        gh.verify.assert_called_once_with(*bundle)
        self.assertEqual(row["commit"], commit)

    def test_only_signed_direct_previous_053_uses_old_jobs(self):
        self.collect_release(fixture(), MERGE, "0.6.1")
        self.collect_release(self.data, PREVIOUS_053, "0.5.3", "0.5.3")
        self.collect_release(fixture(), MERGE, "0.6.1", "0.6.1")
        self.assertFalse(check_approved_run(self.data.__getitem__, PREVIOUS_053))
        for version, previous in (("0.5.3", None), ("0.6.1", "0.5.3"), ("0.6.0", "0.6.0"), ("0.6.1", "0.6.1")):
            with self.assertRaises(Refuse):
                self.collect_release(self.data, PREVIOUS_053, version, previous)
        with self.assertRaises(Refuse):
            self.collect_release(fixture(), MERGE, "0.5.3", "0.5.3")

    def test_predecessor_rejects_wrong_tree_attempt_and_changed_legacy_checks(self):
        for obj, change in (
            (self.run_row["head_commit"], {"tree_id": HEAD}),
            (self.run_row, {"workflow_id": 1}), (self.run_row, {"event": "pull_request"}),
            (self.jobs[0], {"run_attempt": 2}), (self.jobs[1], {"labels": ["self-hosted"]}),
            (self.jobs[0]["steps"][0], {"conclusion": "skipped"}),
            (self.jobs[1]["steps"][1], {"name": 'Run bash ops/native.sh "amd64"'}),
            (self.jobs[0], {"steps": self.jobs[0]["steps"][::-1]}),
            (self.jobs[1], {"steps": self.jobs[1]["steps"] * 2}),
        ):
            with patch.dict(obj, change), self.assertRaises(Refuse):
                evidence(self.data.__getitem__, PREVIOUS_053, predecessor="0.5.3")


class CI(TestCase):
    def setUp(self):
        self.data = fixture(HEAD, pr=True)
        self.run_row = self.data[PR + HEAD]["workflow_runs"][0]
        self.jobs = self.data["/actions/runs/44/jobs"]["jobs"]

    def match(self, tree="tree", ancestor=BASE):
        with patch("ci.git", side_effect=[MERGE, BASE + " " + HEAD, ancestor, "tree", tree]):
            return matching_pr(self.data.__getitem__, MERGE)

    def test_merge_requires_same_tree_and_current_base(self):
        self.assertTrue(self.match())
        self.assertFalse(self.match(tree="changed"))
        self.assertFalse(self.match(ancestor="unrelated"))
        with patch("ci.git", side_effect=[MERGE, HEAD]):
            self.assertFalse(matching_pr(self.data.__getitem__, MERGE))

    def test_stale_cancelled_fork_wrong_identity_and_skipped_steps(self):
        old = datetime.now(timezone.utc) - timedelta(days=8)
        for field, value in (
            ("created_at", old.isoformat()), ("display_title", "CI main " + HEAD),
            ("head_repository", {"id": 2}), ("repository", {"id": 2}),
            ("actor", {"id": 1}), ("triggering_actor", {"id": 1}),
            ("workflow_id", 42), ("path", "other.yml"), ("event", "push"),
            ("head_sha", MERGE), ("conclusion", "cancelled"), ("status", "queued"),
        ):
            with self.subTest(field=field), patch.dict(self.run_row, {field: value}):
                with self.assertRaises(Refuse):
                    self.match()
        common = next(j for j in self.jobs if j["name"] == "test common")
        for step in common["steps"][1:]:
            with patch.dict(step, conclusion="skipped"), self.assertRaises(Refuse):
                self.match()
        for job in self.jobs:
            for target, values in (
                (job, {"labels": ["self-hosted"]}), (job, {"run_id": 99}),
                (job, {"head_sha": MERGE}), (job, {"conclusion": "cancelled"}),
                (job["steps"][0], {"conclusion": "skipped"}),
            ):
                with patch.dict(target, values), self.assertRaises(Refuse):
                    self.match()

    def test_latest_attempt_and_latest_run_only(self):
        self.run_row["run_attempt"] = 2
        with self.assertRaises(Refuse):
            self.match()
        for job in self.jobs:
            job["run_attempt"] = 2
        self.assertTrue(self.match())
        runs = self.data[PR + HEAD]
        runs["total_count"] = 2
        with self.assertRaises(Refuse):
            self.match()
        runs["workflow_runs"].append(dict(self.run_row, run_number=8, conclusion="failure"))
        with self.assertRaises(Refuse):
            self.match()

    def test_main_binds_exact_push_for_both_paths(self):
        for reuse in (False, True):
            data = fixture(reuse=reuse)
            self.assertTrue(check_approved_run(data.__getitem__, MERGE))
            run = data[MAIN + MERGE]["workflow_runs"][0]
            for key, value in (("head_sha", HEAD), ("head_branch", "other"),
                               ("workflow_id", 1), ("event", "pull_request")):
                with patch.dict(run, {key: value}):
                    self.assertFalse(check_approved_run(data.__getitem__, MERGE))
            data["/actions/runs/44/jobs"]["jobs"].pop()
            self.assertFalse(check_approved_run(data.__getitem__, MERGE))

    def test_failed_parallel_build_preserves_stage_and_exit_status(self):
        # Source the actual driver with offline shell doubles. No install or build.
        result = subprocess.run(
            ["bash", "-c", """
            node() { echo v26.13.1; }
            go() { if [ "$1" = env ]; then echo go1.27.4; fi; }
            python3() { :; }
            npm() { if [ "${2:-}" = build:server ]; then return 27; fi; }
            RUNNER_OS=offline
            source ops/check.sh
            """],
            cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 27)
        self.assertIn("FAILED: server (27)", result.stderr)
        self.assertNotIn("==> inventory", result.stdout)

    def test_single_suite_parallel_matrix_and_no_cross_run_binaries(self):
        check, prepare, promote = (workflow(s + ".yml") for s in ("check", "prepare", "promote"))
        test = check["jobs"]["test"]
        self.assertEqual([r["kind"] for r in test["strategy"]["matrix"]["include"]],
                         ["common", "amd64", "arm64"])
        self.assertEqual([s["if"] for s in test["steps"] if "ops/check.sh" in s.get("run", "")],
                         ["matrix.kind == 'common'"])
        self.assertEqual(check["concurrency"]["cancel-in-progress"],
                         "${{ github.event_name == 'pull_request' }}")
        for doc in (prepare, promote):
            self.assertEqual(doc["concurrency"]["cancel-in-progress"], "false")
            for key in ("ops/check.sh", "npm run check", "run-id", "pull_request_target"):
                self.assertNotIn(key, json.dumps(doc))
        self.assertNotIn("upload-artifact", json.dumps(check))
        self.assertIn("ops/ci.py main", json.dumps(prepare["jobs"]["check"]))
        self.assertEqual(prepare["jobs"]["image"]["needs"], "check")
        root = Path(__file__).resolve().parents[1]
        native = (root / "ops/native.sh").read_text()
        meta = json.loads((root / "platform/verification/runtime.json").read_text())
        for cpu in ("aarch64", "x86_64"):
            self.assertIn(meta["zig"]["sha256"][cpu + "-linux"], native)
        self.assertLess(native.index("sha256sum -c --status"), native.index("tar -xf"))
        self.assertLess(native.index("sha256sum -c -\n"), native.index("tar -xf"))
