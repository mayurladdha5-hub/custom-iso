import fnmatch
import hashlib
import json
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
from backend.builder.debloat_workspace import (
    DEBLOAT_VERIFIED_MARKER,
    POST_INVENTORY,
    SNAPSHOT_COMPLETE_MARKER,
    SNAPSHOT_DIRECTORY,
    TRANSACTION_EVIDENCE,
    create_recoverable_snapshot,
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
    "ubuntu-advantage-tools",
    "apport",
    "whoopsie",
    "popularity-contest",
    "ubuntu-report",
    "update-manager-core",
    "python3-update-manager",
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
    "nautilus",
    "network-manager-gnome",
    "gnome-panel",
    "gdm3",
    "ubuntu-desktop",
    "ubuntu-desktop-minimal",
    "ubuntu-session",
    "gnome-session",
    "gnome-shell",
    "gnome-control-center",
    "yelp",
    "ubuntu-wallpapers",
    "ubuntu-wallpapers-noble",
}

REMOVE_PATTERNS = [
    "libreoffice*",
    "mythes-*",
    "hunspell-*",
    "hyphen-*",
]

# apt-get has no mode that accepts an approved removal closure while refusing
# every additional removal selected by a later solver run. --no-remove aborts
# when any removal is requested, including the removals the user approved.
APT_EXACT_TRANSACTION_ENFORCEMENT = True
# Bubblewrap isolates host devices, processes, and sysfs, and privileged
# runtime isolation checks passed on a disposable edit-chroot.
DEBLOAT_HOST_ISOLATION_ENFORCEMENT = True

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
    "python3",
    "python3-minimal",
    "python3-apt",
    "python3.12",
    "python3.12-minimal",
    "libpython3-stdlib",
    "libpython3.12-stdlib",
    "libpython3.12-minimal",
    "wpasupplicant",
    "wireless-regdb",
    "rfkill",
    "bluez",
    "libbluetooth3",
    "udisks2",
    "libudisks2-0",
    "libblockdev-nvme3",
    "libnvme1t64",
    "nvme-cli",
    "smartmontools",
    "usbutils",
    "util-linux",
    "polkitd",
    "curl",
    "ca-certificates",
    "tzdata",
    "mesa-utils",
    "libdrm2",
    "x11-xserver-utils",
    "xterm",
]

PRESERVE_PATTERNS = (
    "linux-*",
    "*firmware*",
    "casper*",
    "initramfs*",
    "systemd*",
    "udev*",
    "libudev*",
    "grub*",
    "xserver-xorg*",
    "xorg*",
    "xinit*",
    "openbox*",
    "network-manager",
    "network-manager-openvpn",
    "libnm*",
    "wpa*",
    "wireless-*",
    "rfkill*",
    "bluez-obexd",
    "bluetooth*",
    "libbluetooth*",
    "udisks*",
    "libudisks*",
    "libblockdev*",
    "libnvme*",
    "nvme-*",
    "smartmontools*",
    "usbutils*",
    "util-linux*",
    "polkit*",
    "curl*",
    "ca-certificates*",
    "tzdata*",
    "libdrm*",
    "mesa*",
    "libgl*",
    "libegl*",
    "libgbm*",
    "nvidia-*",
    "libnvidia-*",
    "nouveau*",
    "libqt6*",
    "libxcb*",
    "libx11*",
    "libxkbcommon*",
    "libwayland*",
    "libfontconfig*",
    "fontconfig*",
    "libfreetype*",
    "libharfbuzz*",
    "libicu*",
    "libssl*",
    "zlib1g*",
    "libffi*",
    "libpng*",
    "libjpeg*",
    "libtiff*",
    "libexpat1*",
    "libstdc++6",
    "libgcc-s1",
    "libatomic1",
    "libgssapi-krb5*",
    "libcups2*",
    "libgtk-3*",
    "libgdk-3*",
    "libcairo*",
    "libpango*",
    "libatk*",
    "libgdk-pixbuf*",
    "libinput*",
    "libevdev*",
    "libasound2*",
    "libpulse*",
    "python3.12*",
    "libpython3.12*",
    "libglib2.0*",
    "libdbus*",
    "e2fsprogs",
    "dosfstools",
    "ntfs-3g",
    "exfatprogs",
    "btrfs-progs",
    "xfsprogs",
)

DIVERT_PATHS = [
    "/usr/sbin/update-initramfs",
    "/usr/sbin/update-grub",
    "/usr/sbin/grub-mkconfig",
]

UNWANTED_DIRECTORIES = [
    "var/cache/apt/archives",
    "var/lib/apt/lists",
    "tmp",
]


class ChrootDebloatBuilder:
    """Phase 2: Remove unnecessary Ubuntu packages and clean the chroot."""

    def __init__(
        self,
        config,
        logger=None,
        progress_callback=None,
        approval_callback=None,
    ):
        self.config = config
        self.chroot_dir = Path(config.chroot_dir)
        self.logger = logger
        self.progress_callback = progress_callback
        self.approval_callback = approval_callback

        self.policy_path = self.chroot_dir / "usr/sbin/policy-rc.d"
        self.policy_created = False
        self.diverted_paths = []
        self.removal_plan = None
        self.firmware_inventory = None
        self._approved_plan_hash = None
        self._transaction_started = False

    def log(self, message):
        if self.logger:
            self.logger.info(message)

    def progress(self, value, message):
        self.log(message)
        if self.progress_callback:
            self.progress_callback(value, message)

    def run_chroot(self, arguments, check=True, share_network=False):
        """Run a native command inside the target Ubuntu filesystem."""

        return run_isolated_chroot_command(
            self.chroot_dir,
            [
                "/usr/bin/env",
                "DEBIAN_FRONTEND=noninteractive",
                "APT_LISTCHANGES_FRONTEND=none",
                *arguments,
            ],
            logger=self.logger,
            check=check,
            share_network=share_network,
        )

    def require_debloat_approval(self):
        if not getattr(self.config, "aggressive_debloat", False):
            raise BuildError(
                "Aggressive debloating is disabled."
            )
        if (
            self.removal_plan is None
            or not self._approved_plan_hash
            or self._approved_plan_hash != self.removal_plan.get("plan_hash")
        ):
            raise BuildError(
                "No matching, explicitly approved debloat plan is available."
            )
        if not APT_EXACT_TRANSACTION_ENFORCEMENT:
            raise BuildError(
                "Aggressive package removal is disabled because APT cannot "
                "enforce the exact previously approved removal set. No "
                "package purge was started."
            )
        if not DEBLOAT_HOST_ISOLATION_ENFORCEMENT:
            raise BuildError(
                "Aggressive package removal is disabled until privileged "
                "Bubblewrap host-isolation checks pass. No package purge "
                "was started."
            )

    def require_debloat_enabled(self):
        if not getattr(self.config, "aggressive_debloat", False):
            raise BuildError("Aggressive debloating is disabled.")
        if not APT_EXACT_TRANSACTION_ENFORCEMENT:
            raise BuildError(
                "Aggressive package removal is unavailable: APT cannot "
                "enforce the exact approved removal set. No package purge "
                "will be executed."
            )
        if not DEBLOAT_HOST_ISOLATION_ENFORCEMENT:
            raise BuildError(
                "Aggressive package removal is unavailable until privileged "
                "Bubblewrap host-isolation checks pass."
            )

    def mark_workspace_failed(self, error):
        workspace = Path(self.config.workspace)
        workspace.mkdir(parents=True, exist_ok=True)
        marker = workspace / "DEBLOAT_FAILED"
        try:
            with marker.open("x", encoding="utf-8") as marker_file:
                marker_file.write(
                    "APT transaction did not complete safely.\n"
                    f"Reason: {error}\n"
                    "Do not reuse this workspace or chroot.\n"
                )
        except FileExistsError:
            pass
        except OSError as marker_error:
            self.log(
                f"CRITICAL: Could not write failed-workspace marker: "
                f"{marker_error}"
            )
        self.log(
            "Workspace marked unusable after an incomplete debloat "
            f"transaction: {workspace}"
        )

    def mark_workspace_verified(self):
        """Mark the disposable root eligible for later build phases."""
        records = self.get_installed_safety_metadata()
        if self.removal_plan is not None:
            self.validate_post_transaction_inventory(
                self.removal_plan["payload"]["installed_packages"],
                self.removal_plan["payload"]["removal_packages"],
                records,
            )
        inventory = {
            package: {
                "version": entry["version"],
                "architecture": entry["architecture"],
            }
            for package, entry in sorted(records.items())
        }
        workspace = Path(self.config.workspace)
        post_inventory = workspace / POST_INVENTORY
        with post_inventory.open("x", encoding="utf-8") as inventory_file:
            json.dump(inventory, inventory_file, indent=2, sort_keys=True)
            inventory_file.write("\n")
        digest = hashlib.sha256(post_inventory.read_bytes()).hexdigest()
        transaction = workspace / TRANSACTION_EVIDENCE
        transaction_digest = hashlib.sha256(transaction.read_bytes()).hexdigest()
        verified = workspace / DEBLOAT_VERIFIED_MARKER
        with verified.open("x", encoding="utf-8") as marker_file:
            marker_file.write(
                f"post_inventory_sha256={digest}\n"
                f"transaction_evidence_sha256={transaction_digest}\n"
            )
        self.log("Disposable debloat workspace passed package-state verification.")

    def write_transaction_evidence(
        self,
        apt_output,
        initial_inventory,
        actual_inventory,
        expected_removals,
    ):
        """Persist observed APT output and complete before/after dpkg state."""
        before = {
            package: {
                "version": item["version"],
                "architecture": item["architecture"],
            }
            for package, item in sorted(initial_inventory.items())
        }
        after = {
            package: {
                "version": item["version"],
                "architecture": item["architecture"],
            }
            for package, item in sorted(actual_inventory.items())
        }
        before_names = set(before)
        after_names = set(after)
        shared = before_names & after_names
        document = {
            "schema": 1,
            "approved_plan_hash": self._approved_plan_hash,
            "apt_output": apt_output or "",
            "approved_removals": sorted(expected_removals),
            "observed_removals": sorted(before_names - after_names),
            "observed_installations": sorted(after_names - before_names),
            "observed_upgrades": sorted(
                package
                for package in shared
                if before[package] != after[package]
            ),
            "before": before,
            "after": after,
        }
        evidence = Path(self.config.workspace) / TRANSACTION_EVIDENCE
        with evidence.open("x", encoding="utf-8") as evidence_file:
            json.dump(document, evidence_file, indent=2, sort_keys=True)
            evidence_file.write("\n")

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

        source_iso = Path(self.config.source_iso)
        truwipe_build = Path(self.config.truwipe_build)
        executable = truwipe_build / "TruWipe"
        if not source_iso.is_file() or source_iso.stat().st_size <= 0:
            raise BuildError(f"Source ISO is missing or empty: {source_iso}")
        if not truwipe_build.is_dir():
            raise BuildError(f"TruWipe payload is missing: {truwipe_build}")
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise BuildError(
                f"TruWipe executable is missing or not executable: {executable}"
            )

        installed = self.get_installed_packages()
        self.verify_phase2_system_support(installed)

    def create_workspace_snapshot(self):
        """Preserve the extracted root before package metadata or files change."""
        workspace = Path(self.config.workspace)
        snapshot = workspace / SNAPSHOT_DIRECTORY
        for relative in ("dev", "dev/pts", "proc", "sys"):
            mount_path = self.chroot_dir / relative
            if is_mountpoint(mount_path):
                raise BuildError(
                    "Refusing to snapshot an Ubuntu root with host filesystems "
                    f"mounted inside it: {mount_path}"
                )

        try:
            create_recoverable_snapshot(
                self.chroot_dir,
                snapshot,
                lambda command: run_command(command, logger=self.logger),
            )
            installed = self.get_installed_packages()
            self.write_preflight_inventory(installed)
            inventory_path = workspace / "debloat-preflight-packages.txt"
            inventory_hash = hashlib.sha256(
                inventory_path.read_bytes()
            ).hexdigest()
            marker = workspace / SNAPSHOT_COMPLETE_MARKER
            with marker.open("x", encoding="utf-8") as marker_file:
                marker_file.write(
                    f"snapshot={SNAPSHOT_DIRECTORY}\n"
                    f"package_inventory_sha256={inventory_hash}\n"
                )
        except BaseException as error:
            self.mark_workspace_failed(
                f"Could not create or verify the pre-debloat snapshot: {error}"
            )
            raise

    def verify_workspace_snapshot(self):
        workspace = Path(self.config.workspace)
        snapshot = workspace / SNAPSHOT_DIRECTORY
        marker = workspace / SNAPSHOT_COMPLETE_MARKER
        inventory = workspace / "debloat-preflight-packages.txt"
        snapshot_status = snapshot / "var/lib/dpkg/status"
        if not all(path.is_file() if path != snapshot else path.is_dir() for path in (
            snapshot, marker, inventory, snapshot_status
        )):
            raise BuildError(
                "Aggressive debloating requires a complete recoverable "
                "filesystem snapshot and package inventory."
            )
        marker_text = marker.read_text(encoding="utf-8")
        expected_hash = hashlib.sha256(inventory.read_bytes()).hexdigest()
        if f"package_inventory_sha256={expected_hash}\n" not in marker_text:
            raise BuildError(
                "The saved pre-debloat package inventory does not match its "
                "snapshot completion marker."
            )

    def verify_phase2_system_support(self, installed):
        """Check only boot, kernel, firmware, network and system baseline."""

        installed_names = {
            self.package_name(package) for package in installed
        }
        required_packages = {
            "casper",
            "systemd",
            "udev",
            "linux-firmware",
            "network-manager",
            "network-manager-openvpn",
            "wpasupplicant",
            "udisks2",
            "util-linux",
        }
        missing = sorted(required_packages - installed_names)
        if missing:
            raise BuildError(
                "The source Ubuntu image is missing required Phase 2 "
                "baseline packages: " + ", ".join(missing)
            )
        self.verify_kernel_and_firmware(installed)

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
        self.run_chroot(
            ["apt-get", "update"],
            share_network=True,
        )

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

    def get_installed_package_versions(self):
        result = self.run_chroot(
            [
                "dpkg-query",
                "-W",
                "-f=${binary:Package}\t${Version}\t${Architecture}\t${db:Status-Status}\n",
            ]
        )
        entries = []
        for line in result.stdout.splitlines():
            fields = line.split("\t", 3)
            if len(fields) == 4 and fields[3].strip() == "installed":
                entries.append(tuple(field.strip() for field in fields[:3]))
        if not entries:
            raise BuildError(
                "Could not record installed package names and versions."
            )
        return sorted(entries)

    @staticmethod
    def package_name(package):
        return package.split(":", 1)[0]

    @classmethod
    def is_protected_package(cls, package):
        name = cls.package_name(package)
        return (
            name in PRESERVE_PACKAGES
            or any(
                fnmatch.fnmatchcase(name, pattern)
                for pattern in PRESERVE_PATTERNS
            )
        )

    @staticmethod
    def parse_removals(output):
        removals = set()
        for line in output.splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[0] in {"Remv", "Purg"}:
                removals.add(fields[1])
        return removals

    @staticmethod
    def parse_installations(output):
        installations = set()
        for line in output.splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[0] == "Inst":
                installations.add(fields[1])
        return installations

    @classmethod
    def resolve_package_identifier(cls, package, installed_metadata):
        """Map APT's optional architecture suffix to dpkg-query's exact key."""
        if package in installed_metadata:
            return package
        name, separator, architecture = package.partition(":")
        candidates = [
            installed_name
            for installed_name, record in installed_metadata.items()
            if cls.package_name(installed_name) == name
            and (not separator or record.get("architecture") == architecture)
        ]
        if len(candidates) != 1:
            raise BuildError(
                f"APT transaction package identity is missing or ambiguous: {package}"
            )
        return candidates[0]

    @staticmethod
    def validate_actual_removals(expected, actual):
        expected = set(expected)
        actual = set(actual)
        if actual != expected:
            raise BuildError(
                "APT removed a package set different from the approved "
                "simulation. Expected: "
                + ", ".join(sorted(expected))
                + "; actual: "
                + ", ".join(sorted(actual))
            )

    @staticmethod
    def validate_installed_snapshot(expected, actual):
        """Reject package-set, version, or architecture drift since approval."""
        expected_records = {
            package: (record.get("version"), record.get("architecture"))
            for package, record in expected.items()
        }
        actual_records = {
            package: (record.get("version"), record.get("architecture"))
            for package, record in actual.items()
        }
        if expected_records != actual_records:
            changed = sorted(
                package
                for package in set(expected_records) | set(actual_records)
                if expected_records.get(package) != actual_records.get(package)
            )
            raise BuildError(
                "Installed package set, versions, or architectures changed "
                "after approval; refusing execution. Changed: "
                + ", ".join(changed)
            )

    @staticmethod
    def validate_post_transaction_inventory(initial, expected_removals, actual):
        """Require the resulting dpkg inventory to equal the approved closure."""
        expected = {
            package: (entry.get("version"), entry.get("architecture"))
            for package, entry in initial.items()
            if package not in set(expected_removals)
        }
        observed = {
            package: (entry.get("version"), entry.get("architecture"))
            for package, entry in actual.items()
        }
        if expected != observed:
            changed = sorted(
                package
                for package in set(expected) | set(observed)
                if expected.get(package) != observed.get(package)
            )
            raise BuildError(
                "Actual package state differs from the approved transaction; "
                "the disposable workspace is unverified. Changed: "
                + ", ".join(changed)
            )

    def write_preflight_inventory(self, installed):
        workspace = Path(self.config.workspace)
        workspace.mkdir(parents=True, exist_ok=True)
        inventory_path = workspace / "debloat-preflight-packages.txt"
        if inventory_path.exists():
            raise BuildError(
                f"Refusing to overwrite preflight inventory: {inventory_path}"
            )

        entries = self.get_installed_package_versions()
        protected = sorted(
            package for package in installed
            if self.is_protected_package(package)
        )
        lines = [
            "TruWipe Phase 2 preflight package inventory",
            "",
            "Installed packages and versions:",
            *(f"  {package}\t{version}\t{architecture}" for package, version, architecture in entries),
            "",
            "Installed protected packages:",
            *(f"  {package}" for package in protected),
        ]
        inventory_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.log(f"Recorded Phase 2 package inventory: {inventory_path}")

    def select_packages_for_removal(self, installed=None):
        if installed is None:
            installed = self.get_installed_packages()
        selected = set()

        for package in installed:
            base_name = package.split(":", 1)[0]

            if package.endswith(":i386"):
                if (
                    getattr(self.config, "aggressive_debloat", False)
                    and not self.is_protected_package(package)
                ):
                    selected.add(package)
                continue

            if base_name in REMOVE_EXACT:
                if not self.is_protected_package(package):
                    selected.add(package)
                continue

            if (
                any(fnmatch.fnmatchcase(base_name, pattern) for pattern in REMOVE_PATTERNS)
                and not self.is_protected_package(package)
            ):
                selected.add(package)

        return sorted(selected)

    @staticmethod
    def hash_plan_payload(payload):
        canonical = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def get_installed_safety_metadata(self):
        result = self.run_chroot(
            [
                "dpkg-query",
                "-W",
                "-f=${binary:Package}\t${Version}\t${Architecture}\t"
                "${Installed-Size}\t${Essential}\t${Protected}\t"
                "${db:Status-Status}\n",
            ],
            check=False,
        )
        if result.returncode != 0:
            raise BuildError(
                "Could not read installed package safety metadata, including "
                "Essential and Protected fields:\n"
                + (result.stdout or "")
                + (result.stderr or "")
            )

        metadata = {}
        for line in result.stdout.splitlines():
            fields = line.split("\t", 6)
            if len(fields) != 7:
                raise BuildError(
                    "Incomplete dpkg package safety metadata; refusing to "
                    "approve removals."
                )
            package, version, architecture, size, essential, protected, status = (
                field.strip() for field in fields
            )
            if status != "installed":
                continue
            if not package or not version or not architecture or not size.isdigit():
                raise BuildError(
                    f"Incomplete installed package metadata for {package!r}."
                )
            metadata[package] = {
                "version": version,
                "architecture": architecture,
                "installed_size_kib": int(size),
                "essential": essential.lower() == "yes",
                "protected": protected.lower() == "yes",
            }
        if not metadata:
            raise BuildError("No installed package safety metadata was returned.")
        return metadata

    def mark_protected_packages_manual(self, installed=None):
        """Prevent apt autoremove from selecting installed protected packages."""
        if installed is None:
            installed = self.get_installed_packages()
        protected = sorted(
            package for package in installed
            if self.is_protected_package(package)
        )
        if not protected:
            return
        self.run_chroot(["apt-mark", "manual", "--", *protected])

    def create_removal_plan(self):
        """Ask APT for the full purge/autoremove closure and validate it."""

        metadata = self.get_installed_safety_metadata()
        installed = set(metadata)
        selected = self.select_packages_for_removal(installed)
        protected_candidates = sorted(
            package
            for package in installed
            if (
                (
                    getattr(
                        getattr(self, "config", None),
                        "aggressive_debloat",
                        False,
                    )
                    and package.endswith(":i386")
                )
                or self.package_name(package) in REMOVE_EXACT
                or any(
                    fnmatch.fnmatchcase(self.package_name(package), pattern)
                    for pattern in REMOVE_PATTERNS
                )
            )
            and self.is_protected_package(package)
        )
        simulation_output = ""
        removals = set()
        installations = set()
        if selected:
            simulation = self.run_chroot(
                [
                    "apt-get",
                    "-s",
                    "purge",
                    "--autoremove",
                    "--no-upgrade",
                    "-y",
                    "--",
                    *selected,
                ],
                check=False,
            )
            # run_command() merges stderr into stdout and returns stderr=None.
            simulation_output = simulation.stdout or ""
            if simulation.returncode != 0:
                raise BuildError(
                    "APT purge/autoremove simulation failed:\n"
                    + simulation_output
                )
            removals = {
                self.resolve_package_identifier(package, metadata)
                for package in self.parse_removals(simulation.stdout)
            }
            installations = self.parse_installations(simulation.stdout)
            missing_candidates = set(selected) - removals
            if missing_candidates:
                raise BuildError(
                    "APT did not include every selected package in its "
                    "removal plan: " + ", ".join(sorted(missing_candidates))
                )

        uninstalled = sorted(removals - installed)
        if uninstalled:
            raise BuildError(
                "APT proposed removing packages not reported installed by "
                "dpkg-query: " + ", ".join(uninstalled)
            )

        essential_removals = sorted(
            package for package in removals
            if metadata[package]["essential"]
        )
        protected_removals = sorted(
            package for package in removals
            if (
                metadata[package]["protected"]
                or self.is_protected_package(package)
            )
        )
        payload = {
            "schema": 1,
            "selected_packages": sorted(selected),
            "installation_packages": sorted(installations),
            "protected_candidates": protected_candidates,
            "removal_packages": sorted(removals),
            "installed_packages": {
                package: {
                    "version": entry["version"],
                    "architecture": entry["architecture"],
                    "essential": entry["essential"],
                    "protected": entry["protected"],
                }
                for package, entry in sorted(metadata.items())
            },
            "installed_size_kib": {
                package: metadata[package]["installed_size_kib"]
                for package in sorted(removals)
            },
        }
        plan_hash = self.hash_plan_payload(payload)
        total_size_kib = sum(payload["installed_size_kib"].values())
        return {
            "payload": payload,
            "plan_hash": plan_hash,
            "simulation_output": simulation_output,
            "estimated_savings_kib": total_size_kib,
            "essential_removals": essential_removals,
            "protected_removals": protected_removals,
            "installation_packages": sorted(installations),
            "essential_check": (
                "failed" if essential_removals else "passed"
            ),
            "protected_check": (
                "failed" if protected_removals else "passed"
            ),
            "safe_to_execute": (
                not essential_removals
                and not protected_removals
                and not installations
            ),
        }

    def persist_removal_plan(self, plan):
        workspace = Path(self.config.workspace)
        workspace.mkdir(parents=True, exist_ok=True)
        plan_path = workspace / f"debloat-removal-plan-{plan['plan_hash']}.json"
        document = {
            **plan,
            "plan_path": str(plan_path),
        }
        if plan_path.exists():
            try:
                existing = json.loads(plan_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                raise BuildError(
                    f"Existing APT plan is unreadable: {plan_path}: {error}"
                ) from error
            if (
                existing.get("plan_hash") != plan["plan_hash"]
                or self.hash_plan_payload(existing.get("payload"))
                != plan["plan_hash"]
            ):
                raise BuildError(
                    f"Existing APT plan does not match its hash: {plan_path}"
                )
        else:
            with plan_path.open("x", encoding="utf-8") as plan_file:
                json.dump(document, plan_file, indent=2, sort_keys=True)
                plan_file.write("\n")
        plan["plan_path"] = str(plan_path)
        self.log(f"Saved immutable APT removal plan: {plan_path}")

    def plan_for_gui(self, plan):
        payload = plan["payload"]
        return {
            "plan_hash": plan["plan_hash"],
            "selected_packages": payload["selected_packages"],
            "installation_packages": payload["installation_packages"],
            "protected_candidates": payload["protected_candidates"],
            "removal_packages": payload["removal_packages"],
            "essential_check": plan["essential_check"],
            "protected_check": plan["protected_check"],
            "essential_removals": plan["essential_removals"],
            "protected_removals": plan["protected_removals"],
            "safe_to_execute": plan["safe_to_execute"],
            "estimated_savings_kib": plan["estimated_savings_kib"],
            "apt_simulation": plan["simulation_output"],
        }

    def verify_persisted_plan(self, plan):
        plan_path = Path(plan["plan_path"])
        try:
            document = json.loads(plan_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise BuildError(
                f"Could not verify the saved APT plan {plan_path}: {error}"
            ) from error
        if (
            document.get("plan_hash") != plan["plan_hash"]
            or self.hash_plan_payload(document.get("payload")) != plan["plan_hash"]
        ):
            raise BuildError(
                "The saved APT plan changed after it was displayed; refusing "
                "to execute it. Start a new build to review a fresh plan."
            )

    def obtain_plan_approval(self):
        if self.approval_callback is None:
            raise BuildError(
                "No interactive debloat plan approval callback is configured."
            )

        plan = self.create_removal_plan()
        self.persist_removal_plan(plan)
        if not plan["safe_to_execute"]:
            self.approval_callback(self.plan_for_gui(plan))
            reasons = []
            if plan["essential_removals"]:
                reasons.append("Essential packages are in the removal closure")
            if plan["protected_removals"]:
                reasons.append("Protected packages are in the removal closure")
            if plan["installation_packages"]:
                reasons.append(
                    "APT proposed package installations outside the removal plan"
                )
            raise BuildError(
                "; ".join(reasons)
                + ". The plan was displayed for review, but cannot be executed."
            )
        for _ in range(3):
            self.removal_plan = plan
            approval_hash = self.approval_callback(self.plan_for_gui(plan))
            if approval_hash != plan["plan_hash"]:
                raise BuildError(
                    "The APT removal plan was not explicitly approved."
                )
            self.verify_persisted_plan(plan)

            refreshed = self.create_removal_plan()
            if refreshed["plan_hash"] == approval_hash:
                self.removal_plan = refreshed
                self.removal_plan["plan_path"] = plan["plan_path"]
                self._approved_plan_hash = approval_hash
                return

            self.persist_removal_plan(refreshed)
            plan = refreshed
            if not plan["safe_to_execute"]:
                self.approval_callback(self.plan_for_gui(plan))
                reasons = []
                if plan["essential_removals"]:
                    reasons.append("Essential packages are in the removal closure")
                if plan["protected_removals"]:
                    reasons.append("Protected packages are in the removal closure")
                if plan["installation_packages"]:
                    reasons.append(
                        "APT proposed package installations outside the removal plan"
                    )
                raise BuildError(
                    "; ".join(reasons)
                    + ". The updated plan cannot be executed."
                )
            self.log(
                "APT plan changed after review; requesting approval again."
            )
        raise BuildError(
            "The APT removal plan continued to change. No package removal "
            "was started; start a new build and review a stable plan."
        )

    def patch_focal_whoopsie_postrm(self):
        """Safely patch Focal's whoopsie.postrm so missing whoopsie-id does not fail purge."""
        if not getattr(self.config, "is_focal", False):
            return False

        postrm_path = self.chroot_dir / "var/lib/dpkg/info/whoopsie.postrm"
        if not postrm_path.is_file() or postrm_path.is_symlink():
            self.log(
                f"Focal whoopsie.postrm not found or is a symlink; skipping patch: {postrm_path}"
            )
            return False

        old_cmd = "rm /var/lib/whoopsie/whoopsie-id >/dev/null"
        new_cmd = "rm -f /var/lib/whoopsie/whoopsie-id >/dev/null"
        content = postrm_path.read_text(encoding="utf-8", errors="replace")

        if new_cmd in content:
            self.log("Focal whoopsie.postrm already patched.")
            return False

        if content.count(old_cmd) != 1:
            self.log(
                "WARNING: Focal whoopsie.postrm contents differ unexpectedly; "
                "refusing to overwrite."
            )
            return False

        postrm_path.write_text(content.replace(old_cmd, new_cmd, 1), encoding="utf-8")
        self.log("Patched Focal whoopsie.postrm to use rm -f for whoopsie-id.")
        return True

    def purge_unwanted_packages(self):
        self.require_debloat_approval()
        self.progress(25, "Revalidating the approved APT transaction...")
        self.verify_persisted_plan(self.removal_plan)

        for _ in range(3):
            refreshed = self.create_removal_plan()
            if not refreshed["safe_to_execute"]:
                self.persist_removal_plan(refreshed)
                self.removal_plan = refreshed
                self.approval_callback(self.plan_for_gui(refreshed))
                raise BuildError(
                    "The APT plan now includes Essential or Protected "
                    "packages; no package removal was started."
                )
            if refreshed["plan_hash"] == self._approved_plan_hash:
                refreshed["plan_path"] = self.removal_plan["plan_path"]
                self.removal_plan = refreshed
                break

            self.persist_removal_plan(refreshed)
            self.removal_plan = refreshed
            self._approved_plan_hash = None
            approval_hash = self.approval_callback(self.plan_for_gui(refreshed))
            if approval_hash != refreshed["plan_hash"]:
                raise BuildError(
                    "The updated APT plan was not explicitly approved."
                )
            self.verify_persisted_plan(refreshed)
            self._approved_plan_hash = approval_hash
        else:
            raise BuildError(
                "The APT removal plan continued to change. No package "
                "removal was started."
            )

        expected_removals = set(
            self.removal_plan["payload"]["removal_packages"]
        )
        initial_inventory = self.removal_plan["payload"]["installed_packages"]
        if not expected_removals:
            self.log("APT approved plan contains no package removals.")
            self.write_transaction_evidence(
                "",
                initial_inventory,
                initial_inventory,
                expected_removals,
            )
            return

        removal_list = sorted(expected_removals)
        self.progress(30, "Executing the explicitly approved package removal closure...")
        before_metadata = self.get_installed_safety_metadata()
        self.validate_installed_snapshot(initial_inventory, before_metadata)
        before = set(before_metadata)

        workspace = Path(self.config.workspace)
        workspace.mkdir(parents=True, exist_ok=True)
        in_progress = workspace / "DEBLOAT_IN_PROGRESS"
        with in_progress.open("x", encoding="utf-8") as marker_file:
            marker_file.write(
                "Exact dpkg purge transaction started. "
                "Do not reuse this workspace until Phase 2 completes.\n"
            )
        self._transaction_started = True
        try:
            self.patch_focal_whoopsie_postrm()
            self.run_chroot(
                [
                    "dpkg",
                    "--simulate",
                    "--purge",
                    "--",
                    *removal_list,
                ]
            )
            dpkg_result = self.run_chroot(
                [
                    "dpkg",
                    "--purge",
                    "--",
                    *removal_list,
                ]
            )
            after_metadata = self.get_installed_safety_metadata()
            self.write_transaction_evidence(
                dpkg_result.stdout,
                initial_inventory,
                after_metadata,
                expected_removals,
            )
        except BaseException as error:
            self.mark_workspace_failed(error)
            raise

        actual_removals = before - set(after_metadata)
        try:
            self.validate_actual_removals(expected_removals, actual_removals)
            self.validate_post_transaction_inventory(
                initial_inventory,
                expected_removals,
                after_metadata,
            )
        except BuildError as error:
            self.mark_workspace_failed(error)
            raise error

    def remove_snap_flatpak_data(self, installed):
        """Remove snap/flatpak data only after their packages are purged."""

        self.require_debloat_approval()
        installed_basenames = {
            self.package_name(package) for package in installed
        }
        remaining = installed_basenames.intersection({"snapd", "flatpak"})
        if remaining:
            raise BuildError(
                "Refusing to remove snap/flatpak data while packages remain "
                "installed: " + ", ".join(sorted(remaining))
            )

        paths = [
            "var/lib/snapd",
            "var/snap",
            "snap",
            "var/lib/flatpak",
        ]

        for relative in paths:
            target = self.chroot_dir / relative

            if target.is_symlink():
                target.unlink()
            elif target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()

    def clean_locale_data(self):
        """Ensure the kiosk locale exists without deleting runtime catalogs."""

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

        locale_gen.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")

        self.run_chroot(["locale-gen", "en_US.UTF-8"])

        self.log("Generated en_US.UTF-8 locale.")

    def clean_filesystem(self):
        self.require_debloat_approval()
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

            if relative_name == "tmp":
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

    def get_firmware_inventory(self):
        """Hash available firmware files without following firmware symlinks."""

        roots = []
        for relative in ("usr/lib/firmware", "lib/firmware"):
            directory = self.chroot_dir / relative
            if (
                relative.startswith("lib/")
                and (self.chroot_dir / "lib").is_symlink()
            ):
                continue
            if (
                not directory.is_dir()
                or directory.is_symlink()
            ):
                continue
            roots.append((relative, directory))

        if not roots:
            raise BuildError("Linux firmware directory is missing.")

        inventory = {}
        for label, root in roots:
            for path in root.rglob("*"):
                relative = f"{label}/{path.relative_to(root).as_posix()}"
                if path.is_symlink():
                    inventory[relative] = ("symlink", path.readlink().as_posix())
                elif path.is_file():
                    digest = hashlib.sha256()
                    with path.open("rb") as file_handle:
                        for chunk in iter(
                            lambda: file_handle.read(1024 * 1024),
                            b"",
                        ):
                            digest.update(chunk)
                    inventory[relative] = ("file", digest.hexdigest())
        if not inventory:
            raise BuildError("Linux firmware directory exists but is empty.")
        return inventory

    def verify_kernel_and_firmware(self, installed=None):
        """Validate Phase 2 kernel, firmware, drivers and baseline services."""

        if installed is None:
            self.progress(85, "Verifying kernel, firmware and hardware support...")
            installed = self.get_installed_packages()
        installed_names = {
            self.package_name(package) for package in installed
        }
        modules_roots = [self.chroot_dir / "usr/lib/modules"]
        if not (self.chroot_dir / "lib").is_symlink():
            modules_roots.append(self.chroot_dir / "lib/modules")
        modules_root = next(
            (
                directory for directory in modules_roots
                if directory.is_dir()
                and not directory.is_symlink()
            ),
            None,
        )
        if modules_root is None:
            raise BuildError("Kernel module directory is missing.")
        module_versions = {
            item.name for item in modules_root.iterdir() if item.is_dir()
        }
        versioned_images = {
            package for package in installed_names
            if fnmatch.fnmatchcase(package, "linux-image-[0-9]*")
        }
        versioned_modules = {
            package for package in installed_names
            if fnmatch.fnmatchcase(package, "linux-modules-[0-9]*")
        }
        versioned_extra = {
            package for package in installed_names
            if fnmatch.fnmatchcase(package, "linux-modules-extra-[0-9]*")
        }
        is_focal = getattr(self.config, "is_focal", False)
        if not versioned_images or not versioned_modules or (not is_focal and not versioned_extra):
            raise BuildError(
                "Versioned kernel image, modules, and modules-extra packages "
                "must all remain installed."
            )
        image_versions = {
            package.removeprefix("linux-image-") for package in versioned_images
        }
        module_package_versions = {
            package.removeprefix("linux-modules-") for package in versioned_modules
        }
        extra_package_versions = {
            package.removeprefix("linux-modules-extra-") for package in versioned_extra
        }
        matched_versions = image_versions & module_package_versions & module_versions
        if not is_focal or extra_package_versions:
            matched_versions = matched_versions & extra_package_versions
        if not matched_versions:
            raise BuildError(
                "Installed versioned kernel image/modules packages do not match "
                "a directory under /lib/modules."
            )

        driver_categories = {
            "Wi-Fi": "kernel/drivers/net/wireless",
            "Ethernet": "kernel/drivers/net/ethernet",
            "Bluetooth": "kernel/drivers/bluetooth",
            "USB storage": "kernel/drivers/usb/storage",
            "NVMe": "kernel/drivers/nvme",
            "SATA/AHCI": "kernel/drivers/ata",
            "graphics/DRM": "kernel/drivers/gpu/drm",
        }
        missing_drivers = []
        for label, relative in driver_categories.items():
            found = any(
                (modules_root / version / relative).is_dir()
                and any(
                    (modules_root / version / relative).rglob("*.ko*")
                )
                for version in module_versions
            )
            if not found:
                missing_drivers.append(label)
        if missing_drivers:
            raise BuildError(
                "Kernel driver files are missing for: "
                + ", ".join(missing_drivers)
            )

        required_packages = {
            "casper",
            "systemd",
            "udev",
            "linux-firmware",
            "network-manager",
            "network-manager-openvpn",
            "wpasupplicant",
            "wireless-regdb",
            "rfkill",
            "bluez",
            "libbluetooth3",
            "udisks2",
            "libudisks2-0",
            "usbutils",
            "util-linux",
            "policykit-1" if is_focal else "polkitd",
        }
        missing_packages = sorted(required_packages - installed_names)
        if missing_packages:
            raise BuildError(
                "Required Phase 2 network, hardware or system packages are "
                "missing: " + ", ".join(missing_packages)
            )

        current_inventory = self.get_firmware_inventory()
        if self.firmware_inventory is not None:
            missing_firmware = sorted(
                set(self.firmware_inventory) - set(current_inventory)
            )
            changed_firmware = sorted(
                path for path in set(self.firmware_inventory) & set(current_inventory)
                if self.firmware_inventory[path] != current_inventory[path]
            )
            if missing_firmware or changed_firmware:
                affected = (missing_firmware + changed_firmware)[:20]
                raise BuildError(
                    "Phase 2 changed or removed original firmware files: "
                    + ", ".join(affected)
                )
        else:
            self.firmware_inventory = current_inventory

        self.log(
            "Phase 2 kernel modules, firmware, Wi-Fi/Ethernet/Bluetooth/USB/"
            "NVMe/SATA/graphics drivers and baseline services verified."
        )

    def verify_phase3_dependencies(self):
        """Check only the GUI/kiosk packages installed during Phase 3."""

        from backend.builder.xorg_nuitka import STORAGE_PACKAGES, xorg_packages_for_config

        installed = self.get_installed_packages()
        installed_names = {
            self.package_name(package) for package in installed
        }
        required_packages = set(xorg_packages_for_config(self.config) + STORAGE_PACKAGES)
        missing_packages = sorted(required_packages - installed_names)
        if missing_packages:
            raise BuildError(
                "Phase 3 did not install required kiosk packages: "
                + ", ".join(missing_packages)
            )
        if not installed_names.intersection({"picom", "compton"}):
            raise BuildError(
                "Phase 3 did not install either supported kiosk compositor."
            )

        required_paths = (
            ("usr/bin/Xorg",),
            ("usr/bin/startx",),
            ("usr/bin/openbox",),
            ("usr/bin/openbox-session",),
            ("usr/bin/xterm",),
            ("usr/bin/curl",),
            ("usr/bin/nvme", "usr/sbin/nvme"),
            ("usr/bin/smartctl", "usr/sbin/smartctl"),
        )
        missing_paths = [
            " or ".join(paths)
            for paths in required_paths
            if not any((self.chroot_dir / path).is_file() for path in paths)
        ]
        if missing_paths:
            raise BuildError(
                "Phase 3 kiosk executables are missing: "
                + ", ".join(missing_paths)
            )

        if getattr(self.config, "is_focal", False):
            self.log(
                "Phase 3 Xorg, Openbox, storage and kiosk package checks passed (Focal)."
            )
            return

        qt_package = self.run_chroot(
            ["dpkg-query", "-L", "libqt6opengl6t64"],
            check=False,
        )
        if qt_package.returncode != 0:
            raise BuildError(
                "Could not verify files installed by libqt6opengl6t64:\n"
                + (qt_package.stdout or "")
                + (qt_package.stderr or "")
            )
        qt_support_library = "libQt6EglFsKmsGbmSupport.so.6"
        library_paths = [
            line.strip() for line in qt_package.stdout.splitlines()
            if Path(line.strip()).name == qt_support_library
        ]
        if not library_paths or not any(
            (self.chroot_dir / path.lstrip("/")).is_file()
            for path in library_paths
        ):
            raise BuildError(
                "The Qt EGLFS KMS GBM support library from "
                "libqt6opengl6t64 is missing."
            )

        self.log(
            "Phase 3 Xorg, Openbox, Qt EGLFS, storage and kiosk package "
            "checks passed."
        )

    def build(self):
        """Execute Phase 2 with cleanup on success, failure or interruption."""

        require_root()
        try:
            self.require_debloat_enabled()
            self.validate_chroot()
            self.verify_workspace_snapshot()
        except BaseException as error:
            self.mark_workspace_failed(error)
            raise

        self.progress(2, "Preparing Ubuntu chroot...")

        try:
            installed = self.get_installed_packages()
            self.verify_kernel_and_firmware(installed)
            self.mark_protected_packages_manual(installed)
            self.obtain_plan_approval()

            self.create_policy_rc()
            self.add_dpkg_diversions()
            self.purge_unwanted_packages()
            installed_after_purge = self.get_installed_packages()
            self.verify_kernel_and_firmware(installed_after_purge)
            installed_after_removal = self.get_installed_packages()
            self.remove_snap_flatpak_data(installed_after_removal)
            self.clean_filesystem()
            self.verify_kernel_and_firmware()
            self.cleanup()
            in_progress = Path(self.config.workspace) / "DEBLOAT_IN_PROGRESS"
            if in_progress.exists():
                in_progress.unlink()
            self.mark_workspace_verified()

        except BaseException:
            # Includes KeyboardInterrupt (Ctrl+C).
            self.mark_workspace_failed("Phase 2 did not complete.")
            try:
                self.cleanup()
            except Exception as cleanup_error:
                self.log(
                    f"WARNING: Phase 2 cleanup incomplete: {cleanup_error}"
                )
            raise

        self.progress(100, "Phase 2 completed successfully.")
        return True
