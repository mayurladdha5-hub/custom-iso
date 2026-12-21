from pathlib import Path
import json

from backend.config_manager import (
    ConfigError,
    DISPOSABLE_BUILD_ROOT,
    validate_config,
    create_workspace,
)

from backend.builder.common_functions import (
    BuildError,
    create_logger,
    require_root,
    is_mountpoint,
    ChrootMountManager,
    run_command,
)

from backend.builder.extract_mount import ExtractMountBuilder
from backend.builder.xorg_nuitka import XorgNuitkaBuilder
from backend.builder.kiosk_autostart import KioskAutostartBuilder
from backend.builder.chroot_debloat import ChrootDebloatBuilder
from backend.builder.recompress_iso import RecompressIsoBuilder
from backend.builder.debloat_workspace import (
    DEBLOAT_FAILED_MARKER,
    DEBLOAT_IN_PROGRESS_MARKER,
    validate_new_disposable_workspace,
    verify_debloat_workspace,
    restore_disposable_root,
)


class IsoBuilder:
    """
    Main orchestrator for the TruWipe custom ISO build.

    Execution order:
        1. Extract and merge Ubuntu filesystem.
        2. Integrate Xorg and TruWipe without removing Ubuntu packages.
        3. Configure kiosk environment.
        4. Recompress and generate final bootable ISO.

    This class performs a real build only when build() is called.
    """

    def __init__(
        self,
        config,
        logger=None,
        progress_callback=None,
        debloat_approval_callback=None,
    ):
        self.config = config
        self.logger = logger
        self.progress_callback = progress_callback
        self.debloat_approval_callback = debloat_approval_callback

        self.chroot_mount_manager = None
        self.phase1_builder = None

        self.output_iso = Path(config.output_iso)
        self.recovery_username = None
        self.recovery_password = None
        self._last_progress = 0

    # ---------------------------------------------------------
    # Logging
    # ---------------------------------------------------------

    def log(self, message):
        if self.logger:
            self.logger.info(message)

    # ---------------------------------------------------------
    # Progress reporting
    # ---------------------------------------------------------

    def report_progress(self, value, message):
        value = max(0, min(100, int(value)))
        value = max(self._last_progress, value)
        self._last_progress = value

        if self.logger:
            self.logger.info("[%d%%] %s", value, message)

        if self.progress_callback:
            self.progress_callback(value, message)

    def phase_progress(self, base, span):
        """
        Convert an individual phase's 0-100 progress
        into the overall build progress range.
        """

        def callback(value, message):
            value = max(0, min(100, int(value)))

            overall = base + round((value / 100) * span)

            self.report_progress(overall, message)

        return callback

    # ---------------------------------------------------------
    # Validation
    # ---------------------------------------------------------

    def validate_environment(self):
        self.report_progress(
            0,
            "Validating build configuration and environment...",
        )

        require_root()
        validate_config(self.config)

        workspace = Path(self.config.workspace)
        validate_new_disposable_workspace(
            workspace,
            DISPOSABLE_BUILD_ROOT,
        )
        failed_markers = (
            workspace / DEBLOAT_FAILED_MARKER,
            workspace / DEBLOAT_IN_PROGRESS_MARKER,
        )
        failed_marker = next(
            (marker for marker in failed_markers if marker.is_file()),
            None,
        )
        if failed_marker is not None:
            raise BuildError(
                "This workspace contains a failed debloat transaction and "
                "cannot be reused. Preserve its logs and start with a fresh "
                f"workspace: {failed_marker}"
            )

        if self.output_iso.exists():
            raise BuildError(
                f"Output ISO already exists. "
                f"Choose another filename: {self.output_iso}"
            )

        self.log("Build configuration validation completed.")

    # ---------------------------------------------------------
    # Phase 1
    # ---------------------------------------------------------

    def run_phase1(self):
        self.report_progress(
            1,
            "Starting Phase 1: Ubuntu ISO extraction...",
        )

        self.phase1_builder = ExtractMountBuilder(
            self.config,
            logger=self.logger,
            progress_callback=self.phase_progress(0, 20),
        )

        try:
            result = self.phase1_builder.build()

            if not result:
                raise BuildError(
                    "Phase 1 did not report successful completion."
                )

        except BaseException:
            # Phase 1 normally performs its own cleanup.
            # This is an additional safety attempt for interruptions.
            try:
                self.phase1_builder.cleanup_mounts()
            except Exception as cleanup_error:
                self.log(
                    "WARNING: Additional Phase 1 cleanup failed: "
                    f"{cleanup_error}"
                )

            raise

        self.report_progress(
            20,
            "Phase 1 completed: Ubuntu filesystem prepared.",
        )

    # ---------------------------------------------------------
    # Chroot mount management
    # ---------------------------------------------------------

    def mount_chroot_filesystems(self):
        self.log("Preparing Bubblewrap-isolated chroot execution.")

        self.chroot_mount_manager = ChrootMountManager(
            self.config.chroot_dir,
            logger=self.logger,
        )

        self.chroot_mount_manager.mount()

    def unmount_chroot_filesystems(self):
        """
        Release all filesystems managed by ChrootMountManager.
        """

        manager = self.chroot_mount_manager

        if manager is None:
            return

        if manager.mounted_paths or manager.resolv_backup is not None:
            self.log("Restoring temporary chroot DNS configuration.")
            manager.unmount()

    def verify_chroot_unmounted(self):
        """
        Ensure special chroot mount points are no longer mounted.
        """

        chroot = Path(self.config.chroot_dir)

        mount_paths = [
            chroot / "dev",
            chroot / "dev" / "pts",
            chroot / "proc",
            chroot / "sys",
        ]

        mounted = [
            str(path)
            for path in mount_paths
            if is_mountpoint(path)
        ]

        if mounted:
            raise BuildError(
                "Chroot still contains mounted filesystems: "
                + ", ".join(mounted)
            )

        manager = self.chroot_mount_manager

        if manager and manager.mounted_paths:
            raise BuildError(
                "Chroot mount manager still tracks mounted paths."
            )

        self.log("Chroot mount verification passed.")

    def restore_failed_debloat_root(self):
        workspace = Path(self.config.workspace)
        if not (
            getattr(self.config, "aggressive_debloat", False)
            and (workspace / DEBLOAT_FAILED_MARKER).is_file()
            and (workspace / "DEBLOAT_SNAPSHOT_COMPLETE").is_file()
        ):
            return
        self.verify_chroot_unmounted()
        restore_disposable_root(
            workspace / "pre-debloat-snapshot",
            Path(self.config.chroot_dir),
            lambda command: run_command(command, logger=self.logger),
        )
        self.log(
            "Failed debloat root was restored from its verified snapshot. "
            "The failed marker remains; this workspace cannot be published."
        )

    # ---------------------------------------------------------
    # Phases 2, 3 and 4
    # ---------------------------------------------------------

    def run_chroot_phases(self):
        self.report_progress(
            20,
            "Starting chroot configuration phases...",
        )

        try:
            phase2 = None
            if getattr(self.config, "aggressive_debloat", False):
                if self.debloat_approval_callback is None:
                    raise BuildError(
                        "Aggressive debloating requires an interactive "
                        "package-plan approval callback."
                    )

                self.report_progress(20, "Starting Stage B controlled package review...")
                phase2 = ChrootDebloatBuilder(
                    self.config,
                    logger=self.logger,
                    progress_callback=self.phase_progress(20, 15),
                    approval_callback=self.debloat_approval_callback,
                )
                self.verify_chroot_unmounted()
                self.report_progress(20, "Saving recoverable pre-debloat filesystem snapshot...")
                phase2.create_workspace_snapshot()

            self.mount_chroot_filesystems()

            if phase2 is not None:
                phase2.build()

                self.report_progress(
                    35,
                    "Controlled package removal completed.",
                )
            else:
                self.report_progress(
                    20,
                    "Retaining the original Ubuntu package set (baseline build).",
                )

                self.report_progress(
                    35,
                    "Ubuntu package removal skipped.",
                )

            self.report_progress(
                35,
                "Starting Phase 3: Xorg and TruWipe integration...",
            )

            phase3 = XorgNuitkaBuilder(
                self.config,
                logger=self.logger,
                progress_callback=self.phase_progress(35, 20),
            )

            result = phase3.build()

            if result is False:
                raise BuildError("Phase 3 failed.")

            phase3_verifier = ChrootDebloatBuilder(
                self.config,
                logger=self.logger,
            )
            phase3_verifier.verify_phase3_dependencies()
            if getattr(self.config, "aggressive_debloat", False):
                self.record_phase3_package_state(phase3_verifier)

            self.report_progress(
                55,
                "Phase 3 completed successfully.",
            )

            self.report_progress(
                55,
                "Starting Phase 4: Kiosk configuration...",
            )

            phase4 = KioskAutostartBuilder(
                self.config,
                logger=self.logger,
                progress_callback=self.phase_progress(55, 15),
            )

            result = phase4.build()

            if result is False:
                raise BuildError("Phase 4 failed.")

            self.recovery_username = phase4.recovery_username
            self.recovery_password = phase4.recovery_password

            self.report_progress(
                70,
                "Phase 4 completed successfully.",
            )

        except BaseException:
            # Preserve the original build error.
            try:
                self.unmount_chroot_filesystems()
            except Exception as cleanup_error:
                self.log(
                    "CRITICAL: Chroot cleanup also failed: "
                    f"{cleanup_error}"
                )

            try:
                self.restore_failed_debloat_root()
            except Exception as restore_error:
                self.log(
                    "CRITICAL: Could not restore the failed disposable "
                    f"debloat root: {restore_error}"
                )

            raise

        else:
            # A cleanup failure after successful phases must fail the build.
            self.unmount_chroot_filesystems()

        self.verify_chroot_unmounted()

    # ---------------------------------------------------------
    # Phase 5
    # ---------------------------------------------------------

    def run_phase5(self):
        self.verify_chroot_unmounted()
        verify_debloat_workspace(
            self.config.workspace,
            getattr(self.config, "aggressive_debloat", False),
        )
        if getattr(self.config, "aggressive_debloat", False):
            self.verify_debloat_package_state()

        self.report_progress(
            70,
            "Starting Phase 5: Final bootable ISO generation...",
        )

        phase5 = RecompressIsoBuilder(
            self.config,
            logger=self.logger,
            progress_callback=self.report_progress,
        )

        result = phase5.build()

        if not result:
            raise BuildError(
                "Phase 5 did not return a valid output ISO path."
            )

        output_path = Path(result).resolve()

        if not output_path.is_file():
            raise BuildError(
                f"Generated ISO file was not found: {output_path}"
            )

        if output_path.stat().st_size <= 0:
            raise BuildError(
                "Generated ISO file is empty."
            )

        if output_path != self.output_iso.resolve():
            raise BuildError(
                "Generated ISO path does not match configured output path."
            )

        return output_path

    def record_phase3_package_state(self, verifier):
        """Verify Phase 3 kept Phase 2 packages intact and record post-Phase-3 inventory."""
        workspace = Path(self.config.workspace)
        phase2_path = workspace / "debloat-post-transaction-packages.json"
        phase2_inventory = json.loads(phase2_path.read_text(encoding="utf-8"))
        phase3_metadata = verifier.get_installed_safety_metadata()
        phase3_inventory = {
            package: {
                "version": entry["version"],
                "architecture": entry["architecture"],
            }
            for package, entry in sorted(phase3_metadata.items())
        }
        removed_or_changed = sorted(
            package
            for package, expected_entry in phase2_inventory.items()
            if package not in phase3_inventory
            or phase3_inventory[package].get("architecture")
            != expected_entry.get("architecture")
        )
        if removed_or_changed:
            verifier.mark_workspace_failed(
                "Phase 3 removed or altered Phase 2 verified packages: "
                + ", ".join(removed_or_changed)
            )
            raise BuildError(
                "Phase 3 removed or altered packages verified after Phase 2: "
                + ", ".join(removed_or_changed)
            )
        phase3_path = workspace / "phase3-post-transaction-packages.json"
        with phase3_path.open("x", encoding="utf-8") as inventory_file:
            json.dump(phase3_inventory, inventory_file, indent=2, sort_keys=True)
            inventory_file.write("\n")

    def verify_debloat_package_state(self):
        """Recheck the recorded package inventory immediately before packaging."""
        verifier = ChrootDebloatBuilder(self.config, logger=self.logger)
        workspace = Path(self.config.workspace)
        phase3_inventory_path = workspace / "phase3-post-transaction-packages.json"
        inventory_path = (
            phase3_inventory_path
            if phase3_inventory_path.is_file()
            else workspace / "debloat-post-transaction-packages.json"
        )
        try:
            expected = json.loads(inventory_path.read_text(encoding="utf-8"))
            actual = verifier.get_installed_safety_metadata()
            verifier.validate_installed_snapshot(expected, actual)
        except BaseException as error:
            verifier.mark_workspace_failed(
                f"Package inventory changed before ISO generation: {error}"
            )
            try:
                self.restore_failed_debloat_root()
            except Exception as restore_error:
                self.log(
                    "CRITICAL: Failed to restore the package-drifted "
                    f"workspace: {restore_error}"
                )
            raise

    # ---------------------------------------------------------
    # Main build entry point
    # ---------------------------------------------------------

    def build(self):
        """
        Execute all five build phases.

        This method performs real filesystem operations and
        requires root privileges.
        """

        self.validate_environment()
        truwipe_payload_before = RecompressIsoBuilder.hash_truwipe_payload(
            self.config.truwipe_build
        )

        # Create missing directories only.
        # Existing data is never deleted here.
        create_workspace(self.config)

        if self.logger is None:
            self.logger = create_logger(
                self.config.logs_dir / "truwipe-iso-build.log"
            )

        self.log("=" * 60)
        self.log("TruWipe ISO Builder started.")
        self.log(f"Source ISO: {self.config.source_iso}")
        self.log(f"TruWipe build: {self.config.truwipe_build}")
        self.log(f"Output ISO: {self.output_iso}")
        self.log("=" * 60)

        try:
            self.run_phase1()
            self.run_chroot_phases()
            output_path = self.run_phase5()
            self.verify_original_truwipe_payload(truwipe_payload_before)

        except BaseException as error:
            self.log(f"ISO BUILD FAILED: {error}")

            try:
                self.verify_original_truwipe_payload(truwipe_payload_before)
            except Exception as integrity_error:
                raise BuildError(
                    f"{error}\nThe selected TruWipe build was modified "
                    f"during the build: {integrity_error}"
                ) from error

            raise

        self.report_progress(
            100,
            "TruWipe custom ISO created successfully.",
        )

        self.log("=" * 60)
        self.log(f"BUILD SUCCESSFUL: {output_path}")
        self.log("=" * 60)

        return output_path

    def verify_original_truwipe_payload(self, expected_hashes):
        """Fail if any part of the selected source payload changed in-build."""
        actual_hashes = RecompressIsoBuilder.hash_truwipe_payload(
            self.config.truwipe_build
        )
        if actual_hashes != expected_hashes:
            raise BuildError(
                "The selected TruWipe build changed after the build started."
            )
