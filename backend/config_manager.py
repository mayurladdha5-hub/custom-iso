from dataclasses import dataclass
from pathlib import Path
import os
import shutil


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ISO_BUILD_ROOT = PROJECT_ROOT / "iso_build" / "24-noble"
DISPOSABLE_BUILD_ROOT = Path("/var/lib/truwipe-iso-builder/builds")

REQUIRED_COMMANDS = [
    "mount",
    "umount",
    "mountpoint",
    "bwrap",
    "rsync",
    "unsquashfs",
    "mksquashfs",
    "unmkinitramfs",
    "chroot",
    "xorriso",
    "grub-script-check",
    "grub-fstest",
    "fsck.fat",
    "dpkg-query",
    "md5sum",
    "du",
    "find",
    "cp",
    "mkdir",
    "stat",
]


@dataclass
class BuildConfig:
    source_iso: Path
    truwipe_build: Path
    output_iso: Path

    aggressive_debloat: bool = True
    os_version: str = "24.04.4 LTS"

    project_root: Path = PROJECT_ROOT
    workspace: Path = ISO_BUILD_ROOT

    @property
    def is_focal(self):
        return (
            str(self.os_version).startswith("20.04")
            or self.source_iso.name.lower().startswith("ubuntu-20.04")
        )

    def __post_init__(self):
        self.source_iso = Path(self.source_iso).expanduser().resolve()
        self.truwipe_build = Path(self.truwipe_build).expanduser().resolve()
        self.output_iso = Path(self.output_iso).expanduser().resolve()
        self.project_root = Path(self.project_root).expanduser().resolve()
        self.workspace = Path(self.workspace).expanduser().resolve()

    @property
    def iso_mount(self):
        return self.workspace / "iso-mount"

    @property
    def iso_extract(self):
        return self.workspace / "iso-extract"

    @property
    def chroot_dir(self):
        return self.workspace / "edit-chroot"

    @property
    def layer_mount_base(self):
        return self.workspace / "layer-mnt"

    @property
    def merged_layer_mount(self):
        return self.workspace / "layer-merged"

    @property
    def build_output(self):
        return self.workspace / "build-output"

    @property
    def staging_dir(self):
        return self.build_output / "iso-root"

    @property
    def logs_dir(self):
        return self.workspace / "logs"


class ConfigError(Exception):
    """Raised when build configuration is invalid."""


def validate_config(config: BuildConfig):
    errors = []

    # Source ISO validation
    if not config.source_iso.is_file():
        errors.append(f"Ubuntu ISO does not exist: {config.source_iso}")
    elif config.source_iso.suffix.lower() != ".iso":
        errors.append("Selected source file must have .iso extension.")
    elif config.source_iso.stat().st_size <= 0:
        errors.append("Selected Ubuntu ISO is empty.")
    elif not (
        config.source_iso.name.lower() == "ubuntu-24.04.4-desktop-amd64.iso"
        or (
            config.source_iso.name.lower().startswith("ubuntu-20.04")
            and config.source_iso.name.lower().endswith("-desktop-amd64.iso")
        )
    ):
        errors.append(
            "Expected Ubuntu 24.04.4 or 20.04 Desktop AMD64 ISO "
            "(ubuntu-24.04.4-desktop-amd64.iso or ubuntu-20.04*-desktop-amd64.iso)."
        )

    # TruWipe build validation
    if not config.truwipe_build.is_dir():
        errors.append(
            f"TruWipe build folder does not exist: {config.truwipe_build}"
        )
    else:
        executable = config.truwipe_build / "TruWipe"

        if not executable.is_file():
            errors.append(f"TruWipe executable not found: {executable}")
        elif executable.stat().st_size <= 0:
            errors.append("TruWipe executable is empty.")

    # Output validation
    if config.output_iso.suffix.lower() != ".iso":
        errors.append("Output filename must end with .iso.")
    if config.output_iso == config.source_iso:
        errors.append("The output ISO cannot overwrite the selected source ISO.")

    output_parent = config.output_iso.parent

    if not output_parent.is_dir():
        errors.append(
            f"Output directory does not exist: {output_parent}"
        )
    elif not os.access(output_parent, os.W_OK):
        errors.append(
            f"Output directory is not writable: {output_parent}"
        )

    # Required Linux utilities
    missing = [
        command
        for command in REQUIRED_COMMANDS
        if shutil.which(command) is None
    ]

    if missing:
        errors.append(
            "Missing required system utilities: " + ", ".join(missing)
        )

    if errors:
        raise ConfigError("\n".join(errors))

    return True


def create_workspace(config: BuildConfig):
    """
    Create workspace directories without deleting existing data.
    """

    directories = [
        config.iso_mount,
        config.iso_extract,
        config.chroot_dir,
        config.layer_mount_base,
        config.merged_layer_mount,
        config.build_output,
        config.logs_dir,
    ]

    for directory in directories:
        directory.mkdir(parents=True, exist_ok=True)

    return directories
