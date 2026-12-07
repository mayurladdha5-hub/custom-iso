import hashlib
import os
import re
import shlex
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from backend.builder.common_functions import (
    BuildError,
    is_mountpoint,
    require_root,
    require_commands,
    run_command,
)


class RecompressIsoBuilder:
    """
    Phase 5:
    Finalize the Ubuntu filesystem and create the bootable TruWipe ISO.

    All build operations are implemented in Python.
    Native Linux utilities are called without shell execution.
    """

    REQUIRED_COMMANDS = [
        "chroot",
        "mksquashfs",
        "unsquashfs",
        "xorriso",
        "du",
    ]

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

    def run_chroot(self, arguments, check=True):
        command = [
            "chroot",
            str(self.chroot_dir),
            "/usr/bin/env",
            "DEBIAN_FRONTEND=noninteractive",
            "LC_ALL=C",
        ] + [str(item) for item in arguments]

        return run_command(
            command,
            logger=self.logger,
            check=check,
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

    def copy_iso_boot_files(self):
        self.progress(
            76,
            "Preserving complete Ubuntu ISO tree..."
        )

        if not self.iso_extract.is_dir():
            raise BuildError(
                "Original ISO extraction directory is missing."
            )

        shutil.copytree(
            self.iso_extract,
            self.staging_dir,
            symlinks=True,
            dirs_exist_ok=True,
        )

        source_casper = self.iso_extract / "casper"
        casper = self.staging_dir / "casper"

        if not source_casper.is_dir() or not casper.is_dir():
            raise BuildError(
                "Original ISO extraction is missing its casper directory."
            )

        for name in ("vmlinuz", "initrd", "install-sources.yaml"):
            source = source_casper / name
            if source.is_file():
                shutil.copy2(source, casper / name)

        if not (casper / "vmlinuz").is_file() or not (casper / "initrd").is_file():
            raise BuildError("Original kernel or initrd is missing.")

        required_paths = [
            self.staging_dir / "boot/grub/i386-pc/eltorito.img",
            self.staging_dir / "EFI/boot/bootx64.efi",
            self.staging_dir / "pool",
            self.staging_dir / "dists",
            casper / "minimal.squashfs",
            casper / "minimal.standard.squashfs",
            casper / "minimal.standard.live.squashfs",
        ]

        missing = [str(path) for path in required_paths if not path.exists()]
        if missing:
            raise BuildError(
                "Complete source ISO preservation check failed. Missing: "
                + ", ".join(missing)
            )

        self.log(
            "Complete original ISO tree preserved, including pool, dists, EFI, boot and Casper layers."
        )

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
            'menuentry "Try or Install Ubuntu" {\n'
            "    set gfxpayload=keep\n"
            "    linux /casper/vmlinuz --- quiet splash\n"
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

        result = run_command(
            ["unsquashfs", "-l", str(image)],
            logger=self.logger,
            check=False,
        )

        if result.returncode != 0:
            raise BuildError(
                f"SquashFS archive verification failed: {image}"
            )

        self.log(
            f"SquashFS archive verification passed: {image.name}"
        )

        return True

    def build_main_squashfs(self):
        self.progress(
            80,
            "Building TruWipe Ubuntu filesystem image..."
        )

        casper = self.staging_dir / "casper"
        final_image = (
            casper / "minimal.standard.live.squashfs"
        )

        if final_image.exists():
            self.log(
                "Replacing the original top Casper layer with the merged TruWipe filesystem."
            )

        temporary_image = casper / (
            f".minimal.standard.live.{os.getpid()}.tmp.squashfs"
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

            self.verify_squashfs(temporary_image)

            os.replace(temporary_image, final_image)

        except Exception:
            if temporary_image.exists():
                temporary_image.unlink()
            raise

        self.log(
            f"Main SquashFS created: {final_image.stat().st_size:,} bytes"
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

        required = [
            "-b",
            "-e",
            "-c",
            "-append_partition",
            "--grub2-mbr",
        ]

        for option in required:
            if option not in filtered:
                raise BuildError(
                    f"Original ISO boot metadata is incomplete: {option}"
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
            required_boot_options = [
                "-b",
                "-e",
                "-append_partition",
                "--grub2-mbr",
            ]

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

            self.log(
                "Generated ISO BIOS and UEFI boot metadata verified."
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

        self.write_filesystem_size()
        self.write_filesystem_manifest()
        self.generate_md5_file()

        self.create_final_iso()

        self.progress(
            100,
            "TruWipe bootable ISO creation completed."
        )

        return self.output_iso
