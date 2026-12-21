import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.builder.chroot_debloat import ChrootDebloatBuilder, REMOVE_EXACT
from backend.builder.common_functions import BuildError
from backend.builder.extract_mount import ExtractMountBuilder
from backend.builder.recompress_iso import MAX_FINAL_ISO_BYTES, RecompressIsoBuilder
from backend.builder.xorg_nuitka import XorgNuitkaBuilder, xorg_packages_for_config
from backend.config_manager import BuildConfig, ConfigError, validate_config


class FocalSupportTests(unittest.TestCase):
    def test_build_config_detects_focal_and_validates_filenames(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            focal_iso = root / "ubuntu-20.04.6-desktop-amd64.iso"
            focal_iso.write_bytes(b"iso")
            noble_iso = root / "ubuntu-24.04.4-desktop-amd64.iso"
            noble_iso.write_bytes(b"iso")
            bad_iso = root / "ubuntu-22.04-desktop-amd64.iso"
            bad_iso.write_bytes(b"iso")
            payload = root / "TruWipe"
            payload.mkdir()
            (payload / "TruWipe").write_bytes(b"bin")
            out_dir = root / "out"
            out_dir.mkdir()

            cfg_focal = BuildConfig(focal_iso, payload, out_dir / "focal.iso", os_version="20.04 LTS")
            self.assertTrue(cfg_focal.is_focal)
            with patch("backend.config_manager.shutil.which", return_value="/usr/bin/true"):
                self.assertTrue(validate_config(cfg_focal))

            cfg_noble = BuildConfig(noble_iso, payload, out_dir / "noble.iso", os_version="24.04.4 LTS")
            self.assertFalse(cfg_noble.is_focal)
            with patch("backend.config_manager.shutil.which", return_value="/usr/bin/true"):
                self.assertTrue(validate_config(cfg_noble))

            cfg_bad = BuildConfig(bad_iso, payload, out_dir / "bad.iso")
            with patch("backend.config_manager.shutil.which", return_value="/usr/bin/true"):
                with self.assertRaisesRegex(ConfigError, "24.04.4 or 20.04"):
                    validate_config(cfg_bad)

    def test_extract_mount_uses_classic_filesystem_squashfs_for_focal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cfg = BuildConfig(
                root / "ubuntu-20.04.6-desktop-amd64.iso",
                root / "payload",
                root / "out.iso",
                os_version="20.04 LTS",
                workspace=root / "ws",
            )
            builder = ExtractMountBuilder(cfg)

            def fake_mount(_src, mnt, logger=None):
                (mnt / "casper").mkdir(parents=True, exist_ok=True)
                (mnt / "casper/filesystem.squashfs").write_bytes(b"sqsh")

            def fake_run(cmd, logger=None):
                if cmd[0] == "unsquashfs":
                    for rel in ("etc", "usr", "var", "lib"):
                        (cfg.chroot_dir / rel).mkdir(parents=True, exist_ok=True)

            with (
                patch("backend.builder.extract_mount.require_root"),
                patch("backend.builder.extract_mount.mount_source_iso", side_effect=fake_mount),
                patch("backend.builder.extract_mount.run_command", side_effect=fake_run) as run_cmd,
                patch.object(builder, "extract_iso_files"),
                patch.object(builder, "cleanup_mounts"),
            ):
                self.assertTrue(builder.build())
            unsquash_call = run_cmd.call_args.args[0]
            self.assertEqual(unsquash_call[0], "unsquashfs")
            self.assertIn(str(cfg.iso_mount / "casper/filesystem.squashfs"), unsquash_call)

    def test_xorg_packages_omit_noble_t64_qt6_on_focal(self):
        focal_cfg = SimpleNamespace(is_focal=True)
        noble_cfg = SimpleNamespace(is_focal=False)
        self.assertNotIn("libqt6opengl6t64", xorg_packages_for_config(focal_cfg))
        self.assertIn("libqt6opengl6t64", xorg_packages_for_config(noble_cfg))

    def test_focal_recompress_stages_classic_filesystem_squashfs_and_bios_uefi(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cfg = SimpleNamespace(
                chroot_dir=root / "edit-chroot",
                iso_extract=root / "iso-extract",
                source_iso=root / "ubuntu-20.04.6-desktop-amd64.iso",
                output_iso=root / "out.iso",
                build_output=root / "build-output",
                truwipe_build=root / "payload",
                is_focal=True,
            )
            cfg.build_output.mkdir()
            (cfg.iso_extract / "casper").mkdir(parents=True)
            (cfg.iso_extract / "casper/vmlinuz").write_bytes(b"vmlinuz")
            (cfg.iso_extract / "casper/initrd").write_bytes(b"initrd")
            (cfg.iso_extract / "isolinux").mkdir()
            (cfg.iso_extract / "isolinux/isolinux.bin").write_bytes(b"bios")
            (cfg.iso_extract / "EFI/boot").mkdir(parents=True)
            (cfg.iso_extract / "EFI/boot/bootx64.efi").write_bytes(b"uefi")

            builder = RecompressIsoBuilder(cfg)
            builder.create_staging_directory()
            builder.copy_iso_boot_files()
            self.assertEqual(builder.primary_casper_layer, "casper/filesystem.squashfs")
            self.assertEqual(builder.casper_layer_paths, ["casper/filesystem.squashfs"])
            self.assertEqual((builder.staging_dir / "casper/initrd").read_bytes(), b"initrd")

            (builder.staging_dir / "casper/filesystem.squashfs").write_bytes(b"sqsh")
            with patch.object(builder, "verify_squashfs") as verify_sq:
                builder.verify_casper_layers()
            verify_sq.assert_called_once_with(builder.staging_dir / "casper/filesystem.squashfs")

    def test_focal_boot_arguments_accept_isolinux_bios_and_efi(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cfg = SimpleNamespace(
                chroot_dir=root / "edit-chroot",
                iso_extract=root / "iso-extract",
                source_iso=root / "ubuntu-20.04.6-desktop-amd64.iso",
                output_iso=root / "out.iso",
                build_output=root / "build-output",
                truwipe_build=root / "payload",
                is_focal=True,
            )
            cfg.build_output.mkdir()
            builder = RecompressIsoBuilder(cfg)
            el_torito = "-b isolinux/isolinux.bin\n-c isolinux/boot.cat\n-e boot/grub/efi.img\n"
            with patch(
                "backend.builder.recompress_iso.run_command",
                return_value=subprocess.CompletedProcess([], 0, stdout=el_torito, stderr=None),
            ):
                args = builder.get_original_boot_arguments()
            self.assertIn("-b", args)
            self.assertIn("-e", args)
            self.assertEqual(MAX_FINAL_ISO_BYTES, 2_000_000_000)

    def test_focal_removal_plan_rejects_xorg_or_xserver_xorg_removal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cfg = SimpleNamespace(
                workspace=root / "ws",
                chroot_dir=root / "edit-chroot",
                aggressive_debloat=True,
                is_focal=True,
            )
            builder = ChrootDebloatBuilder(cfg, approval_callback=Mock(return_value="bad"))
            metadata = {
                "apport": {"version": "2.20", "architecture": "amd64", "installed_size_kib": 100, "essential": False, "protected": False},
                "xserver-xorg": {"version": "1:7.7", "architecture": "amd64", "installed_size_kib": 50, "essential": False, "protected": False},
                "xorg": {"version": "1:7.7", "architecture": "amd64", "installed_size_kib": 50, "essential": False, "protected": False},
            }
            sim_out = "Purg apport [2.20]\nPurg xserver-xorg [1:7.7]\nPurg xorg [1:7.7]\n"
            with (
                patch.object(builder, "get_installed_safety_metadata", return_value=metadata),
                patch.object(builder, "run_chroot", return_value=subprocess.CompletedProcess([], 0, stdout=sim_out, stderr=None)),
            ):
                plan = builder.create_removal_plan()
            self.assertFalse(plan["safe_to_execute"])
            self.assertEqual(plan["protected_check"], "failed")
            self.assertEqual(plan["protected_removals"], ["xorg", "xserver-xorg"])
            with patch.object(builder, "create_removal_plan", return_value=plan):
                with self.assertRaisesRegex(BuildError, "Protected packages"):
                    builder.obtain_plan_approval()

    def test_focal_selection_preserves_python3_apport_for_xserver_xorg(self):
        self.assertNotIn("python3-apport", REMOVE_EXACT)
        builder = ChrootDebloatBuilder(SimpleNamespace(chroot_dir=Path("/tmp"), aggressive_debloat=True, is_focal=True))
        selected = builder.select_packages_for_removal({"apport", "python3-apport", "xorg", "xserver-xorg"})
        self.assertEqual(selected, ["apport"])

    def test_create_removal_plan_rejects_apt_upgrade_inst_lines(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cfg = SimpleNamespace(
                workspace=root / "ws",
                chroot_dir=root / "edit-chroot",
                aggressive_debloat=True,
                is_focal=True,
            )
            builder = ChrootDebloatBuilder(cfg)
            metadata = {
                "apport": {"version": "2.20", "architecture": "amd64", "installed_size_kib": 100, "essential": False, "protected": False},
            }
            sim_out = (
                "Inst cups-common [2.3.1-9ubuntu1.2] (2.3.1-9ubuntu1.9 Ubuntu:20.04/focal-updates [all])\n"
                "Inst libcups2 [2.3.1-9ubuntu1.2] (2.3.1-9ubuntu1.9 Ubuntu:20.04/focal-updates [amd64])\n"
                "Inst python3-apport [2.20.11-0ubuntu27.25] (2.20.11-0ubuntu27.31 Ubuntu:20.04/focal-updates [all])\n"
                "Purg apport [2.20]\n"
            )
            with (
                patch.object(builder, "get_installed_safety_metadata", return_value=metadata),
                patch.object(builder, "run_chroot", return_value=subprocess.CompletedProcess([], 0, stdout=sim_out, stderr=None)),
            ):
                plan = builder.create_removal_plan()
            self.assertFalse(plan["safe_to_execute"])
            self.assertEqual(plan["installation_packages"], ["cups-common", "libcups2", "python3-apport"])

    def test_focal_whoopsie_postrm_patch_and_idempotency(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            postrm = root / "edit-chroot/var/lib/dpkg/info/whoopsie.postrm"
            postrm.parent.mkdir(parents=True)
            original = (
                "#!/bin/sh\nset -e\n"
                'if [ "$1" = "purge" ]; then\n'
                "    rm /var/lib/whoopsie/whoopsie-id >/dev/null\n"
                "fi\nexit 0\n"
            )
            postrm.write_text(original, encoding="utf-8")
            builder = ChrootDebloatBuilder(SimpleNamespace(chroot_dir=root / "edit-chroot", is_focal=True))

            self.assertTrue(builder.patch_focal_whoopsie_postrm())
            patched = postrm.read_text(encoding="utf-8")
            self.assertIn("rm -f /var/lib/whoopsie/whoopsie-id >/dev/null", patched)
            self.assertFalse(builder.patch_focal_whoopsie_postrm())
            self.assertEqual(postrm.read_text(encoding="utf-8"), patched)

    def test_focal_whoopsie_postrm_unexpected_contents_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            postrm = root / "edit-chroot/var/lib/dpkg/info/whoopsie.postrm"
            postrm.parent.mkdir(parents=True)
            unexpected = "#!/bin/sh\nexit 0\n"
            postrm.write_text(unexpected, encoding="utf-8")
            builder = ChrootDebloatBuilder(SimpleNamespace(chroot_dir=root / "edit-chroot", is_focal=True))

            self.assertFalse(builder.patch_focal_whoopsie_postrm())
            self.assertEqual(postrm.read_text(encoding="utf-8"), unexpected)

    def test_noble_does_not_execute_focal_whoopsie_postrm_patch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            postrm = root / "edit-chroot/var/lib/dpkg/info/whoopsie.postrm"
            postrm.parent.mkdir(parents=True)
            original = "#!/bin/sh\nrm /var/lib/whoopsie/whoopsie-id >/dev/null\n"
            postrm.write_text(original, encoding="utf-8")
            builder = ChrootDebloatBuilder(SimpleNamespace(chroot_dir=root / "edit-chroot", is_focal=False))

            self.assertFalse(builder.patch_focal_whoopsie_postrm())
            self.assertEqual(postrm.read_text(encoding="utf-8"), original)

    def test_focal_check_truwipe_dependencies_skips_egldeviceintegrations_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            chroot = root / "edit-chroot"
            dest = chroot / "opt/.phoenix/TruWipe"
            platforms = dest / "PySide6/qt-plugins/platforms"
            egl_dir = dest / "PySide6/qt-plugins/egldeviceintegrations"
            platforms.mkdir(parents=True)
            egl_dir.mkdir(parents=True)
            (dest / "TruWipe").write_bytes(b"elf")
            for name in ("libqxcb.so", "libqminimal.so", "libqoffscreen.so"):
                (platforms / name).write_bytes(b"so")
            (egl_dir / "libqeglfs-kms-integration.so").write_bytes(b"eglfs")

            cfg = SimpleNamespace(chroot_dir=chroot, truwipe_build=root / "src", is_focal=True)
            builder = XorgNuitkaBuilder(cfg)
            checked_paths = []

            def fake_run_chroot(args, check=True, share_network=False):
                checked_paths.append(args[-1])
                return subprocess.CompletedProcess(args, 0, stdout="libc.so.6 => /lib/libc.so.6\n", stderr=None)

            builder.run_chroot = fake_run_chroot
            builder.check_truwipe_dependencies()
            self.assertTrue(any("libqxcb.so" in p for p in checked_paths))
            self.assertFalse(any("egldeviceintegrations" in p for p in checked_paths))

    def test_focal_check_truwipe_dependencies_still_catches_missing_xcb_lib(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            chroot = root / "edit-chroot"
            dest = chroot / "opt/.phoenix/TruWipe"
            platforms = dest / "PySide6/qt-plugins/platforms"
            platforms.mkdir(parents=True)
            (dest / "TruWipe").write_bytes(b"elf")
            for name in ("libqxcb.so", "libqminimal.so", "libqoffscreen.so"):
                (platforms / name).write_bytes(b"so")

            cfg = SimpleNamespace(chroot_dir=chroot, truwipe_build=root / "src", is_focal=True)
            builder = XorgNuitkaBuilder(cfg)
            with patch.object(builder, "run_chroot", return_value=subprocess.CompletedProcess([], 0, stdout="libxcb-cursor.so.0 => not found\n", stderr=None)):
                with self.assertRaisesRegex(BuildError, "Missing TruWipe or bundled Python/Qt libraries"):
                    builder.check_truwipe_dependencies()

    def test_focal_uefi_bootloader_case_insensitive_detection(self):
        for rel in ("EFI/BOOT/BOOTx64.EFI", "EFI/BOOT/BOOTX64.EFI", "EFI/boot/bootx64.efi"):
            with self.subTest(rel=rel), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                cfg = SimpleNamespace(
                    chroot_dir=root / "edit-chroot",
                    iso_extract=root / "iso-extract",
                    source_iso=root / "ubuntu-20.04.6-desktop-amd64.iso",
                    output_iso=root / "out.iso",
                    build_output=root / "build-output",
                    truwipe_build=root / "payload",
                    is_focal=True,
                )
                cfg.build_output.mkdir()
                (cfg.iso_extract / "casper").mkdir(parents=True)
                (cfg.iso_extract / "casper/vmlinuz").write_bytes(b"vmlinuz")
                (cfg.iso_extract / "casper/initrd").write_bytes(b"initrd")
                (cfg.iso_extract / "isolinux").mkdir()
                (cfg.iso_extract / "isolinux/isolinux.bin").write_bytes(b"bios")
                efi_file = cfg.iso_extract / rel
                efi_file.parent.mkdir(parents=True)
                efi_file.write_bytes(b"uefi")

                builder = RecompressIsoBuilder(cfg)
                builder.create_staging_directory()
                builder.copy_iso_boot_files()
                self.assertIsNotNone(builder.find_uefi_bootloader())

    def test_focal_missing_uefi_bootloader_raises_clear_error(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cfg = SimpleNamespace(
                chroot_dir=root / "edit-chroot",
                iso_extract=root / "iso-extract",
                source_iso=root / "ubuntu-20.04.6-desktop-amd64.iso",
                output_iso=root / "out.iso",
                build_output=root / "build-output",
                truwipe_build=root / "payload",
                is_focal=True,
            )
            cfg.build_output.mkdir()
            (cfg.iso_extract / "casper").mkdir(parents=True)
            (cfg.iso_extract / "casper/vmlinuz").write_bytes(b"vmlinuz")
            (cfg.iso_extract / "casper/initrd").write_bytes(b"initrd")
            (cfg.iso_extract / "isolinux").mkdir()
            (cfg.iso_extract / "isolinux/isolinux.bin").write_bytes(b"bios")

            builder = RecompressIsoBuilder(cfg)
            builder.create_staging_directory()
            with self.assertRaisesRegex(BuildError, "EFI/BOOT/BOOTX64.EFI"):
                builder.copy_iso_boot_files()


if __name__ == "__main__":
    unittest.main()
