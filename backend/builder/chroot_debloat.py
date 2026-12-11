import fnmatch
import shutil
from pathlib import Path

from backend.builder.common_functions import (
    BuildError,
    require_root,
    run_command,
)


# Exact packages and package-name patterns to remove.
REMOVE_EXACT = {
    "firefox",
    "thunderbird",
    "rhythmbox",
    "totem",
    "shotwell",
    "snapd",
    "flatpak",
    "ubuntu-pro-client",
    "apport",
    "whoopsie",
    "popularity-contest",
    "ubuntu-report",
    "cloud-init",
    "cups",
    "cups-daemon",
    "cups-browsed",
    "printer-driver-gutenprint",
    "avahi-daemon",
    "modemmanager",
    "evolution-data-server",
    "gnome-shell-extension-appindicator",
    "gnome-software",
    "gnome-software-plugin-snap",
    "gnome-terminal",
    "nautilus",
    "gnome-panel",
    "gdm3",
    "ubuntu-desktop",
    "ubuntu-desktop-minimal",
    "ubuntu-session",
    "gnome-session",
    "gnome-shell",
    "gnome-control-center",
}

REMOVE_PATTERNS = [
    "libreoffice*",
]

# These packages must remain installed.
PRESERVE_PACKAGES = [
    "linux-firmware",
    "linux-image-generic",
    "linux-modules-generic",
    "linux-headers-generic",
    "casper",
    "initramfs-tools",
    "systemd",
    "udev",
    "grub-common",
    "grub-pc",
    "grub-pc-bin",
    "grub-efi-amd64",
    "grub-efi-amd64-bin",
    "xserver-xorg",
    "xserver-xorg-core",
    "xserver-xorg-input-all",
    "xserver-xorg-video-all",
    "xinit",
    "openbox",
    "network-manager",
    "network-manager-openvpn",
    "mesa-utils",
    "libdrm2",
]

PRESERVE_PATTERNS = (
    "linux-*",
    "casper*",
    "initramfs*",
    "systemd*",
    "udev*",
    "grub*",
    "xserver-xorg*",
    "xorg*",
    "xinit*",
    "openbox*",
    "network-manager*",
    "libdrm*",
    "mesa*",
    "*firmware*",
)

DIVERT_PATHS = [
    "/usr/sbin/update-initramfs",
    "/usr/sbin/update-grub",
    "/usr/sbin/grub-mkconfig",
]

UNWANTED_DIRECTORIES = [
    "usr/share/doc",
    "usr/share/man",
    "var/cache/apt/archives",
    "var/lib/apt/lists",
    "tmp",
]


class ChrootDebloatBuilder:
    """Phase 2: Remove unnecessary Ubuntu packages and clean the chroot."""

    def __init__(self, config, logger=None, progress_callback=None):
        self.config = config
        self.chroot_dir = Path(config.chroot_dir)
        self.logger = logger
        self.progress_callback = progress_callback

        self.policy_path = self.chroot_dir / "usr/sbin/policy-rc.d"
        self.policy_created = False
        self.diverted_paths = []

    def log(self, message):
        if self.logger:
            self.logger.info(message)

    def progress(self, value, message):
        self.log(message)
        if self.progress_callback:
            self.progress_callback(value, message)

    def run_chroot(self, arguments, check=True):
        """Run a native command inside the target Ubuntu filesystem."""

        return run_command(
            [
                "chroot",
                str(self.chroot_dir),
                "env",
                "DEBIAN_FRONTEND=noninteractive",
                "APT_LISTCHANGES_FRONTEND=none",
                *arguments,
            ],
            logger=self.logger,
            check=check,
        )

    def validate_chroot(self):
        if not self.chroot_dir.is_dir():
            raise BuildError(
                f"Chroot directory does not exist: {self.chroot_dir}"
            )

        for directory in ["etc", "usr", "var", "lib"]:
            if not (self.chroot_dir / directory).is_dir():
                raise BuildError(
                    f"Invalid chroot: missing /{directory}"
                )

        if not (self.chroot_dir / "usr/bin/dpkg-query").exists():
            raise BuildError(
                "dpkg-query is missing from the chroot."
            )

        if not (self.chroot_dir / "usr/bin/apt-get").exists():
            raise BuildError(
                "apt-get is missing from the chroot."
            )

    def create_policy_rc(self):
        """Create a temporary policy preventing services from starting."""

        if self.policy_path.exists() or self.policy_path.is_symlink():
            raise BuildError(
                f"Refusing to overwrite existing policy file: "
                f"{self.policy_path}"
            )

        self.policy_path.parent.mkdir(parents=True, exist_ok=True)

        # Mark ownership before writing, so cleanup handles partial creation.
        self.policy_created = True

        try:
            self.policy_path.write_text(
                "#!/bin/sh\n"
                "exit 101\n",
                encoding="utf-8",
            )
            self.policy_path.chmod(0o755)

        except Exception:
            try:
                self.remove_policy_rc()
            except Exception as cleanup_error:
                self.log(
                    f"WARNING: Could not remove partial policy file: "
                    f"{cleanup_error}"
                )
            raise

        self.log("Created chroot policy-rc.d.")

    def add_dpkg_diversions(self):
        """Temporarily divert bootloader/initramfs update commands."""

        for relative_path in DIVERT_PATHS:
            target = self.chroot_dir / relative_path.lstrip("/")

            if not target.exists():
                self.log(f"Skipping missing diversion target: {relative_path}")
                continue

            result = self.run_chroot(
                ["dpkg-divert", "--list", relative_path],
                check=False,
            )

            if result.returncode == 0 and result.stdout.strip():
                self.log(f"Already diverted: {relative_path}")
                continue

            self.run_chroot(
                [
                    "dpkg-divert",
                    "--local",
                    "--rename",
                    "--add",
                    relative_path,
                ]
            )

            self.diverted_paths.append(relative_path)
            self.log(f"Added dpkg diversion: {relative_path}")

    def restore_dpkg_diversions(self):
        """Restore all dpkg diversions created by this builder."""

        errors = []

        for relative_path in reversed(self.diverted_paths[:]):
            try:
                self.run_chroot(
                    [
                        "dpkg-divert",
                        "--local",
                        "--rename",
                        "--remove",
                        relative_path,
                    ]
                )
                self.diverted_paths.remove(relative_path)
                self.log(f"Restored dpkg diversion: {relative_path}")

            except Exception as error:
                errors.append(f"{relative_path}: {error}")

        if errors:
            raise BuildError(
                "Could not restore dpkg diversions:\\n"
                + "\\n".join(errors)
            )

    def remove_policy_rc(self):
        """Remove policy-rc.d only if this builder created it."""

        if self.policy_created:
            if self.policy_path.exists():
                self.policy_path.unlink()

            self.policy_created = False
            self.log("Removed temporary policy-rc.d.")

    def cleanup(self):
        """Restore temporary package-management configuration."""

        errors = []

        try:
            self.restore_dpkg_diversions()
        except Exception as error:
            errors.append(str(error))

        try:
            self.remove_policy_rc()
        except Exception as error:
            errors.append(str(error))

        if errors:
            raise BuildError("\\n".join(errors))

    def update_package_lists(self):
        self.progress(10, "Updating Ubuntu package lists...")
        self.run_chroot(["apt-get", "update"])

    def get_installed_packages(self):
        """Return package names whose dpkg status is installed."""

        result = self.run_chroot(
            [
                "dpkg-query",
                "-W",
                "-f=${binary:Package}\t${db:Status-Status}\n",
            ]
        )

        installed = set()

        for line in result.stdout.splitlines():
            parts = line.split("\t", 1)

            if len(parts) != 2:
                continue

            package, status = parts

            if status.strip() == "installed":
                installed.add(package.strip())

        return installed

    def select_packages_for_removal(self):
        installed = self.get_installed_packages()
        selected = set()

        for package in installed:
            base_name = package.split(":", 1)[0]

            if base_name in REMOVE_EXACT:
                selected.add(package)
                continue

            if any(
                fnmatch.fnmatchcase(base_name, pattern)
                for pattern in REMOVE_PATTERNS
            ):
                selected.add(package)

        return sorted(selected)

    def generate_removal_plan(self):
        """Generate and simulate a de-bloat removal plan without executing it."""

        packages = self.select_packages_for_removal()
        protected_conflicts = []

        for package in packages:
            if package in PRESERVE_PACKAGES:
                protected_conflicts.append(package)
            if any(fnmatch.fnmatchcase(package, pattern) for pattern in PRESERVE_PATTERNS):
                protected_conflicts.append(package)

        if protected_conflicts:
            raise BuildError(
                "Protected packages are present in the removal plan: "
                + ", ".join(sorted(set(protected_conflicts)))
            )

        plan_path = Path(self.config.workspace) / "debloat-removal-plan.txt"
        plan_path.parent.mkdir(parents=True, exist_ok=True)

        lines = ["TruWipe Stage B package removal plan", "", "Candidates:"]
        lines.extend(f"  {package}" for package in packages)
        lines.append("\nProtected package families:")
        lines.extend(f"  {item}" for item in sorted(PRESERVE_PACKAGES))
        lines.extend(f"  {item}" for item in sorted(PRESERVE_PATTERNS))

        if packages:
            simulation = self.run_chroot(
                ["apt-get", "-s", "purge", "-y", "--", *packages],
                check=False,
            )
            if simulation.returncode != 0:
                raise BuildError("APT removal simulation failed:\n" + simulation.stdout)
            simulated_removals = {
                line.split()[1]
                for line in simulation.stdout.splitlines()
                if line.startswith("Remv ") and len(line.split()) > 1
            }
            protected_removals = sorted(
                package
                for package in simulated_removals
                if package in PRESERVE_PACKAGES
                or any(
                    fnmatch.fnmatchcase(package, pattern)
                    for pattern in PRESERVE_PATTERNS
                )
            )
            if protected_removals:
                raise BuildError(
                    "APT simulation would remove protected packages: "
                    + ", ".join(protected_removals)
                )
            lines.extend(["", "APT simulation:", simulation.stdout])

            reverse_dependencies = set()
            for package in packages:
                result = self.run_chroot(
                    ["apt-cache", "rdepends", "--installed", package],
                    check=False,
                )
                if result.returncode == 0:
                    reverse_dependencies.update(
                        line.strip() for line in result.stdout.splitlines()
                        if line.strip() and not line.startswith(package)
                        and not line.startswith("Reverse Depends")
                    )
            if reverse_dependencies:
                lines.extend(["", "Reverse dependencies reported:"])
                lines.extend(f"  {item}" for item in sorted(reverse_dependencies))

            installed_size_kib = 0
            for package in packages:
                result = self.run_chroot(
                    [
                        "dpkg-query",
                        "-W",
                        "-f=${Installed-Size}",
                        package,
                    ],
                    check=False,
                )
                if result.returncode == 0 and result.stdout.strip().isdigit():
                    installed_size_kib += int(result.stdout.strip())
            lines.extend([
                "",
                "Estimated installed-size reduction for selected packages: "
                f"{installed_size_kib:,} KiB "
                f"({installed_size_kib / 1024:.1f} MiB).",
            ])

        plan_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.log(f"Generated package removal plan: {plan_path}")
        return plan_path, packages

    def purge_unwanted_packages(self):
        self.progress(25, "Identifying unnecessary Ubuntu packages...")

        packages = self.select_packages_for_removal()

        if not packages:
            self.log("No matching unwanted packages are installed.")
            return

        self.log(
            f"Purging {len(packages)} packages: "
            + ", ".join(packages)
        )

        self.progress(30, "Removing unnecessary applications and services...")

        self.run_chroot(
            ["apt-get", "purge", "-y", "--", *packages]
        )

    def remove_snap_flatpak_data(self):
        """Remove leftover Snap and Flatpak data inside the chroot."""

        paths = [
            "var/lib/snapd",
            "var/snap",
            "snap",
            "var/lib/flatpak",
            "home",
        ]

        # Do not remove /home: it may contain data needed by later phases.
        paths.remove("home")

        for relative in paths:
            target = self.chroot_dir / relative

            if target.is_symlink():
                target.unlink()
            elif target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()

    def preserve_kernel_packages(self):
        """Protect all installed kernel, module and firmware packages."""

        self.progress(45, "Preserving Linux kernel and firmware packages...")

        installed = self.get_installed_packages()

        # Identify all installed kernel-related packages.
        protected = sorted(
            package
            for package in installed
            if package.split(":", 1)[0] in PRESERVE_PACKAGES
            or any(
                fnmatch.fnmatchcase(package.split(":", 1)[0], pattern)
                for pattern in PRESERVE_PATTERNS
            )
        )

        # Require at least one versioned kernel image and modules package.
        kernel_images = [
            package for package in protected
            if fnmatch.fnmatch(package, "linux-image-[0-9]*")
        ]

        kernel_modules = [
            package for package in protected
            if fnmatch.fnmatch(package, "linux-modules-[0-9]*")
        ]

        if not kernel_images:
            raise BuildError(
                "No installed versioned Linux kernel image package found. "
                "Refusing to continue with autoremove."
            )

        if not kernel_modules:
            raise BuildError(
                "No installed versioned Linux kernel modules package found. "
                "Refusing to continue with autoremove."
            )

        self.run_chroot(
            ["apt-mark", "manual", *protected]
        )

        self.log(
            "Protected kernel-related packages: "
            + ", ".join(protected)
        )

    def autoremove_packages(self):
        self.progress(55, "Removing unused package dependencies...")

        simulation = self.run_chroot(
            ["apt-get", "-s", "autoremove", "--purge"],
            check=False,
        )
        if simulation.returncode != 0:
            raise BuildError(
                "APT autoremove simulation failed:\n" + simulation.stdout
            )

        simulated_removals = {
            line.split()[1]
            for line in simulation.stdout.splitlines()
            if line.startswith("Remv ") and len(line.split()) > 1
        }
        protected_removals = sorted(
            package
            for package in simulated_removals
            if package in PRESERVE_PACKAGES
            or any(
                fnmatch.fnmatchcase(package, pattern)
                for pattern in PRESERVE_PATTERNS
            )
        )
        if protected_removals:
            raise BuildError(
                "APT autoremove would remove protected packages: "
                + ", ".join(protected_removals)
            )

        self.run_chroot(
            ["apt-get", "autoremove", "-y", "--purge"]
        )

    def clean_locale_data(self):
        """Retain English locale data and generate en_US.UTF-8."""

        locale_root = self.chroot_dir / "usr/share/locale"

        if locale_root.is_dir():
            keep = {
                "en",
                "en_US",
                "en_US.UTF-8",
                "locale.alias",
            }

            for item in locale_root.iterdir():
                if item.name in keep:
                    continue

                if item.is_symlink() or item.is_file():
                    item.unlink()
                elif item.is_dir():
                    shutil.rmtree(item)

            self.log("Removed non-English locale data.")

        locale_gen = self.chroot_dir / "etc/locale.gen"

        if not locale_gen.is_file():
            raise BuildError("Missing /etc/locale.gen in chroot.")

        lines = locale_gen.read_text(
            encoding="utf-8",
            errors="replace",
        ).splitlines()

        updated_lines = []
        found_locale = False

        for line in lines:
            stripped = line.strip()

            if stripped.endswith("UTF-8") and (
                stripped.lstrip("#").strip().startswith("en_US ")
                or stripped.lstrip("#").strip().startswith("en_US.UTF-8")
            ):
                updated_lines.append("en_US.UTF-8 UTF-8")
                found_locale = True
            else:
                updated_lines.append(line)

        if not found_locale:
            updated_lines.append("en_US.UTF-8 UTF-8")

        locale_gen.write_text(
            "\\n".join(updated_lines) + "\\n",
            encoding="utf-8",
        )

        self.run_chroot(["locale-gen", "en_US.UTF-8"])

        self.log("Generated en_US.UTF-8 locale.")

    def clean_filesystem(self):
        self.progress(65, "Cleaning package caches and unnecessary files...")

        self.run_chroot(["apt-get", "clean"])

        cache_dir = self.chroot_dir / "var/lib/apt/lists"

        if cache_dir.is_dir():
            for item in cache_dir.iterdir():
                if item.is_symlink() or item.is_file():
                    item.unlink()
                elif item.is_dir():
                    shutil.rmtree(item)

        self.clean_locale_data()

        for relative_name in UNWANTED_DIRECTORIES:
            directory = self.chroot_dir / relative_name
            if directory.is_symlink():
                directory.unlink()
            elif directory.is_dir():
                shutil.rmtree(directory)

            if relative_name in {"usr/share/doc", "usr/share/man", "tmp"}:
                directory.mkdir(parents=True, exist_ok=True)

        tmp_dir = self.chroot_dir / "tmp"
        if tmp_dir.is_dir():
            tmp_dir.chmod(0o1777)

        # Remove temporary files without following symlinks.
        temp_dir = self.chroot_dir / "tmp"

        if temp_dir.is_dir():
            for item in temp_dir.iterdir():
                if item.is_symlink() or item.is_file():
                    item.unlink()
                elif item.is_dir():
                    shutil.rmtree(item)

    def verify_kernel_and_firmware(self):
        self.progress(85, "Verifying kernel modules and Wi-Fi firmware...")

        modules_dir = self.chroot_dir / "lib/modules"
        firmware_dir = self.chroot_dir / "lib/firmware"

        if not modules_dir.is_dir():
            raise BuildError("Kernel modules directory is missing.")

        module_versions = [
            item.name for item in modules_dir.iterdir()
            if item.is_dir()
        ]

        if not module_versions:
            raise BuildError("No Linux kernel module directories found.")

        if not firmware_dir.is_dir():
            raise BuildError("Linux firmware directory is missing.")

        iwlwifi_files = list(firmware_dir.rglob("iwlwifi*"))

        if not iwlwifi_files:
            self.log(
                "WARNING: No iwlwifi firmware files found. "
                "Wi-Fi firmware availability needs investigation."
            )
        else:
            self.log(
                f"Found {len(iwlwifi_files)} iwlwifi firmware files."
            )

        self.log(
            "Kernel module versions: " + ", ".join(module_versions)
        )

    def build(self):
        """Execute Phase 2 with cleanup on success, failure or interruption."""

        require_root()
        self.validate_chroot()

        self.progress(2, "Preparing Ubuntu chroot...")

        try:
            self.create_policy_rc()

            self.add_dpkg_diversions()
            self.update_package_lists()
            self.purge_unwanted_packages()
            self.remove_snap_flatpak_data()
            self.preserve_kernel_packages()
            self.autoremove_packages()
            self.clean_filesystem()
            self.verify_kernel_and_firmware()

        except BaseException:
            # Includes KeyboardInterrupt (Ctrl+C).
            try:
                self.cleanup()
            except Exception as cleanup_error:
                self.log(
                    f"WARNING: Phase 2 cleanup incomplete: {cleanup_error}"
                )
            raise

        else:
            # On success, cleanup errors must also fail the build.
            self.cleanup()

        self.progress(100, "Phase 2 completed successfully.")
        return True
