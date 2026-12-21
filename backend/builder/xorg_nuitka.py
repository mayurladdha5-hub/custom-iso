import os
import shutil
from pathlib import Path

from backend.builder.common_functions import (
    BuildError,
    is_mountpoint,
    require_root,
    run_command,
    run_isolated_chroot_command,
)


TRUWIPE_DESTINATION = Path("/opt/.phoenix/TruWipe")

XORG_PACKAGES = [
    "xserver-xorg",
    "xserver-xorg-input-all",
    "xserver-xorg-video-all",
    "xinit",
    "openbox",
    "x11-xserver-utils",
    "xterm",
    "curl",
    "ca-certificates",
    "libxcb-cursor0",
    "libqt6opengl6t64",
]


def xorg_packages_for_config(config):
    if getattr(config, "is_focal", False):
        return [pkg for pkg in XORG_PACKAGES if pkg != "libqt6opengl6t64"]
    return list(XORG_PACKAGES)

STORAGE_PACKAGES = [
    "nvme-cli",
    "smartmontools",
]


class XorgNuitkaBuilder:
    """
    Phase 3:
    Integrate the TruWipe Nuitka build and install the
    minimum Xorg, Openbox and storage-management packages.
    """

    def __init__(self, config, logger=None, progress_callback=None):
        self.config = config
        self.chroot_dir = Path(config.chroot_dir)
        self.truwipe_source = Path(config.truwipe_build)
        self.logger = logger
        self.progress_callback = progress_callback

        self.truwipe_destination = (
            self.chroot_dir / TRUWIPE_DESTINATION.relative_to("/")
        )

    def log(self, message):
        if self.logger:
            self.logger.info(message)

    def progress(self, value, message):
        self.log(message)

        if self.progress_callback:
            self.progress_callback(value, message)

    def run_chroot(self, arguments, check=True, share_network=False):
        """
        Execute a native command inside the target Ubuntu filesystem.
        No shell scripts are executed.
        """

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

    def validate_environment(self):
        require_root()

        if not self.chroot_dir.is_dir():
            raise BuildError(
                f"Chroot directory does not exist: {self.chroot_dir}"
            )

        required_directories = [
            self.chroot_dir / "dev",
            self.chroot_dir / "dev/pts",
            self.chroot_dir / "proc",
            self.chroot_dir / "sys",
            self.chroot_dir / "etc",
            self.chroot_dir / "usr",
        ]

        for directory in required_directories:
            if not directory.is_dir():
                raise BuildError(
                    f"Required chroot directory is missing: {directory}"
                )

        mount_paths = [
            self.chroot_dir / "dev",
            self.chroot_dir / "dev/pts",
            self.chroot_dir / "proc",
            self.chroot_dir / "sys",
        ]

        for mount_path in mount_paths:
            if is_mountpoint(mount_path):
                raise BuildError(
                    f"Host filesystem is unexpectedly mounted in the chroot: "
                    f"{mount_path}"
                )

        if not self.truwipe_source.is_dir():
            raise BuildError(
                f"TruWipe build folder does not exist: "
                f"{self.truwipe_source}"
            )

        executable = self.truwipe_source / "TruWipe"

        if not executable.is_file():
            raise BuildError(
                f"TruWipe executable not found: {executable}"
            )

        if not os.access(executable, os.R_OK):
            raise BuildError(
                f"TruWipe executable is not readable: {executable}"
            )

        if self.truwipe_destination.exists() or (
            self.truwipe_destination.is_symlink()
        ):
            raise BuildError(
                "TruWipe destination already exists. "
                "Automatic replacement is disabled: "
                f"{self.truwipe_destination}"
            )

    def copy_truwipe_build(self):
        """Copy the selected standalone Nuitka build into the chroot."""

        self.progress(10, "Copying TruWipe standalone build...")

        self.truwipe_destination.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        run_command(
            [
                "rsync",
                "-aHAX",
                "--numeric-ids",
                str(self.truwipe_source) + "/",
                str(self.truwipe_destination) + "/",
            ],
            logger=self.logger,
        )

        executable = self.truwipe_destination / "TruWipe"

        if not executable.is_file():
            raise BuildError(
                "TruWipe executable is missing after copying."
            )

        if not os.access(executable, os.X_OK):
            executable.chmod(executable.stat().st_mode | 0o111)
            self.log("Corrected executable permission only on the copied TruWipe payload.")

        if not os.access(executable, os.X_OK):
            raise BuildError(
                "TruWipe executable is not executable after isolated copy correction."
            )

        self.log(
            f"TruWipe build copied to {self.truwipe_destination}"
        )

    def enable_universe_repository(self):
        """
        Enable universe in existing Ubuntu APT source definitions.

        Supports deb822 .sources files and traditional .list files.
        Existing repository entries are preserved.
        """

        self.progress(18, "Checking Ubuntu universe repository...")

        sources_dir = self.chroot_dir / "etc/apt/sources.list.d"
        legacy_sources = self.chroot_dir / "etc/apt/sources.list"

        source_files = []

        if legacy_sources.is_file():
            source_files.append(legacy_sources)

        if sources_dir.is_dir():
            source_files.extend(sorted(sources_dir.glob("*.sources")))
            source_files.extend(sorted(sources_dir.glob("*.list")))

        changed = False
        universe_found = False

        for source_file in source_files:
            try:
                original = source_file.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as error:
                raise BuildError(
                    f"Cannot read APT source file {source_file}: {error}"
                ) from error

            lines = original.splitlines()
            updated_lines = []
            file_changed = False
            deb822_components_found = False

            for line in lines:
                stripped = line.strip()

                if (
                    source_file.suffix == ".sources"
                    and stripped.lower().startswith("components:")
                ):
                    deb822_components_found = True
                    components = stripped.split(":", 1)[1].split()

                    if "universe" not in components:
                        components.append("universe")
                        line = "Components: " + " ".join(components)
                        file_changed = True

                    universe_found = True

                elif (
                    source_file.suffix == ".list"
                    or source_file == legacy_sources
                ):
                    if stripped.startswith("#") or not stripped:
                        updated_lines.append(line)
                        continue

                    if stripped.startswith("deb "):
                        parts = stripped.split()

                        if len(parts) >= 4:
                            components = parts[3:]

                            if "universe" not in components:
                                line = line.rstrip() + " universe"
                                file_changed = True

                            universe_found = True

                updated_lines.append(line)

            if (
                source_file.suffix == ".sources"
                and not deb822_components_found
            ):
                self.log(
                    f"No Components field found in {source_file}"
                )

            if file_changed:
                source_file.write_text(
                    "\n".join(updated_lines) + "\n",
                    encoding="utf-8",
                )
                changed = True
                self.log(f"Updated APT source: {source_file}")

        if not universe_found:
            raise BuildError(
                "Could not find an existing Ubuntu APT repository "
                "where universe can be enabled. "
                "No new repository URL was invented."
            )

        if changed:
            self.log("Universe repository configuration updated.")
        else:
            self.log("Universe repository was already enabled.")

    def remove_i386_architecture(self):
        """Drop i386 metadata only after no installed i386 packages remain."""

        self.progress(25, "Checking foreign CPU architectures...")

        result = self.run_chroot(
            ["dpkg", "--print-foreign-architectures"]
        )

        architectures = [
            item.strip()
            for item in result.stdout.splitlines()
            if item.strip()
        ]

        if "i386" not in architectures:
            self.log("i386 architecture is not configured.")
            return

        if getattr(self.config, "aggressive_debloat", False):
            remaining = self.run_chroot(
                [
                    "dpkg-query",
                    "-W",
                    "-f=${binary:Package}\t${db:Status-Status}\n",
                ]
            )
            remaining_i386 = sorted(
                package
                for package, status in (
                    line.split("\t", 1)
                    for line in remaining.stdout.splitlines()
                    if "\t" in line
                )
                if status.strip() == "installed"
                and package.strip().endswith(":i386")
            )
            if remaining_i386:
                raise BuildError(
                    "Aggressive debloating's approved APT plan did not remove "
                    "all installed i386 packages; refusing an unreviewed "
                    "Phase 3 purge: " + ", ".join(remaining_i386)
                )
        else:
            remaining = self.run_chroot(
                [
                    "dpkg-query",
                    "-W",
                    "-f=${binary:Package}\t${db:Status-Status}\n",
                ],
                check=False,
            )
            remaining_i386 = sorted(
                package
                for package, status in (
                    line.split("\t", 1)
                    for line in remaining.stdout.splitlines()
                    if "\t" in line
                )
                if status.strip() == "installed"
                and package.strip().endswith(":i386")
            )
            if remaining_i386:
                raise BuildError(
                    "The legacy Phase 3 i386 purge is disabled. Include these "
                    "packages in the approved debloat plan: "
                    + ", ".join(remaining_i386)
                )

        self.run_chroot(
            ["dpkg", "--remove-architecture", "i386"]
        )

        self.log("i386 architecture removal completed.")

    def update_package_lists(self):
        self.progress(35, "Updating Ubuntu package lists...")

        self.run_chroot([
            "apt-get",
            "update",
        ], share_network=True)

    def select_compositor(self):
        """Select picom, or fall back to compton."""

        self.progress(43, "Checking available compositor...")

        for package in ("picom", "compton"):
            result = self.run_chroot(
                ["apt-cache", "show", package],
                check=False,
            )

            if result.returncode == 0 and result.stdout.strip():
                self.log(f"Selected compositor: {package}")
                return package

        raise BuildError(
            "Neither picom nor compton is available in APT."
        )

    def install_packages(self, compositor):
        self.progress(50, "Installing Xorg and kiosk packages...")

        packages = xorg_packages_for_config(self.config) + [compositor]

        self.run_chroot(
            [
                "apt-get",
                "--download-only",
                "install",
                "--no-install-recommends",
                "--no-upgrade",
                "-y",
            ] + packages,
            share_network=True,
        )

        self.run_chroot(
            [
                "apt-get",
                "--no-download",
                "install",
                "--no-install-recommends",
                "--no-upgrade",
                "-y",
            ] + packages
        )

        self.progress(68, "Installing storage-management utilities...")

        self.run_chroot(
            [
                "apt-get",
                "--download-only",
                "install",
                "--no-install-recommends",
                "--no-upgrade",
                "-y",
            ] + STORAGE_PACKAGES,
            share_network=True,
        )

        self.run_chroot(
            [
                "apt-get",
                "--no-download",
                "install",
                "--no-install-recommends",
                "--no-upgrade",
                "-y",
            ] + STORAGE_PACKAGES
        )

    def verify_storage_utilities(self):
        self.progress(76, "Verifying storage utilities...")

        for executable in ("nvme", "smartctl"):
            self.run_chroot([
                "which",
                executable,
            ])

    def configure_smartd(self):
        """Disable smartd and prevent it from starting automatically."""

        self.progress(81, "Configuring SMART monitoring service...")

        self.run_chroot(
            ["systemctl", "disable", "smartd.service"],
            check=False,
        )

        smartd_path = (
            self.chroot_dir / "etc/systemd/system/smartd.service"
        )

        if smartd_path.exists() or smartd_path.is_symlink():
            if (
                smartd_path.is_symlink()
                and os.readlink(smartd_path) == "/dev/null"
            ):
                self.log("smartd.service is already masked.")
                return

            raise BuildError(
                "Cannot safely replace existing smartd.service path: "
                f"{smartd_path}"
            )

        smartd_path.symlink_to("/dev/null")

    def check_legacy_intel_driver(self):
        """Refuse to remove a driver outside the approved package plan."""

        self.progress(85, "Checking legacy Intel graphics driver...")

        result = self.run_chroot(
            [
                "dpkg-query",
                "-W",
                "-f=${Status}",
                "xserver-xorg-video-intel",
            ],
            check=False,
        )

        if "install ok installed" in result.stdout:
            raise BuildError(
                "Automatic removal of xserver-xorg-video-intel is disabled. "
                "Review it through the approved debloat plan if removal is needed."
            )
        else:
            self.log("Legacy Intel Xorg driver is not installed.")

    def check_truwipe_dependencies(self):
        """Validate the ELF executable and bundled native dependencies in the chroot."""

        self.progress(90, "Checking TruWipe executable dependencies...")

        if not self.truwipe_destination.is_dir():
            raise BuildError("TruWipe destination directory is missing.")

        executable = self.truwipe_destination / "TruWipe"
        if not executable.is_file():
            raise BuildError("The actual TruWipe ELF executable is missing.")

        plugin_root = self.truwipe_destination / "PySide6" / "qt-plugins" / "platforms"
        if not plugin_root.is_dir():
            raise BuildError(
                f"Bundled Qt platform plugin directory is missing: {plugin_root}"
            )

        expected_plugins = [
            plugin_root / "libqxcb.so",
            plugin_root / "libqminimal.so",
            plugin_root / "libqoffscreen.so",
        ]
        missing_plugins = [str(plugin) for plugin in expected_plugins if not plugin.is_file()]
        if missing_plugins:
            raise BuildError(
                "Required Qt platform plugins are missing: " + ", ".join(missing_plugins)
            )
        elf_candidates = [executable, *expected_plugins]

        is_focal = getattr(self.config, "is_focal", False)
        for candidate in sorted(self.truwipe_destination.rglob("*.so")):
            if is_focal and "egldeviceintegrations" in candidate.parts:
                continue
            elf_candidates.append(candidate)

        library_paths = [
            "/opt/.phoenix/TruWipe",
            "/opt/.phoenix/TruWipe/xcb_libs",
            "/opt/.phoenix/TruWipe/PySide6",
            "/opt/.phoenix/TruWipe/PySide6/Qt/lib",
        ]
        library_path = ":".join(
            path for path in library_paths
            if (self.chroot_dir / path.lstrip("/")).is_dir()
        )

        checked = 0
        missing_dependencies = []
        ldd_failures = []

        for candidate in sorted(set(elf_candidates), key=str):
            relative = candidate.relative_to(self.chroot_dir)
            result = self.run_chroot(
                [
                    "env",
                    f"LD_LIBRARY_PATH={library_path}",
                    "ldd",
                    "/" + relative.as_posix(),
                ],
                check=False,
            )

            if result.returncode != 0:
                ldd_failures.append(
                    f"/{relative.as_posix()}: ldd exit {result.returncode}"
                )
                continue

            for line in result.stdout.splitlines():
                if "not found" in line:
                    missing_dependencies.append(
                        f"/{relative.as_posix()}: {line.strip()}"
                    )

            checked += 1

        if ldd_failures:
            raise BuildError(
                "ldd could not validate one or more TruWipe ELF dependencies:\n"
                + "\n".join(ldd_failures)
            )

        if missing_dependencies:
            raise BuildError(
                "Missing TruWipe or bundled Python/Qt libraries:\n"
                + "\n".join(sorted(set(missing_dependencies)))
            )

        self.log(
            f"TruWipe dependency validation passed for {checked} ELF files."
        )

    def clean_apt_cache(self):
        self.progress(96, "Cleaning package cache...")

        self.run_chroot(["apt-get", "clean"])

        lists_dir = self.chroot_dir / "var/lib/apt/lists"

        if lists_dir.is_dir():
            for item in lists_dir.iterdir():
                if item.is_dir() and not item.is_symlink():
                    shutil.rmtree(item)
                elif item.is_file() or item.is_symlink():
                    item.unlink()

    def build(self):
        """
        Execute Phase 3.

        This performs real chroot package installation and file copying.
        It does not execute any shell build script.
        """

        self.validate_environment()

        self.progress(5, "Phase 3 environment validated...")

        self.copy_truwipe_build()
        self.enable_universe_repository()
        self.update_package_lists()

        compositor = self.select_compositor()
        self.install_packages(compositor)

        self.verify_storage_utilities()
        self.configure_smartd()
        self.check_truwipe_dependencies()
        self.clean_apt_cache()

        self.progress(100, "Phase 3 completed successfully.")

        return True
