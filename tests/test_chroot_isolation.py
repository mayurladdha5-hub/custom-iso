import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.builder.common_functions import (
    BuildError,
    ChrootMountManager,
    run_command,
    run_isolated_chroot_command,
)


class ChrootIsolationTests(unittest.TestCase):
    def make_chroot(self, root):
        root = Path(root) / "edit-chroot"
        for relative in ("dev/pts", "proc", "sys", "etc"):
            (root / relative).mkdir(parents=True, exist_ok=True)
        (root / "etc/resolv.conf").write_text("nameserver 127.0.0.1\n")
        return root

    def test_commands_run_with_private_device_process_and_sysfs_views(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_chroot(temp)
            with patch(
                "backend.builder.common_functions.run_command"
            ) as run_command:
                run_isolated_chroot_command(
                    root,
                    ["/usr/bin/apt-get", "purge", "demo"],
                    check=False,
                )

            command = run_command.call_args.args[0]
            self.assertEqual(command[0], "bwrap")
            bind_position = command.index("--bind")
            self.assertEqual(
                command[bind_position + 1:bind_position + 3],
                [str(root.resolve()), "/"],
            )
            self.assertIn("--new-session", command)
            self.assertIn("--unshare-pid", command)
            self.assertIn("--unshare-uts", command)
            self.assertIn("--unshare-ipc", command)
            self.assertIn("--unshare-cgroup-try", command)
            self.assertEqual(command[command.index("--proc") + 1], "/proc")
            self.assertEqual(command[command.index("--dev") + 1], "/dev")
            self.assertEqual(command[command.index("--tmpfs") + 1], "/sys")
            self.assertIn("--unshare-net", command)
            self.assertEqual(
                command[-3:],
                ["/usr/bin/apt-get", "purge", "demo"],
            )

    def test_explicit_download_phase_can_share_network(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_chroot(temp)
            with patch(
                "backend.builder.common_functions.run_command"
            ) as run_command:
                run_isolated_chroot_command(
                    root,
                    [
                        "/usr/bin/env",
                        "DEBIAN_FRONTEND=noninteractive",
                        "LC_ALL=C",
                        "/usr/bin/apt-get",
                        "--download-only",
                        "install",
                        "demo",
                    ],
                    share_network=True,
                )

            command = run_command.call_args.args[0]
            self.assertNotIn("--unshare-net", command)

    def test_network_sharing_rejects_package_scripts_and_other_commands(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_chroot(temp)
            with self.assertRaisesRegex(BuildError, "limited to APT"):
                run_isolated_chroot_command(
                    root,
                    ["/usr/bin/env", "DEBIAN_FRONTEND=noninteractive",
                     "/usr/sbin/chpasswd"],
                    share_network=True,
                )

    def test_password_input_is_forwarded_without_a_host_chroot(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_chroot(temp)
            with patch(
                "backend.builder.common_functions.run_command"
            ) as run_command:
                run_isolated_chroot_command(
                    root,
                    ["/usr/sbin/chpasswd"],
                    input_text="truwipe-recovery:secret\n",
                )

            self.assertEqual(
                run_command.call_args.kwargs["input_text"],
                "truwipe-recovery:secret\n",
            )
            self.assertEqual(run_command.call_args.args[0][0], "bwrap")
            self.assertNotIn("chroot", run_command.call_args.args[0])

    def test_run_command_streams_explicit_input(self):
        result = run_command(["/bin/cat"], input_text="safe input\n")
        self.assertEqual(result.stdout, "safe input")

    def test_chroot_command_rejects_host_filesystem_mounts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_chroot(temp)
            with (
                patch(
                    "backend.builder.common_functions.is_mountpoint",
                    side_effect=lambda path: Path(path) == root / "proc",
                ),
                patch("backend.builder.common_functions.run_command") as run_command,
            ):
                with self.assertRaisesRegex(BuildError, "host filesystem mounted"):
                    run_isolated_chroot_command(root, ["/usr/bin/true"])
            run_command.assert_not_called()

    def test_mount_manager_does_not_bind_host_special_filesystems(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_chroot(temp)
            manager = ChrootMountManager(root)
            with (
                patch(
                    "backend.builder.common_functions.is_mountpoint",
                    return_value=False,
                ),
                patch.object(manager, "_prepare_resolv_conf"),
                patch("backend.builder.common_functions.run_command") as run_command,
            ):
                manager.mount()

            run_command.assert_not_called()
            self.assertEqual(manager.mounted_paths, [])

    def test_mount_manager_refuses_preexisting_special_mount(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self.make_chroot(temp)
            manager = ChrootMountManager(root)
            with (
                patch(
                    "backend.builder.common_functions.is_mountpoint",
                    side_effect=lambda path: Path(path) == root / "dev",
                ),
                patch.object(manager, "_prepare_resolv_conf") as prepare_dns,
            ):
                with self.assertRaisesRegex(BuildError, "host filesystems mounted"):
                    manager.mount()
            prepare_dns.assert_not_called()


if __name__ == "__main__":
    unittest.main()
