import shutil
import subprocess
import tempfile
import unittest
import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.builder.chroot_debloat import ChrootDebloatBuilder
from backend.builder.common_functions import BuildError
from backend.builder.debloat_workspace import (
    DEBLOAT_FAILED_MARKER,
    DEBLOAT_VERIFIED_MARKER,
    SNAPSHOT_COMPLETE_MARKER,
    SNAPSHOT_DIRECTORY,
    POST_INVENTORY,
    TRANSACTION_EVIDENCE,
    create_recoverable_snapshot,
    preflight_snapshot_space,
    restore_disposable_root,
    validate_new_disposable_workspace,
    verify_debloat_workspace,
)
from backend.iso_builder import IsoBuilder


class DebloatWorkspaceSafetyTests(unittest.TestCase):
    def test_requires_fresh_uuid_workspace_under_dedicated_root(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "builds"
            root.mkdir()
            workspace = root / ("bootfix-" + "a" * 32)
            self.assertEqual(
                validate_new_disposable_workspace(workspace, root), workspace
            )
            workspace.mkdir()
            with self.assertRaisesRegex(BuildError, "new disposable workspace"):
                validate_new_disposable_workspace(workspace, root)
            with self.assertRaisesRegex(BuildError, "dedicated per-build"):
                validate_new_disposable_workspace(root / "baseline", root)

    def test_snapshot_copies_root_and_verifies_no_difference(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "edit-chroot"
            source.mkdir()
            (source / "var/lib/dpkg").mkdir(parents=True)
            (source / "var/lib/dpkg/status").write_text("Package: demo\n")
            (source / "usr").mkdir()
            (source / "usr/bin").symlink_to("/bin")
            snapshot = root / SNAPSHOT_DIRECTORY
            commands = []

            def mocked_runner(command):
                commands.append(command)
                if command[0] == "du":
                    return subprocess.CompletedProcess(
                        command, 0, stdout="4096\t" + str(source) + "\n", stderr=None
                    )
                if "-aHAX" in command:
                    shutil.copytree(source, snapshot, symlinks=True, dirs_exist_ok=True)
                return subprocess.CompletedProcess(command, 0, stdout="", stderr=None)

            create_recoverable_snapshot(source, snapshot, mocked_runner)
            self.assertEqual(
                (snapshot / "var/lib/dpkg/status").read_text(), "Package: demo\n"
            )
            self.assertTrue((snapshot / "usr/bin").is_symlink())
            copy_command = next(command for command in commands if "-aHAX" in command)
            verify_command = next(command for command in commands if "-aHAXnci" in command)
            self.assertIn("--numeric-ids", copy_command)
            self.assertIn("--delete", verify_command)

    def test_snapshot_verification_mismatch_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            source.mkdir()
            snapshot = root / "snapshot"
            def runner(command):
                if command[0] == "du":
                    return subprocess.CompletedProcess(
                        command, 0, stdout="4096\t" + str(source) + "\n", stderr=None
                    )
                if "-aHAXnci" in command:
                    return subprocess.CompletedProcess(
                        command, 0, stdout=">f+++++++++ changed\n", stderr=None
                    )
                return subprocess.CompletedProcess(command, 0, stdout="", stderr=None)

            with self.assertRaisesRegex(BuildError, "did not verify"):
                create_recoverable_snapshot(source, snapshot, runner)

    def test_snapshot_preflight_rejects_insufficient_disk_space(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            source.mkdir()
            runner = Mock(
                return_value=subprocess.CompletedProcess(
                    [], 0, stdout="1000000000\t/source\n", stderr=None
                )
            )
            with patch(
                "backend.builder.debloat_workspace.shutil.disk_usage",
                return_value=SimpleNamespace(free=100),
            ):
                with self.assertRaisesRegex(BuildError, "Insufficient disk space"):
                    preflight_snapshot_space(source, root, runner)
            runner.assert_called_once()

    def test_interrupted_snapshot_is_failed_and_has_no_complete_marker(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = root / "workspace"
            chroot = workspace / "edit-chroot"
            chroot.mkdir(parents=True)
            config = Mock()
            config.workspace = workspace
            config.chroot_dir = chroot
            builder = ChrootDebloatBuilder(config)

            def interrupted(command, **_kwargs):
                if command[0] == "du":
                    return subprocess.CompletedProcess(
                        command, 0, stdout="4096\t" + str(chroot) + "\n", stderr=None
                    )
                if "-aHAX" in command:
                    Path(command[-1], "partial-copy").write_text("incomplete")
                    raise BuildError("simulated interrupted rsync")
                return subprocess.CompletedProcess(command, 0, stdout="", stderr=None)

            with (
                patch("backend.builder.chroot_debloat.is_mountpoint", return_value=False),
                patch("backend.builder.chroot_debloat.run_command", side_effect=interrupted),
                patch(
                    "backend.builder.debloat_workspace.shutil.disk_usage",
                    return_value=SimpleNamespace(free=4 * 1024**3),
                ),
            ):
                with self.assertRaisesRegex(BuildError, "simulated interrupted rsync"):
                    builder.create_workspace_snapshot()

            self.assertTrue((workspace / DEBLOAT_FAILED_MARKER).is_file())
            self.assertFalse((workspace / SNAPSHOT_COMPLETE_MARKER).exists())
            with self.assertRaisesRegex(BuildError, "failed or incomplete"):
                verify_debloat_workspace(workspace, aggressive_debloat=True)

    def test_failed_restore_command_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            snapshot = workspace / SNAPSHOT_DIRECTORY
            destination = workspace / "edit-chroot"
            snapshot.mkdir()
            destination.mkdir()
            (workspace / SNAPSHOT_COMPLETE_MARKER).write_text("complete\n")
            runner = Mock(
                return_value=subprocess.CompletedProcess(
                    [], 1, stdout="rsync failed\n", stderr=None
                )
            )
            with self.assertRaisesRegex(BuildError, "Could not restore"):
                restore_disposable_root(snapshot, destination, runner)

    def test_failed_workspace_root_can_be_restored_from_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            snapshot = workspace / SNAPSHOT_DIRECTORY
            destination = workspace / "edit-chroot"
            snapshot.mkdir()
            destination.mkdir()
            (workspace / SNAPSHOT_COMPLETE_MARKER).write_text("complete\n")
            (snapshot / "etc").mkdir()
            (snapshot / "etc/os-release").write_text("Ubuntu\n")
            (destination / "etc").mkdir()
            (destination / "etc/os-release").write_text("Changed\n")
            calls = []

            def mocked_runner(command):
                calls.append(command)
                if len(calls) == 1:
                    shutil.copytree(snapshot, destination, dirs_exist_ok=True)
                return subprocess.CompletedProcess(
                    command, 0, stdout="", stderr=None
                )

            restore_disposable_root(snapshot, destination, mocked_runner)
            self.assertEqual(
                (destination / "etc/os-release").read_text(), "Ubuntu\n"
            )
            self.assertIn("--delete", calls[0])
            self.assertIn("-aHAXnci", calls[1])

    def test_phase_five_rejects_failed_or_unverified_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            with self.assertRaisesRegex(BuildError, "missing its verified snapshot"):
                verify_debloat_workspace(workspace, aggressive_debloat=True)

            snapshot = workspace / SNAPSHOT_DIRECTORY
            (snapshot / "var/lib/dpkg").mkdir(parents=True)
            (snapshot / "var/lib/dpkg/status").write_text("Package: demo\n")
            (workspace / SNAPSHOT_COMPLETE_MARKER).write_text("complete\n")
            (workspace / DEBLOAT_VERIFIED_MARKER).write_text("verified\n")
            (workspace / "debloat-preflight-packages.txt").write_text("demo\n")
            (workspace / DEBLOAT_FAILED_MARKER).write_text("failed\n")
            with self.assertRaisesRegex(BuildError, "failed or incomplete"):
                verify_debloat_workspace(workspace, aggressive_debloat=True)

    def test_iso_builder_never_starts_packager_for_failed_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            (workspace / DEBLOAT_FAILED_MARKER).write_text("failed\n")
            config = Mock()
            config.workspace = workspace
            config.aggressive_debloat = False
            config.output_iso = workspace / "output.iso"
            builder = IsoBuilder(config)
            with (
                patch.object(builder, "verify_chroot_unmounted"),
                patch("backend.iso_builder.RecompressIsoBuilder") as packager,
            ):
                with self.assertRaisesRegex(BuildError, "failed or incomplete"):
                    builder.run_phase5()
            packager.assert_not_called()

    def test_phase_five_accepts_only_hash_verified_transaction_records(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            snapshot = workspace / SNAPSHOT_DIRECTORY
            (snapshot / "var/lib/dpkg").mkdir(parents=True)
            (snapshot / "var/lib/dpkg/status").write_text("Package: original\n")
            pre_inventory = workspace / "debloat-preflight-packages.txt"
            pre_inventory.write_text("demo\t1.0\tamd64\n")
            (workspace / SNAPSHOT_COMPLETE_MARKER).write_text(
                "package_inventory_sha256="
                + hashlib.sha256(pre_inventory.read_bytes()).hexdigest()
                + "\n"
            )
            transaction = workspace / TRANSACTION_EVIDENCE
            transaction.write_text('{"observed_removals":[]}\n')
            post_inventory = workspace / POST_INVENTORY
            post_inventory.write_text('{"demo":{"architecture":"amd64","version":"1.0"}}\n')
            (workspace / DEBLOAT_VERIFIED_MARKER).write_text(
                "transaction_evidence_sha256="
                + hashlib.sha256(transaction.read_bytes()).hexdigest()
                + "\npost_inventory_sha256="
                + hashlib.sha256(post_inventory.read_bytes()).hexdigest()
                + "\n"
            )
            self.assertTrue(verify_debloat_workspace(workspace, True))
            transaction.write_text('{"observed_removals":["unexpected"]}\n')
            with self.assertRaisesRegex(BuildError, "hashes are invalid"):
                verify_debloat_workspace(workspace, True)

    def test_phase_five_rechecks_current_package_versions_and_architectures(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            config = Mock()
            config.workspace = workspace
            config.chroot_dir = workspace / "edit-chroot"
            config.output_iso = workspace / "output.iso"
            config.aggressive_debloat = True
            builder = IsoBuilder(config)
            inventory = {"demo:amd64": {"version": "1.0", "architecture": "amd64"}}
            path = workspace / POST_INVENTORY
            path.write_text('{"demo:amd64":{"version":"1.0","architecture":"amd64"}}')
            with patch(
                "backend.builder.chroot_debloat.ChrootDebloatBuilder.get_installed_safety_metadata",
                return_value=inventory,
            ):
                builder.verify_debloat_package_state()

            with (
                patch(
                    "backend.builder.chroot_debloat.ChrootDebloatBuilder.get_installed_safety_metadata",
                    return_value={
                        "demo:amd64": {
                            "version": "2.0", "architecture": "amd64"
                        }
                    },
                ),
                patch.object(builder, "restore_failed_debloat_root") as restore,
            ):
                with self.assertRaisesRegex(BuildError, "changed after approval"):
                    builder.verify_debloat_package_state()
            restore.assert_called_once()
            self.assertTrue((workspace / DEBLOAT_FAILED_MARKER).is_file())

    def test_phase_five_accepts_legitimate_phase3_additions_after_recording(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            config = Mock()
            config.workspace = workspace
            config.chroot_dir = workspace / "edit-chroot"
            config.output_iso = workspace / "output.iso"
            config.aggressive_debloat = True
            builder = IsoBuilder(config)
            (workspace / POST_INVENTORY).write_text(
                '{"demo:amd64":{"version":"1.0","architecture":"amd64"}}\n'
            )
            after_phase3 = {
                "demo:amd64": {"version": "1.0", "architecture": "amd64"},
                "xterm": {"version": "390", "architecture": "amd64"},
            }
            verifier = Mock()
            verifier.get_installed_safety_metadata.return_value = after_phase3
            builder.record_phase3_package_state(verifier)

            with patch(
                "backend.builder.chroot_debloat.ChrootDebloatBuilder.get_installed_safety_metadata",
                return_value=after_phase3,
            ):
                builder.verify_debloat_package_state()

    def test_builder_snapshots_root_and_records_versioned_arch_inventory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = root / "workspace"
            chroot = workspace / "edit-chroot"
            (chroot / "var/lib/dpkg").mkdir(parents=True)
            (chroot / "var/lib/dpkg/status").write_text("Package: original\n")
            config = Mock()
            config.workspace = workspace
            config.chroot_dir = chroot
            builder = ChrootDebloatBuilder(config)
            with (
                patch("backend.builder.chroot_debloat.is_mountpoint", return_value=False),
                patch(
                    "backend.builder.chroot_debloat.create_recoverable_snapshot",
                    side_effect=lambda src, dst, _runner: shutil.copytree(
                        src, dst, symlinks=True
                    ),
                ),
                patch.object(builder, "get_installed_packages", return_value={"demo:amd64"}),
                patch.object(
                    builder,
                    "get_installed_package_versions",
                    return_value=[("demo:amd64", "1.2", "amd64")],
                ),
            ):
                builder.create_workspace_snapshot()

            self.assertEqual(
                (workspace / SNAPSHOT_DIRECTORY / "var/lib/dpkg/status").read_text(),
                "Package: original\n",
            )
            inventory = (workspace / "debloat-preflight-packages.txt").read_text()
            self.assertIn("demo:amd64\t1.2\tamd64", inventory)
            self.assertTrue((workspace / SNAPSHOT_COMPLETE_MARKER).is_file())
            self.assertFalse((workspace / DEBLOAT_FAILED_MARKER).exists())
            builder.verify_workspace_snapshot()

    def test_snapshot_failure_quarantines_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = root / "workspace"
            chroot = workspace / "edit-chroot"
            chroot.mkdir(parents=True)
            config = Mock()
            config.workspace = workspace
            config.chroot_dir = chroot
            builder = ChrootDebloatBuilder(config)
            with (
                patch("backend.builder.chroot_debloat.is_mountpoint", return_value=False),
                patch(
                    "backend.builder.chroot_debloat.create_recoverable_snapshot",
                    side_effect=BuildError("snapshot mismatch"),
                ),
            ):
                with self.assertRaisesRegex(BuildError, "snapshot mismatch"):
                    builder.create_workspace_snapshot()
            self.assertTrue((workspace / DEBLOAT_FAILED_MARKER).is_file())


if __name__ == "__main__":
    unittest.main()
