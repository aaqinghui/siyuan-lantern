"""Headroom accounting and cold registry pull safeguards."""

from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

import host
from contract import Refuse
from host import Host, MIB, memory_headroom


def rollup(total, anon, private):
    return (
        f"Rss: {total * 1024} kB\nAnonymous: {anon * 1024} kB\n"
        f"Private_Clean: 0 kB\nPrivate_Dirty: {private * 1024} kB\n"
    )


class Headroom(TestCase):
    def test_only_private_anonymous_pages_adjust_the_estimate(self):
        # At most 40 MiB of the private 120 MiB can be relied on after
        # discounting all 80 MiB of non-anonymous pages.
        view = rollup(200, 120, 120)
        self.assertEqual(memory_headroom(375 * MIB, view), (40 * MIB, False))
        self.assertEqual(memory_headroom(376 * MIB, view), (40 * MIB, True))
        self.assertEqual(
            memory_headroom(255 * MIB, rollup(300, 300, 300)), (160 * MIB, False)
        )
        self.assertEqual(
            memory_headroom(256 * MIB, rollup(300, 300, 300)), (160 * MIB, True)
        )
        for v in (
            None,
            "",
            rollup(12, 18, 4),
            rollup(12, 8, 18),
            rollup(250, 0, 200),
            view + view,
        ):
            with self.subTest(v=v):
                self.assertEqual(memory_headroom(415 * MIB, v), (0, False))
                self.assertEqual(memory_headroom(416 * MIB, v), (0, True))

    def test_after_pull_revalidates_both_process_and_memory_before_isolation(self):
        machine = object.__new__(Host)
        machine.registry = "images.example.test/siyuan-lantern-runtime"
        machine.image = Mock()
        machine.rollback_capable = Mock()
        machine.isolate = Mock()
        dirs = []
        for i in range(4):
            p = MagicMock()
            p.resolve.return_value = p
            p.stat.return_value = SimpleNamespace(
                st_uid=10001, st_gid=10001, st_mode=0o700, st_dev=i
            )
            dirs.append(p)
        with (
            patch.multiple(
                host, DATA=dirs[0], GUARD=dirs[1], BACKUPS=dirs[2], ARCHIVE=dirs[3]
            ),
            patch("host.shutil.disk_usage", return_value=SimpleNamespace(free=10**10)),
        ):
            for who, expected in (
                (41, ["check", "pull", "check"]),
                (42, ["check", "pull"]),
            ):
                calls = []
                machine.assert_running = Mock(side_effect=[41, who])

                def memory(pid):
                    calls.append("check")
                    if "pull" in calls:
                        raise Refuse("insufficient memory headroom")

                def local(args):
                    if "pull" in args:
                        calls.append("pull")
                    return b"1"

                with (
                    patch("host.check_memory", side_effect=memory),
                    patch("host.local", side_effect=local),
                    self.assertRaises(Refuse),
                ):
                    machine.preflight("sha256:" + "a" * 64, "sha256:" + "b" * 64)
                self.assertEqual(calls, expected)
                machine.isolate.assert_not_called()

    def test_sealed_gateway_has_no_marker_write_route_and_private_backend_sleeps(self):
        folder = Path(__file__).parent
        text = (folder / "registry.Caddyfile.example").read_text()
        self.assertIn("private-check-v1", text.split("@write {")[0])
        self.assertNotIn("private-check-v1", text.split("@write {")[1])
        self.assertEqual(text.count("keepalive off"), 2)
        self.assertIn("unix//run/lantern-oci-gateway/registry.sock", text)
        self.assertIn(
            "path /v2/siyuan-lantern-runtime/manifests/private-check-v1",
            (folder / "registry-init.caddy").read_text(),
        )
        service = (folder / "lantern-oci.service").read_text()
        backend = (folder / "lantern-oci-store.service").read_text()
        for directive in (
            "JoinsNamespaceOf=lantern-oci-store.service",
            "PrivateNetwork=yes",
            "--exit-idle-time=30s",
        ):
            self.assertIn(directive, service)
        for directive in (
            "StopWhenUnneeded=yes",
            "PrivateNetwork=yes",
            "StateDirectory=lantern-oci",
            "ExecStartPost=",
        ):
            self.assertIn(directive, backend)
