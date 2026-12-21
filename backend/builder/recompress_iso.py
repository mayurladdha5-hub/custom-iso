import hashlib
import os
import re
import shlex
import shutil
import stat
import subprocess
import struct
import tempfile
from datetime import datetime
from pathlib import Path

from backend.builder.common_functions import (
    BuildError,
    is_mountpoint,
    require_root,
    require_commands,
    run_command,
    run_isolated_chroot_command,
)
from backend.builder.kiosk_autostart import RECOVERY_USER

MAX_FINAL_ISO_BYTES = 2_000_000_000


class RecompressIsoBuilder:
    """
    Phase 5:
    Finalize the Ubuntu filesystem and create the bootable TruWipe ISO.

    All build operations are implemented in Python.
    Native Linux utilities are called without shell execution.
    """

    REQUIRED_COMMANDS = [
        "chroot",
        "bwrap",
        "mksquashfs",
        "unsquashfs",
        "unmkinitramfs",
        "cpio",
        "gzip",
        "xorriso",
        "grub-script-check",
        "grub-fstest",
        "fsck.fat",
        "du",
    ]

    @staticmethod
    def validate_final_iso_size(path):
        """Apply the strict limit to the complete generated ISO file."""
        size = Path(path).stat().st_size
        if size >= MAX_FINAL_ISO_BYTES:
            raise BuildError(
                "Generated ISO exceeds the strict size limit: "
                f"{size:,} bytes; required less than "
                f"{MAX_FINAL_ISO_BYTES:,} bytes. The ISO was not published."
            )
        return size

    BOOT_DIRECTORIES = [
        "boot",
        "EFI",
        "isolinux",
        ".disk",
    ]

    DIVERSION_PATHS = [
        "/usr/sbin/update-initramfs",
        "/usr/sbin/update-grub",
        "/usr/sbin/grub-mkconfig",
    ]

    EXPECTED_DEV_ENTRIES = {
        "console",
        "fd",
        "full",
        "null",
        "ptmx",
        "pts",
        "random",
        "shm",
        "stderr",
        "stdin",
        "stdout",
        "tty",
        "urandom",
        "zero",
    }

    def __init__(
        self,
        config,
        logger=None,
        progress_callback=None,
        version=None,
    ):
        self.config = config
        self.chroot_dir = Path(config.chroot_dir)
        self.iso_extract = Path(config.iso_extract)
        self.source_iso = Path(config.source_iso)
        self.output_iso = Path(config.output_iso)
        self.build_output = Path(config.build_output)

        self.logger = logger
        self.progress_callback = progress_callback
        self.version = version

        self.staging_dir = None
        self.primary_casper_layer = None
        self.casper_layer_paths = []

    # ---------------------------------------------------------
    # Logging and progress
    # ---------------------------------------------------------

    def log(self, message):
        if self.logger:
            self.logger.info(message)

    def progress(self, value, message):
        self.log(message)

        if self.progress_callback:
            self.progress_callback(value, message)

    # ---------------------------------------------------------
    # Basic validation
    # ---------------------------------------------------------

    def validate_environment(self):
        require_root()
        require_commands(self.REQUIRED_COMMANDS)

        if not self.source_iso.is_file():
            raise BuildError(
                f"Original Ubuntu ISO not found: {self.source_iso}"
            )

        if not self.chroot_dir.is_dir():
            raise BuildError(
                f"Chroot directory not found: {self.chroot_dir}"
            )

        if not self.iso_extract.is_dir():
            raise BuildError(
                f"Extracted ISO directory not found: {self.iso_extract}"
            )

        if not self.build_output.is_dir():
            raise BuildError(
                "Build output directory does not exist."
            )

        if self.output_iso.exists():
            raise BuildError(
                f"Output ISO already exists. Refusing to overwrite: "
                f"{self.output_iso}"
            )

        if not self.output_iso.parent.is_dir():
            raise BuildError(
                "Output ISO parent directory does not exist."
            )

        self.check_chroot_mounts()

    def check_chroot_mounts(self):
        """Ensure special filesystems are no longer mounted."""

        for name in ("dev", "dev/pts", "proc", "sys"):
            mount_path = self.chroot_dir / name

            if is_mountpoint(mount_path):
                raise BuildError(
                    f"Chroot filesystem is still mounted: {mount_path}. "
                    "Unmount managed chroot filesystems before Phase 5."
                )

    # ---------------------------------------------------------
    # Configuration
    # ---------------------------------------------------------

    def load_version(self):
        """Read VERSION safely without sourcing a shell config."""

        if self.version:
            return str(self.version)

        config_file = (
            Path(self.config.project_root)
            / "iso_build"
            / "common"
            / "version.conf"
        )

        if not config_file.is_file():
            raise BuildError(
                f"Version configuration not found: {config_file}"
            )

        content = config_file.read_text(encoding="utf-8")

        match = re.search(
            r'^\s*VERSION\s*=\s*["\']([^"\']+)["\']\s*$',
            content,
            flags=re.MULTILINE,
        )

        if not match:
            raise BuildError(
                "VERSION was not found in version.conf."
            )

        version = match.group(1).strip()

        if not re.fullmatch(r"[A-Za-z0-9._+-]+", version):
            raise BuildError(
                f"Invalid application version: {version}"
            )

        return version

    # ---------------------------------------------------------
    # Chroot command helper
    # ---------------------------------------------------------

    def run_chroot(self, arguments, check=True, share_network=False):
        return run_isolated_chroot_command(
            self.chroot_dir,
            [
                "/usr/bin/env",
                "DEBIAN_FRONTEND=noninteractive",
                "LC_ALL=C",
                *arguments,
            ],
            logger=self.logger,
            check=check,
            share_network=share_network,
        )

    # ---------------------------------------------------------
    # Final chroot cleanup
    # ---------------------------------------------------------

    def remove_diversions(self):
        self.log("Checking dpkg diversions...")

        for target in self.DIVERSION_PATHS:
            result = self.run_chroot(
                ["dpkg-divert", "--list", target],
                check=False,
            )

            if "local diversion" not in result.stdout.lower():
                continue

            placeholder = self.chroot_dir / target.lstrip("/")

            if placeholder.is_symlink() or placeholder.is_file():
                placeholder.unlink()

            self.run_chroot([
                "dpkg-divert",
                "--local",
                "--rename",
                "--remove",
                target,
            ])

            self.log(f"Restored dpkg diversion: {target}")

    def remove_policy_rc(self):
        policy_file = (
            self.chroot_dir / "usr/sbin/policy-rc.d"
        )

        if policy_file.is_symlink() or policy_file.is_file():
            policy_file.unlink()
            self.log("Removed policy-rc.d.")

    def reset_machine_identity(self):
        machine_id = self.chroot_dir / "etc/machine-id"

        if machine_id.is_symlink():
            machine_id.unlink()

        machine_id.parent.mkdir(parents=True, exist_ok=True)
        machine_id.write_text("", encoding="utf-8")

        dbus_id = (
            self.chroot_dir / "var/lib/dbus/machine-id"
        )

        if dbus_id.is_symlink() or dbus_id.is_file():
            dbus_id.unlink()
        elif dbus_id.exists():
            raise BuildError(
                f"Unexpected machine-id destination: {dbus_id}"
            )

        dbus_id.parent.mkdir(parents=True, exist_ok=True)
        dbus_id.symlink_to("/etc/machine-id")

        self.log("Reset machine identity.")

    def configure_resolv_conf(self):
        resolv_conf = self.chroot_dir / "etc/resolv.conf"
        resolved_dir = (
            self.chroot_dir / "run/systemd/resolve"
        )

        installed = self.run_chroot(
            [
                "dpkg-query",
                "-W",
                "-f=${Status}",
                "systemd-resolved",
            ],
            check=False,
        )

        resolved_available = (
            resolved_dir.is_dir()
            or "install ok installed" in installed.stdout.lower()
        )

        if resolv_conf.is_symlink() or resolv_conf.is_file():
            resolv_conf.unlink()
        elif resolv_conf.exists():
            raise BuildError(
                f"Unexpected resolv.conf destination: {resolv_conf}"
            )

        if resolved_available:
            resolv_conf.symlink_to(
                "/run/systemd/resolve/stub-resolv.conf"
            )
        else:
            resolv_conf.write_text("", encoding="utf-8")

        self.log("Reset resolv.conf.")

    def clean_histories(self):
        history_paths = [
            self.chroot_dir / "root/.bash_history",
        ]

        home_dir = self.chroot_dir / "home"

        if home_dir.is_dir():
            for user_dir in home_dir.iterdir():
                if user_dir.is_dir() and not user_dir.is_symlink():
                    history_paths.append(
                        user_dir / ".bash_history"
                    )

        for path in history_paths:
            if path.is_symlink() or path.is_file():
                path.unlink()

    def clean_logs(self):
        log_dir = self.chroot_dir / "var/log"

        if not log_dir.is_dir():
            return

        for path in log_dir.rglob("*"):
            if path.is_symlink():
                continue

            if path.is_file():
                try:
                    path.write_bytes(b"")
                except OSError as error:
                    self.log(
                        f"Could not truncate log {path}: {error}"
                    )

    def clean_temporary_directories(self):
        for relative in ("tmp", "var/tmp"):
            directory = self.chroot_dir / relative

            if not directory.is_dir() or directory.is_symlink():
                continue

            for item in directory.iterdir():
                try:
                    if item.is_symlink() or item.is_file():
                        item.unlink()
                    elif item.is_dir():
                        shutil.rmtree(item)
                except OSError as error:
                    raise BuildError(
                        f"Could not clean temporary item "
                        f"{item}: {error}"
                    ) from error

    def clean_debconf_backups(self):
        debconf_dir = (
            self.chroot_dir / "var/cache/debconf"
        )

        if not debconf_dir.is_dir():
            return

        for path in debconf_dir.glob("*.dat-old"):
            if path.is_file() and not path.is_symlink():
                path.unlink()

    def final_chroot_cleanup(self):
        self.progress(
            72,
            "Performing final Ubuntu filesystem cleanup..."
        )

        self.remove_diversions()
        self.remove_policy_rc()
        self.reset_machine_identity()
        self.configure_resolv_conf()
        self.clean_histories()
        self.clean_logs()
        self.clean_temporary_directories()
        self.clean_debconf_backups()

        self.log("Final chroot cleanup completed.")

    # ---------------------------------------------------------
    # Filesystem sanity checks
    # ---------------------------------------------------------

    def verify_empty_directory(self, relative):
        directory = self.chroot_dir / relative

        if not directory.is_dir():
            raise BuildError(
                f"Expected chroot directory is missing: {directory}"
            )

        if any(directory.iterdir()):
            raise BuildError(
                f"Expected empty chroot directory is not empty: "
                f"{directory}"
            )

    def verify_dev_directory(self):
        dev_dir = self.chroot_dir / "dev"

        if not dev_dir.is_dir():
            raise BuildError("Chroot /dev directory is missing.")

        actual = {
            item.name
            for item in dev_dir.iterdir()
        }

        unexpected = actual - self.EXPECTED_DEV_ENTRIES

        if unexpected:
            raise BuildError(
                "Unexpected entries in chroot /dev: "
                + ", ".join(sorted(unexpected))
            )

    def verify_chroot_filesystem(self):
        self.progress(
            74,
            "Checking chroot filesystem..."
        )

        self.check_chroot_mounts()

        self.verify_empty_directory("proc")
        self.verify_empty_directory("sys")
        self.verify_dev_directory()

        modules = self.chroot_dir / "lib/modules"

        if not modules.is_dir():
            raise BuildError(
                "Kernel modules directory is missing from chroot."
            )

        try:
            resolved_chroot = self.chroot_dir.resolve(strict=True)
            resolved_modules = modules.resolve(strict=True)
            resolved_modules.relative_to(resolved_chroot)
        except (OSError, RuntimeError, ValueError) as error:
            raise BuildError(
                "Kernel modules path is invalid or points outside the chroot."
            ) from error

        kernel_modules = list(resolved_modules.rglob("*.ko*"))

        if not kernel_modules:
            raise BuildError(
                "No kernel modules found in chroot."
            )

        self.log(
            f"Kernel module verification passed: "
            f"{len(kernel_modules)} files found."
        )

    # ---------------------------------------------------------
    # ISO staging
    # ---------------------------------------------------------

    def create_staging_directory(self):
        """
        Create a fresh staging directory without deleting old data.
        """

        if self.staging_dir is not None and self.staging_dir.exists():
            raise BuildError(
                f"Staging directory already exists: {self.staging_dir}. "
                "Inspect or move it manually before retrying."
            )

        self.staging_dir = Path(
            tempfile.mkdtemp(
                prefix=".iso-root-build-",
                dir=self.build_output,
            )
        )

        self.log(
            f"Created temporary ISO staging directory: "
            f"{self.staging_dir}"
        )

    def find_uefi_bootloader(self):
        """Locate EFI/BOOT/BOOTX64.EFI case-insensitively inside staging_dir."""
        efi_dir = self.staging_dir / "EFI"
        if not efi_dir.is_dir():
            return None
        for path in efi_dir.rglob("*"):
            if path.is_file() and path.relative_to(self.staging_dir).as_posix().lower() == "efi/boot/bootx64.efi":
                return path
        return None

    def copy_iso_boot_files(self):
        self.progress(
            76,
            "Staging Ubuntu boot files and Casper filesystem layers..."
        )

        if not self.iso_extract.is_dir():
            raise BuildError(
                "Original ISO extraction directory is missing."
            )

        source_casper = self.iso_extract / "casper"
        casper = self.staging_dir / "casper"
        casper.mkdir(parents=True, exist_ok=True)

        if not source_casper.is_dir():
            raise BuildError(
                "Original ISO extraction is missing its casper directory."
            )

        is_focal = getattr(self.config, "is_focal", False)
        source_initrd = source_casper / "initrd"
        if is_focal:
            self.primary_casper_layer = "casper/filesystem.squashfs"
            self.casper_layer_paths = [self.primary_casper_layer]
            for name in ("vmlinuz", "initrd"):
                source = source_casper / name
                if source.is_file():
                    shutil.copy2(source, casper / name)
        else:
            self.primary_casper_layer = "casper/truwipe.squashfs"
            self.casper_layer_paths = [self.primary_casper_layer]

            for name in ("vmlinuz",):
                source = source_casper / name
                if source.is_file():
                    shutil.copy2(source, casper / name)

            if not source_initrd.is_file():
                raise BuildError(f"Original Casper initrd is missing: {source_initrd}")
            self.rewrite_initrd_for_single_layer(
                source_initrd,
                casper / "initrd",
            )

        for layer_path in self.casper_layer_paths:
            if layer_path == self.primary_casper_layer:
                continue

            destination = self.staging_dir / layer_path
            destination.parent.mkdir(parents=True, exist_ok=True)

            if destination.exists():
                raise BuildError(
                    "Refusing to overwrite an existing staged Casper parent layer: "
                    f"{destination}"
                )

        for name in ("boot", "EFI", "isolinux", ".disk"):
            source = self.iso_extract / name
            if source.is_dir():
                shutil.copytree(
                    source,
                    self.staging_dir / name,
                    symlinks=True,
                    dirs_exist_ok=True,
                )

        # This output is a live-only kiosk, so do not advertise it as an
        # installable Ubuntu image.
        installable_marker = self.staging_dir / ".disk/base_installable"
        if installable_marker.is_file() or installable_marker.is_symlink():
            installable_marker.unlink()

        if not (casper / "vmlinuz").is_file() or not (casper / "initrd").is_file():
            raise BuildError("Original kernel or initrd is missing.")

        if is_focal:
            bios_candidates = [
                self.staging_dir / "isolinux/isolinux.bin",
                self.staging_dir / "boot/grub/i386-pc/eltorito.img",
            ]
            if not any(path.exists() for path in bios_candidates):
                raise BuildError(
                    "Required Focal BIOS boot loader is missing (expected isolinux/isolinux.bin or boot/grub/i386-pc/eltorito.img)."
                )
            if self.find_uefi_bootloader() is None:
                raise BuildError(
                    "Required source ISO UEFI boot metadata is missing: EFI/BOOT/BOOTX64.EFI"
                )
        else:
            required_paths = [
                self.staging_dir / "boot/grub/i386-pc/eltorito.img",
                self.staging_dir / "EFI/boot/bootx64.efi",
            ]

            missing = [str(path) for path in required_paths if not path.exists()]
            if missing:
                raise BuildError(
                    "Required source ISO boot metadata is missing: "
                    + ", ".join(missing)
                )

        self.log(
            "Original BIOS/UEFI boot files and the single-layer Casper boot configuration are staged."
        )

    @staticmethod
    def initrd_cpio_prefix_length(data):
        """Return the byte offset where the compressed main initrd archive begins."""

        offset = 0
        archive_found = False
        length = len(data)

        while offset + 110 <= length:
            while offset < length and data[offset] == 0:
                offset += 1
            if offset + 110 > length or data[offset:offset + 6] not in {
                b"070701",
                b"070702",
            }:
                if not archive_found:
                    raise BuildError(
                        "Could not identify the leading CPIO archives in the initrd."
                    )
                return offset

            archive_found = True
            while offset + 110 <= length and data[offset:offset + 6] in {
                b"070701",
                b"070702",
            }:
                try:
                    file_size = int(data[offset + 54:offset + 62], 16)
                    name_size = int(data[offset + 94:offset + 102], 16)
                except ValueError as error:
                    raise BuildError("Malformed CPIO header in Casper initrd.") from error

                name_start = offset + 110
                name_end = name_start + name_size
                data_start = (name_end + 3) & ~3
                data_end = data_start + file_size
                offset = (data_end + 3) & ~3
                if name_end > length or data_end > length:
                    raise BuildError("Truncated CPIO archive in Casper initrd.")
                if data[name_start:name_end].rstrip(b"\0") == b"TRAILER!!!":
                    break

            while offset < length and data[offset] == 0:
                offset += 1

        if not archive_found:
            raise BuildError("The Casper initrd does not start with a CPIO archive.")
        return offset

    def create_gzip_cpio_archive(self, source_directory, output_path):
        """Create a gzip-compressed newc archive while retaining file metadata."""

        find_process = subprocess.Popen(
            ["find", ".", "-print0"],
            cwd=source_directory,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            cpio_process = subprocess.Popen(
            [
                "cpio",
                "--null",
                "--create",
                "--format=newc",
                "--quiet",
            ],
                cwd=source_directory,
                stdin=find_process.stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            find_process.stdout.close()
            try:
                with output_path.open("wb") as compressed_output:
                    gzip_process = subprocess.Popen(
                        ["gzip", "-n", "-c"],
                        stdin=cpio_process.stdout,
                        stdout=compressed_output,
                        stderr=subprocess.PIPE,
                    )
                    cpio_process.stdout.close()
                    _, gzip_error = gzip_process.communicate()
                cpio_error = cpio_process.stderr.read()
                cpio_status = cpio_process.wait()
            finally:
                if cpio_process.poll() is None:
                    cpio_process.kill()
                    cpio_process.wait()
            find_error = find_process.stderr.read()
            find_status = find_process.wait()
        finally:
            if find_process.poll() is None:
                find_process.kill()
                find_process.wait()

        if find_status or cpio_status or gzip_process.returncode:
            diagnostics = b"\n".join(
                part for part in (find_error, cpio_error, gzip_error) if part
            ).decode("utf-8", errors="replace")
            raise BuildError(
                "Could not rebuild the Casper initrd CPIO archive. "
                + diagnostics
            )

    def rewrite_initrd_for_single_layer(self, source_initrd, destination):
        """Repoint Casper at one complete SquashFS instead of empty parents."""

        with tempfile.TemporaryDirectory(
            prefix=".single-layer-initrd-",
            dir=self.build_output,
        ) as temporary:
            temporary = Path(temporary)
            unpacked = temporary / "unpacked"
            run_command(
                ["unmkinitramfs", str(source_initrd), str(unpacked)],
                logger=self.logger,
            )

            default_configs = list(unpacked.rglob("default-layer.conf"))
            if len(default_configs) != 1:
                raise BuildError(
                    "Expected exactly one Casper default-layer.conf in the initrd."
                )

            config_file = default_configs[0]
            config_lines = config_file.read_text(encoding="utf-8").splitlines()
            rewritten = []
            assignment_count = 0
            for line in config_lines:
                if re.match(r"^\s*LAYERFS_PATH\s*=", line):
                    rewritten.append("LAYERFS_PATH=truwipe.squashfs")
                    assignment_count += 1
                else:
                    rewritten.append(line)
            if assignment_count != 1:
                raise BuildError(
                    "Expected exactly one LAYERFS_PATH assignment in Casper config."
                )
            config_file.write_text("\n".join(rewritten) + "\n", encoding="utf-8")

            main_archive = unpacked / "main"
            if not main_archive.is_dir():
                raise BuildError("The main compressed Casper initrd archive is missing.")

            original_data = Path(source_initrd).read_bytes()
            prefix_length = self.initrd_cpio_prefix_length(original_data)
            compressed_archive = temporary / "main.cpio.gz"
            self.create_gzip_cpio_archive(main_archive, compressed_archive)

            destination = Path(destination)
            with destination.open("wb") as output_file:
                output_file.write(original_data[:prefix_length])
                with compressed_archive.open("rb") as archive_file:
                    shutil.copyfileobj(archive_file, output_file)

            primary, layers = self.read_casper_layer_paths(destination)
            if primary != "casper/truwipe.squashfs" or layers != [primary]:
                raise BuildError(
                    "Rebuilt Casper initrd does not reference exactly one TruWipe layer."
                )

            self.log(
                "Rebuilt Casper initrd to reference one complete SquashFS layer."
            )

    def read_casper_layer_paths(self, initrd):
        """Read Casper's configured top layer and its dot-separated parents."""

        initrd = Path(initrd)
        if not initrd.is_file():
            raise BuildError(f"Original Casper initrd is missing: {initrd}")

        with tempfile.TemporaryDirectory(
            prefix=".initrd-layers-",
            dir=self.build_output,
        ) as unpacked_dir:
            run_command(
                ["unmkinitramfs", str(initrd), unpacked_dir],
                logger=self.logger,
            )

            config_files = [
                path
                for path in Path(unpacked_dir).rglob("*.conf")
                if "conf" in path.parts and "conf.d" in path.parts
            ]
            default_configs = [
                path for path in config_files
                if path.name == "default-layer.conf"
            ]
            if not default_configs:
                raise BuildError(
                    "The Casper initrd does not contain default-layer.conf."
                )

            configured_paths = []
            for config_file in config_files:
                try:
                    lines = config_file.read_text(
                        encoding="utf-8",
                        errors="strict",
                    ).splitlines()
                except (OSError, UnicodeError) as error:
                    raise BuildError(
                        f"Cannot read Casper layer configuration "
                        f"{config_file}: {error}"
                    ) from error

                for line in lines:
                    match = re.match(
                        r"^\s*LAYERFS_PATH\s*=\s*(.*?)\s*$",
                        line,
                    )
                    if not match:
                        continue

                    value = match.group(1).strip().strip("\"'")
                    if not value:
                        continue

                    path = Path(value)
                    if path.is_absolute():
                        if path.parts[1:2] != ("casper",):
                            raise BuildError(
                                "Unsupported absolute Casper layer path: "
                                f"{value}"
                            )
                        relative_path = path.relative_to("/")
                    elif path.parts[:1] == ("casper",):
                        relative_path = path
                    else:
                        relative_path = Path("casper") / path

                    if (
                        ".." in relative_path.parts
                        or relative_path.parts[:1] != ("casper",)
                        or relative_path.suffix != ".squashfs"
                    ):
                        raise BuildError(
                            f"Unsupported Casper layer path: {value}"
                        )

                    configured_paths.append(relative_path.as_posix())

            if not configured_paths:
                raise BuildError(
                    "The Casper initrd does not configure a SquashFS layer."
                )

            primary_config = None
            for config_file in default_configs:
                for line in config_file.read_text(
                    encoding="utf-8"
                ).splitlines():
                    match = re.match(
                        r"^\s*LAYERFS_PATH\s*=\s*(.*?)\s*$",
                        line,
                    )
                    if match and match.group(1).strip():
                        primary_config = (
                            match.group(1).strip().strip("\"'")
                        )
                        break
                if primary_config:
                    break

            if primary_config is None:
                raise BuildError(
                    "default-layer.conf does not specify LAYERFS_PATH."
                )

            primary_path = Path(primary_config)
            if primary_path.is_absolute():
                primary_path = primary_path.relative_to("/")
            elif primary_path.parts[:1] != ("casper",):
                primary_path = Path("casper") / primary_path
            primary_layer = primary_path.as_posix()

            required_paths = []
            for configured_path in configured_paths:
                layer = Path(configured_path)
                required_paths.append(layer.as_posix())
                stem = layer.name.removesuffix(layer.suffix)
                while "." in stem:
                    stem = stem.rsplit(".", 1)[0]
                    required_paths.append(
                        (layer.parent / f"{stem}{layer.suffix}").as_posix()
                    )

        return primary_layer, list(dict.fromkeys(required_paths))

    def write_grub_configuration(self):
        version = self.load_version()

        grub_dir = self.staging_dir / "boot/grub"
        grub_dir.mkdir(parents=True, exist_ok=True)

        grub_config = (
            "set timeout=30\n"
            "set default=0\n"
            "\n"
            "loadfont unicode\n"
            "\n"
            "set menu_color_normal=white/black\n"
            "set menu_color_highlight=black/light-gray\n"
            "\n"
            f'menuentry "TruWipe v{version}" {{\n'
            "    set gfxpayload=keep\n"
            "    linux /casper/vmlinuz --- quiet splash\n"
            "    initrd /casper/initrd\n"
            "}\n"
            "\n"
            'menuentry "TruWipe diagnostic (text console)" {\n'
            "    set gfxpayload=text\n"
            "    linux /casper/vmlinuz systemd.unit=multi-user.target truwipe.recovery=1 ---\n"
            "    initrd /casper/initrd\n"
            "}\n"
            "\n"
            'menuentry "Ubuntu (safe graphics)" {\n'
            "    set gfxpayload=keep\n"
            "    linux /casper/vmlinuz nomodeset --- quiet splash\n"
            "    initrd /casper/initrd\n"
            "}\n"
            "\n"
            "if [ \"$grub_platform\" = \"efi\" ]; then\n"
            "    menuentry 'Boot from next volume' {\n"
            "        exit 1\n"
            "    }\n"
            "    menuentry 'UEFI Firmware Settings' {\n"
            "        fwsetup\n"
            "    }\n"
            "else\n"
            '    menuentry "Test memory" {\n'
            "        linux16 /boot/memtest86+x64.bin\n"
            "    }\n"
            "fi\n"
        )

        destination = grub_dir / "grub.cfg"
        destination.write_text(
            grub_config,
            encoding="utf-8",
        )

        self.log(
            f"Created TruWipe GRUB menu for version {version}."
        )

    # ---------------------------------------------------------
    # SquashFS generation
    # ---------------------------------------------------------

    def verify_squashfs(self, image):
        image = Path(image)

        if not image.is_file():
            raise BuildError(
                f"SquashFS image does not exist: {image}"
            )

        if image.stat().st_size == 0:
            raise BuildError(
                f"SquashFS image is empty: {image}"
            )

        with tempfile.TemporaryDirectory(
            prefix=".squashfs-integrity-",
            dir=self.build_output,
        ) as test_dir:
            extracted = Path(test_dir) / "root"
            run_command(
                [
                    "unsquashfs",
                    "-quiet",
                    "-no-progress",
                    "-dest",
                    str(extracted),
                    str(image),
                ],
                logger=self.logger,
            )

        self.log(
            f"SquashFS full extraction integrity test passed: {image.name}"
        )

        return True

    def verify_empty_squashfs(self, image):
        """Verify a SquashFS parent contains no files or directories."""

        with tempfile.TemporaryDirectory(
            prefix=".empty-squashfs-integrity-",
            dir=self.build_output,
        ) as test_dir:
            extracted = Path(test_dir) / "root"
            run_command(
                [
                    "unsquashfs",
                    "-quiet",
                    "-no-progress",
                    "-dest",
                    str(extracted),
                    str(image),
                ],
                logger=self.logger,
            )
            if not extracted.is_dir() or any(extracted.iterdir()):
                raise BuildError(
                    f"Casper parent SquashFS is not empty: {image}"
                )

        return True

    def verify_casper_layers(self):
        """Verify every initrd-referenced layer is present and readable."""

        if getattr(self.config, "is_focal", False):
            layer = self.staging_dir / self.primary_casper_layer
            if not layer.is_file():
                raise BuildError(
                    f"Focal Casper SquashFS layer is missing: {self.primary_casper_layer}"
                )
            self.verify_squashfs(layer)
            self.log("Focal single-layer casper/filesystem.squashfs verified.")
            return

        initrd = self.staging_dir / "casper/initrd"
        primary_layer, layer_paths = self.read_casper_layer_paths(initrd)
        if primary_layer != self.primary_casper_layer:
            raise BuildError(
                "The staged Casper initrd layer configuration changed."
            )

        for relative_path in layer_paths:
            layer = self.staging_dir / relative_path
            if not layer.is_file():
                raise BuildError(
                    "A Casper initrd layer reference has no corresponding "
                    f"file in the ISO: {relative_path}"
                )
            self.verify_squashfs(layer)
            if relative_path != primary_layer:
                self.verify_empty_squashfs(layer)

        self.log(
            f"All {len(layer_paths)} referenced Casper layers are present "
            "and passed full SquashFS extraction integrity checks."
        )

    @staticmethod
    def hash_truwipe_payload(root):
        """Hash every payload path, file, link target, and permission mode."""
        root = Path(root)
        try:
            root_mode = stat.S_IMODE(root.lstat().st_mode)
        except OSError as error:
            raise BuildError(
                f"Cannot inspect TruWipe build directory: {root}: {error}"
            ) from error
        if not root.is_dir() or root.is_symlink():
            raise BuildError(f"TruWipe build directory is missing: {root}")

        entries = {".": ("directory", root_mode)}
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root).as_posix()
            mode = stat.S_IMODE(path.lstat().st_mode)
            if path.is_symlink():
                entries[relative] = ("symlink", os.readlink(path), mode)
            elif path.is_dir():
                entries[relative] = ("directory", mode)
            elif path.is_file():
                digest = hashlib.sha256()
                with path.open("rb") as file_handle:
                    for chunk in iter(
                        lambda: file_handle.read(4 * 1024 * 1024),
                        b"",
                    ):
                        digest.update(chunk)
                entries[relative] = ("file", mode, digest.digest())
            else:
                raise BuildError(f"Unsupported TruWipe payload entry: {path}")
        return entries

    def verify_truwipe_payload(self):
        """Ensure the complete selected TruWipe build was copied unchanged."""

        source = Path(self.config.truwipe_build)
        destination = self.chroot_dir / "opt/.phoenix/TruWipe"
        if not destination.is_dir():
            raise BuildError(
                "The selected TruWipe build or its staged copy is missing."
            )

        if (
            self.hash_truwipe_payload(source)
            != self.hash_truwipe_payload(destination)
        ):
            raise BuildError(
                "The staged TruWipe payload does not exactly match the "
                "selected build folder."
            )

        executable = destination / "TruWipe"
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise BuildError(
                "The staged TruWipe executable is missing or not executable."
            )

        self.log(
            "Complete TruWipe payload file hashes, symlinks, directories and executable permission verified."
        )

    def verify_kiosk_startup(self):
        """Check systemd, Xorg, Openbox and TruWipe startup integration."""

        required_files = (
            "etc/systemd/system/kiosk.service",
            "etc/systemd/system/display-manager.service",
            "etc/systemd/system/gdm3.service",
            "etc/systemd/system/getty@tty1.service.d/truwipe-recovery.conf",
            "home/kiosk/.xinitrc",
            "home/kiosk/.config/openbox/autostart",
            "home/truwipe-recovery",
            "usr/bin/xterm",
            "sbin/agetty",
            "opt/.phoenix/TruWipe/PySide6/qt-plugins/platforms/libqxcb.so",
            "usr/bin/startx",
            "usr/bin/Xorg",
            "usr/bin/openbox",
            "usr/bin/openbox-session",
            "usr/bin/xrandr",
            "usr/bin/xset",
            "opt/.phoenix/TruWipe/TruWipe",
            "etc/X11/xorg.conf.d/99-kiosk-lockdown.conf",
            "etc/X11/xorg.conf.d/40-touchpad-scroll.conf",
        )
        missing = [
            path for path in required_files
            if not (self.chroot_dir / path).exists()
        ]
        if missing:
            raise BuildError(
                "Kiosk or graphical startup files are missing: "
                + ", ".join(missing)
            )

        display_manager = (
            self.chroot_dir / "etc/systemd/system/display-manager.service"
        )
        if (
            not display_manager.is_symlink()
            or os.readlink(display_manager) != "/dev/null"
        ):
            raise BuildError(
                "The display-manager alias is not masked."
            )
        gdm_service = self.chroot_dir / "etc/systemd/system/gdm3.service"
        if (
            not gdm_service.is_symlink()
            or os.readlink(gdm_service) != "/dev/null"
        ):
            raise BuildError(
                "The direct GDM service is not masked and may start another X server."
            )

        getty_unit = self.chroot_dir / "etc/systemd/system/getty@tty1.service"
        if getty_unit.is_symlink() and os.readlink(getty_unit) == "/dev/null":
            raise BuildError(
                "tty1 remains masked, so the diagnostic recovery getty cannot start."
            )
        for number in range(2, 7):
            getty_mask = (
                self.chroot_dir
                / f"etc/systemd/system/getty@tty{number}.service"
            )
            if (
                not getty_mask.is_symlink()
                or os.readlink(getty_mask) != "/dev/null"
            ):
                raise BuildError(
                    f"tty{number} must remain unavailable outside recovery mode."
                )

        enabled_service = (
            self.chroot_dir
            / "etc/systemd/system/multi-user.target.wants/kiosk.service"
        )
        if (
            not enabled_service.is_symlink()
            or os.readlink(enabled_service)
            != "/etc/systemd/system/kiosk.service"
        ):
            raise BuildError(
                "The TruWipe kiosk.service is not enabled for multi-user.target."
            )

        service = (
            self.chroot_dir / "etc/systemd/system/kiosk.service"
        ).read_text(encoding="utf-8")
        autostart = (
            self.chroot_dir / "home/kiosk/.config/openbox/autostart"
        ).read_text(encoding="utf-8")
        passwd = (self.chroot_dir / "etc/passwd").read_text(
            encoding="utf-8",
            errors="replace",
        )
        if (
            not any(line.startswith("kiosk:") for line in passwd.splitlines())
            or "ExecStart=/usr/bin/startx" not in service
            or "WantedBy=multi-user.target" not in service
            or "WorkingDirectory=/home/kiosk" not in service
            or "Environment=HOME=/home/kiosk" not in service
            or "Restart=on-failure" not in service
            or "Restart=always" in service
            or "StartLimitBurst=3" not in service
            or "RestartSec=10" not in service
            or "ConditionKernelCommandLine=!truwipe.recovery" not in service
            or "After=systemd-user-sessions.service getty@tty1.service"
            not in service
            or "Conflicts=getty@tty1.service" not in service
            or "StartLimitIntervalSec=300" not in service
            or "QT_AUTO_SCREEN_SCALE_FACTOR=0" not in service
            or "-logfile /home/kiosk/Xorg.0.log" not in service
            or "ExecStartPre=" not in service
            or "ExecStopPost=" not in service
            or "cd /opt/.phoenix/TruWipe" not in autostart
            or 'APP_LOG=/home/kiosk/truwipe.log' not in autostart
            or './TruWipe >>"$APP_LOG" 2>&1' not in autostart
            or "openbox --exit" in autostart
            or "TruWipe exit" not in autostart
            or "QT_DEBUG_PLUGINS=1" not in autostart
            or "exec openbox-session" not in (
                self.chroot_dir / "home/kiosk/.xinitrc"
            ).read_text(encoding="utf-8")
        ):
            raise BuildError(
                "The systemd-to-Xorg-to-TruWipe automatic startup chain "
                "or its kiosk account, environment, working directory, Xorg "
                "configuration or application log collection is incomplete."
            )

        self.log(
            "Automatic kiosk startup chain and graphical runtime files verified."
        )

        grub = (self.staging_dir / "boot/grub/grub.cfg").read_text(
            encoding="utf-8"
        )
        recovery_getty = (
            self.chroot_dir
            / "etc/systemd/system/getty@tty1.service.d/truwipe-recovery.conf"
        ).read_text(encoding="utf-8")
        if (
            "ConditionKernelCommandLine=truwipe.recovery" not in recovery_getty
            or "ExecStart=-/sbin/agetty --noclear %I 115200 linux"
            not in recovery_getty
            or "autologin" in recovery_getty.lower()
        ):
            raise BuildError(
                "The diagnostic tty must use an authenticated agetty login."
            )

        passwd_lines = passwd.splitlines()
        recovery_line = next(
            (
                line.split(":")
                for line in passwd_lines
                if line.startswith(f"{RECOVERY_USER}:")
            ),
            None,
        )
        shadow_file = self.chroot_dir / "etc/shadow"
        shadow_lines = shadow_file.read_text(
            encoding="utf-8",
            errors="replace",
        ).splitlines()
        kiosk_shadow = next(
            (
                line.split(":")
                for line in shadow_lines
                if line.startswith("kiosk:")
            ),
            None,
        )
        recovery_shadow = next(
            (
                line.split(":")
                for line in shadow_lines
                if line.startswith(f"{RECOVERY_USER}:")
            ),
            None,
        )
        if (
            kiosk_shadow is None
            or len(kiosk_shadow) < 2
            or not kiosk_shadow[1].startswith(("!", "*"))
            or recovery_line is None
            or len(recovery_line) < 7
            or recovery_line[6] != "/bin/bash"
            or recovery_shadow is None
            or len(recovery_shadow) < 2
            or not recovery_shadow[1]
            or recovery_shadow[1].startswith(("!", "*"))
        ):
            raise BuildError(
                "The kiosk account must remain locked and the recovery "
                "account must have a password."
            )

        group_lines = (
            self.chroot_dir / "etc/group"
        ).read_text(encoding="utf-8", errors="replace").splitlines()
        sudo_members = set()
        for line in group_lines:
            fields = line.split(":")
            if len(fields) >= 4 and fields[0] == "sudo":
                sudo_members.update(
                    member for member in fields[3].split(",") if member
                )
        if RECOVERY_USER in sudo_members:
            raise BuildError(
                "The recovery account must not belong to the sudo group."
            )

        sudoers_paths = [
            self.chroot_dir / "etc/sudoers",
            *(self.chroot_dir / "etc/sudoers.d").glob("*"),
        ]
        for sudoers_path in sudoers_paths:
            if (
                sudoers_path.is_file()
                and RECOVERY_USER in sudoers_path.read_text(
                    encoding="utf-8",
                    errors="replace",
                )
            ):
                raise BuildError(
                    "The recovery account must not have a direct sudoers rule."
                )

        if (
            'menuentry "TruWipe diagnostic (text console)"' not in grub
            or "systemd.unit=multi-user.target truwipe.recovery=1 ---" not in grub
            or grub.count("initrd /casper/initrd") < 2
        ):
            raise BuildError(
                "The text diagnostic GRUB entry is missing or does not use the same initrd."
            )

        self.log(
            "The required bundled Qt xcb plugin is present; phase 3 validates its and TruWipe's native dependencies inside the chroot."
        )

    def verify_runtime_packages(self):
        manifest = self.staging_dir / "casper/filesystem.manifest"
        if not manifest.is_file():
            raise BuildError("The generated Ubuntu package manifest is missing.")

        installed = {
            line.split(None, 1)[0]
            for line in manifest.read_text(
                encoding="utf-8",
                errors="replace",
            ).splitlines()
            if line.split(None, 1)
        }
        required = {
            "casper",
            "systemd",
            "xserver-xorg",
            "xserver-xorg-core",
            "xserver-xorg-input-all",
            "xserver-xorg-video-all",
            "xinit",
            "openbox",
            "xterm",
        }
        missing = sorted(required - installed)
        if missing:
            raise BuildError(
                "The Ubuntu runtime package manifest is missing required "
                "live-boot or graphical packages: " + ", ".join(missing)
            )

        kernel_images = [
            package
            for package in installed
            if re.fullmatch(r"linux-image-[0-9].*", package)
        ]
        if not kernel_images:
            raise BuildError(
                "The Ubuntu runtime package manifest contains no versioned kernel image."
            )

        modules_dir = self.chroot_dir / "lib/modules"
        firmware_dir = self.chroot_dir / "lib/firmware"
        if not modules_dir.is_dir() or not any(modules_dir.iterdir()):
            raise BuildError("The Ubuntu kernel module tree is missing.")
        if not firmware_dir.is_dir() or not any(firmware_dir.iterdir()):
            raise BuildError("The Ubuntu firmware tree is missing.")

        self.log(
            "Live-boot, systemd, Xorg, input/video driver, kernel and firmware "
            "package/filesystem checks passed."
        )

    def verify_staged_boot_files(self):
        grub_config = self.staging_dir / "boot/grub/grub.cfg"
        kernel = self.staging_dir / "casper/vmlinuz"
        initrd = self.staging_dir / "casper/initrd"
        is_focal = getattr(self.config, "is_focal", False)
        bios_loader = (
            self.staging_dir / "boot/grub/i386-pc/eltorito.img"
        )
        isolinux_loader = self.staging_dir / "isolinux/isolinux.bin"
        uefi_loader = (
            self.find_uefi_bootloader()
            if is_focal
            else self.staging_dir / "EFI/boot/bootx64.efi"
        )
        required = (
            (grub_config, kernel, initrd)
            if is_focal
            else (grub_config, kernel, initrd, bios_loader, uefi_loader)
        )
        missing = [str(path) for path in required if not path.is_file()]
        if is_focal and uefi_loader is None:
            missing.append(str(self.staging_dir / "EFI/BOOT/BOOTX64.EFI"))
        if is_focal and not (bios_loader.is_file() or isolinux_loader.is_file()):
            missing.append(str(isolinux_loader))
        if missing:
            raise BuildError(
                "Staged BIOS/UEFI boot files are missing: "
                + ", ".join(missing)
            )

        config = grub_config.read_text(encoding="utf-8")
        if (
            "linux /casper/vmlinuz" not in config
            or "initrd /casper/initrd" not in config
        ):
            raise BuildError(
                "GRUB does not reference the staged kernel and initrd."
            )

        run_command(
            ["grub-script-check", str(grub_config)],
            logger=self.logger,
        )

        self.log(
            "Staged GRUB syntax and bootloader files verified."
        )

    def verify_iso_grub_configuration(self, iso_path):
        """Check the GRUB script actually stored in the generated ISO."""

        with tempfile.TemporaryDirectory(
            prefix=".iso-grub-check-",
            dir=self.build_output,
        ) as check_dir:
            grub_config = Path(check_dir) / "grub.cfg"
            run_command(
                [
                    "xorriso",
                    "-osirrox",
                    "on",
                    "-indev",
                    str(iso_path),
                    "-extract",
                    "/boot/grub/grub.cfg",
                    str(grub_config),
                ],
                logger=self.logger,
            )

            if not grub_config.is_file():
                raise BuildError(
                    "The generated ISO does not contain /boot/grub/grub.cfg."
                )

            content = grub_config.read_text(encoding="utf-8")
            required_entries = (
                'menuentry "TruWipe v',
                'menuentry "TruWipe diagnostic (text console)"',
                "linux /casper/vmlinuz",
                "initrd /casper/initrd",
            )
            missing = [
                entry for entry in required_entries
                if entry not in content
            ]
            if missing:
                raise BuildError(
                    "The generated ISO GRUB config is missing expected "
                    "kiosk boot entries or kernel paths: "
                    + ", ".join(missing)
                )

            run_command(
                ["grub-script-check", str(grub_config)],
                logger=self.logger,
            )

        self.log(
            "GRUB config extracted from the generated ISO and syntax-checked."
        )

    def build_main_squashfs(self):
        self.progress(
            80,
            "Building TruWipe Ubuntu filesystem image..."
        )

        if not self.primary_casper_layer:
            raise BuildError(
                "The primary Casper filesystem layer was not identified."
            )
        final_image = self.staging_dir / self.primary_casper_layer
        final_image.parent.mkdir(parents=True, exist_ok=True)

        if final_image.exists():
            self.log(
                "Replacing the original top Casper layer with the merged TruWipe filesystem."
            )

        temporary_image = final_image.parent / (
            f".{final_image.stem}.{os.getpid()}.tmp.squashfs"
        )

        try:
            run_command(
                [
                    "mksquashfs",
                    str(self.chroot_dir),
                    str(temporary_image),
                    "-comp",
                    "xz",
                    "-b",
                    "1M",
                    "-Xbcj",
                    "x86",
                    "-noappend",
                    "-no-recovery",
                ],
                logger=self.logger,
            )

            os.replace(temporary_image, final_image)

        except Exception:
            if temporary_image.exists():
                temporary_image.unlink()
            raise

        self.log(
            f"Main SquashFS created: {final_image.stat().st_size:,} bytes"
        )

    def create_empty_casper_parent_layers(self):
        """Create valid empty SquashFS parent layers required by Casper."""

        for layer_path in self.casper_layer_paths:
            if layer_path == self.primary_casper_layer:
                continue

            image = self.staging_dir / layer_path
            if image.exists():
                raise BuildError(
                    f"Casper parent layer already exists: {image}"
                )

            image.parent.mkdir(parents=True, exist_ok=True)

            with tempfile.TemporaryDirectory(
                prefix=".empty-casper-layer-",
                dir=self.build_output,
            ) as empty_dir:
                temporary_image = image.parent / (
                    f".{image.stem}.{os.getpid()}.empty.tmp.squashfs"
                )
                try:
                    run_command(
                        [
                            "mksquashfs",
                            empty_dir,
                            str(temporary_image),
                            "-comp",
                            "xz",
                            "-b",
                            "1M",
                            "-noappend",
                            "-no-recovery",
                        ],
                        logger=self.logger,
                    )
                    os.link(temporary_image, image)
                    temporary_image.unlink()
                    self.verify_squashfs(image)
                except Exception:
                    if temporary_image.exists():
                        temporary_image.unlink()
                    raise

            self.log(
                f"Created valid empty Casper parent layer: {layer_path}"
                f" ({image.stat().st_size:,} bytes)"
            )

    # ---------------------------------------------------------
    # ISO metadata
    # ---------------------------------------------------------

    def write_filesystem_size(self):
        result = run_command(
            [
                "du",
                "-sx",
                "--block-size=1",
                str(self.chroot_dir),
            ],
            logger=self.logger,
        )

        first_field = result.stdout.strip().split()[0]

        if not first_field.isdigit():
            raise BuildError(
                "Unable to determine final filesystem size."
            )

        casper = self.staging_dir / "casper"

        (casper / "filesystem.size").write_text(
            first_field + "\n",
            encoding="utf-8",
        )

        self.log(f"Filesystem size: {first_field} bytes.")

    def write_filesystem_manifest(self):
        result = self.run_chroot(
            [
                "dpkg-query",
                "-W",
                "--showformat=${Package}\\t${Version}\\n",
            ],
            check=False,
        )

        if result.returncode != 0:
            self.log(
                "WARNING: Package manifest generation failed."
            )

        casper = self.staging_dir / "casper"

        (casper / "filesystem.manifest").write_text(
            result.stdout,
            encoding="utf-8",
        )

    def generate_md5_file(self):
        self.progress(
            87,
            "Generating ISO file checksums..."
        )

        checksum_file = self.staging_dir / "md5sum.txt"

        excluded = {
            "md5sum.txt",
            "isolinux/boot.cat",
            "isolinux/isolinux.bin",
            # xorriso patches the BIOS boot image with GRUB boot information.
            "boot/grub/i386-pc/eltorito.img",
        }

        entries = []

        for path in self.staging_dir.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue

            relative = path.relative_to(self.staging_dir).as_posix()

            if relative in excluded:
                continue

            digest = hashlib.md5()

            with path.open("rb") as file_handle:
                for chunk in iter(
                    lambda: file_handle.read(4 * 1024 * 1024),
                    b"",
                ):
                    digest.update(chunk)

            entries.append(
                f"{digest.hexdigest()}  ./{relative}"
            )

        checksum_file.write_text(
            "\n".join(sorted(entries)) + "\n",
            encoding="utf-8",
        )

        self.log(
            f"Generated checksums for {len(entries)} files."
        )

    # ---------------------------------------------------------
    # Original ISO boot metadata
    # ---------------------------------------------------------

    def get_original_boot_arguments(self):
        self.progress(
            90,
            "Reading original BIOS and UEFI boot metadata..."
        )

        result = run_command(
            [
                "xorriso",
                "-indev",
                str(self.source_iso),
                "-report_el_torito",
                "as_mkisofs",
            ],
            logger=self.logger,
        )

        arguments = []

        for line in result.stdout.splitlines():
            line = line.strip()

            if not line.startswith("-"):
                continue

            try:
                arguments.extend(shlex.split(line))
            except ValueError as error:
                raise BuildError(
                    f"Could not parse xorriso boot arguments: {line}"
                ) from error

        # Remove the original volume label. We will set our own.
        filtered = []
        index = 0

        while index < len(arguments):
            argument = arguments[index]

            if argument == "-V":
                index += 2
                continue

            filtered.append(argument)
            index += 1

        is_focal = getattr(self.config, "is_focal", False)
        required = (
            ["-b", "-e", "-c"]
            if is_focal
            else ["-b", "-e", "-c", "-append_partition", "--grub2-mbr"]
        )

        for option in required:
            if option not in filtered:
                raise BuildError(
                    f"Original ISO boot metadata is incomplete: {option}"
                )

        if is_focal:
            return filtered

        try:
            bios_position = filtered.index("-b")
            efi_position = filtered.index("-e")
            append_position = filtered.index("-append_partition")
            bios_path = filtered[bios_position + 1]
            efi_path = filtered[efi_position + 1]
            appended_partition = filtered[append_position + 1]
            appended_source = filtered[append_position + 3]
        except IndexError as error:
            raise BuildError(
                "Original ISO boot metadata contains an incomplete boot entry."
            ) from error

        if (
            bios_path != "/boot/grub/i386-pc/eltorito.img"
            or not efi_path.startswith("--interval:appended_partition_2")
            or appended_partition != "2"
            or not appended_source.startswith("--interval:local_fs:")
            or not appended_source.endswith(str(self.source_iso))
        ):
            raise BuildError(
                "Original ISO boot arguments do not reference the expected "
                "BIOS GRUB image and source ISO appended EFI partition."
            )

        return filtered

    # ---------------------------------------------------------
    # Final ISO creation
    # ---------------------------------------------------------

    def create_final_iso(self):
        self.progress(
            94,
            "Creating final bootable TruWipe ISO..."
        )

        boot_arguments = self.get_original_boot_arguments()

        temporary_output = self.output_iso.parent / (
            f".{self.output_iso.stem}.{os.getpid()}.partial.iso"
        )

        if temporary_output.exists():
            raise BuildError(
                f"Temporary ISO already exists: {temporary_output}"
            )

        command = [
            "xorriso",
            "-as",
            "mkisofs",
            "-r",
            "-V",
            "TRUWIPE_KIOSK",
            "-J",
            "-joliet-long",
        ]

        command.extend(boot_arguments)

        command.extend([
            "-o",
            str(temporary_output),
            str(self.staging_dir),
        ])

        try:
            run_command(
                command,
                logger=self.logger,
            )

            if (
                not temporary_output.is_file()
                or temporary_output.stat().st_size <= 0
            ):
                raise BuildError(
                    "xorriso did not produce a valid output file."
                )

            self.validate_final_iso_size(temporary_output)

            # Verify that xorriso can read the generated ISO and its
            # El Torito metadata before publishing the final filename.
            verification = run_command(
                [
                    "xorriso",
                    "-indev",
                    str(temporary_output),
                    "-report_el_torito",
                    "as_mkisofs",
                ],
                logger=self.logger,
            )

            # Parse the generated ISO boot report.
            verified_arguments = []

            for line in verification.stdout.splitlines():
                line = line.strip()

                if line.startswith("-"):
                    try:
                        verified_arguments.extend(shlex.split(line))
                    except ValueError as error:
                        raise BuildError(
                            "Could not parse generated ISO boot metadata."
                        ) from error

            # Both BIOS and UEFI boot entries must exist.
            is_focal = getattr(self.config, "is_focal", False)
            required_boot_options = (
                ["-b", "-e"]
                if is_focal
                else ["-b", "-e", "-append_partition", "--grub2-mbr"]
            )

            missing_options = [
                option
                for option in required_boot_options
                if option not in verified_arguments
            ]

            if missing_options:
                raise BuildError(
                    "Generated ISO boot verification failed. "
                    "Missing: " + ", ".join(missing_options)
                )

            self.verify_iso_grub_configuration(temporary_output)

            if not is_focal:
                def option_value(option):
                    try:
                        position = verified_arguments.index(option)
                        return verified_arguments[position + 1]
                    except (ValueError, IndexError) as error:
                        raise BuildError(
                            f"Generated ISO boot report has no value for {option}."
                        ) from error

                bios_path = option_value("-b")
                efi_path = option_value("-e")
                append_position = verified_arguments.index("-append_partition")
                if (
                    bios_path != "/boot/grub/i386-pc/eltorito.img"
                    or not (self.staging_dir / bios_path.lstrip("/")).is_file()
                    or not efi_path.startswith("--interval:appended_partition_2")
                    or len(verified_arguments) <= append_position + 3
                    or verified_arguments[append_position + 1] != "2"
                ):
                    raise BuildError(
                        "Generated ISO BIOS/UEFI entries do not reference the "
                        "staged BIOS image and appended EFI partition 2."
                    )

                with tempfile.TemporaryDirectory(
                    prefix=".iso-boot-image-check-",
                    dir=self.build_output,
                ) as boot_images_dir:
                    run_command(
                        [
                            "xorriso",
                            "-osirrox",
                            "on",
                            "-indev",
                            str(temporary_output),
                            "-extract_boot_images",
                            boot_images_dir,
                        ],
                        logger=self.logger,
                    )

                    extracted = Path(boot_images_dir)
                    bios_image = extracted / "eltorito_img1_bios.img"
                    efi_partition = extracted / "gpt_part2_efi.img"
                    efi_boot_image = extracted / "eltorito_img2_uefi.img"
                    required_images = (
                        bios_image,
                        efi_partition,
                        efi_boot_image,
                        extracted / "mbr_code_grub2.img",
                    )
                    missing_images = [
                        str(image.name)
                        for image in required_images
                        if not image.is_file() or image.stat().st_size == 0
                    ]
                    if missing_images:
                        raise BuildError(
                            "xorriso could not extract valid BIOS/UEFI boot data: "
                            + ", ".join(missing_images)
                        )

                    if (
                        hashlib.sha256(efi_partition.read_bytes()).digest()
                        != hashlib.sha256(efi_boot_image.read_bytes()).digest()
                    ):
                        raise BuildError(
                            "The UEFI El Torito image does not match appended GPT "
                            "partition 2."
                        )

                    efi_files = run_command(
                        [
                            "grub-fstest",
                            str(efi_partition),
                            "ls",
                            "/EFI/BOOT",
                        ],
                        logger=self.logger,
                    )
                    efi_file_names = {
                        name.lower()
                        for name in efi_files.stdout.split()
                    }
                    if not {"bootx64.efi", "grubx64.efi"}.issubset(efi_file_names):
                        raise BuildError(
                            "The appended UEFI FAT image is missing BOOTX64.EFI "
                            "or GRUBX64.EFI."
                        )

                    fat_check = run_command(
                        ["fsck.fat", "-n", str(efi_partition)],
                        logger=self.logger,
                        check=False,
                    )
                    if fat_check.returncode != 0:
                        raise BuildError(
                            "The appended UEFI FAT image failed fsck.fat validation."
                        )

            self.log(
                "Generated ISO BIOS image path, GRUB2 MBR, appended EFI "
                "partition, El Torito EFI image and FAT filesystem verified."
            )

            # Hard-link publication fails instead of overwriting
            # if another process creates the final path meanwhile.
            os.link(temporary_output, self.output_iso)
            temporary_output.unlink()

        except Exception:
            if temporary_output.exists():
                temporary_output.unlink()
            raise

        marker = self.build_output / ".last-iso-path"
        temporary_marker = self.build_output / (
            f".last-iso-path.{os.getpid()}.tmp"
        )

        temporary_marker.write_text(
            str(self.output_iso) + "\n",
            encoding="utf-8",
        )

        os.replace(temporary_marker, marker)

        self.log(
            f"Final ISO created: {self.output_iso}"
        )

    # ---------------------------------------------------------
    # Main build method
    # ---------------------------------------------------------

    def build(self):
        self.progress(
            70,
            "Starting Phase 5: Final ISO packaging..."
        )

        self.validate_environment()

        self.final_chroot_cleanup()
        self.verify_chroot_filesystem()

        self.create_staging_directory()
        self.copy_iso_boot_files()
        self.write_grub_configuration()

        self.build_main_squashfs()
        self.create_empty_casper_parent_layers()

        self.write_filesystem_size()
        self.write_filesystem_manifest()
        self.verify_staged_boot_files()
        self.verify_kiosk_startup()
        self.verify_runtime_packages()
        self.verify_truwipe_payload()
        self.verify_casper_layers()
        self.generate_md5_file()

        self.create_final_iso()

        self.progress(
            100,
            "TruWipe bootable ISO creation completed."
        )

        return self.output_iso
