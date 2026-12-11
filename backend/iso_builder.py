from pathlib import Path

from backend.config_manager import (
    ConfigError,
    validate_config,
    create_workspace,
)

from backend.builder.common_functions import (
    BuildError,
    create_logger,
    require_root,
    is_mountpoint,
    ChrootMountManager,
)

from backend.builder.extract_mount import ExtractMountBuilder
from backend.builder.xorg_nuitka import XorgNuitkaBuilder
from backend.builder.kiosk_autostart import KioskAutostartBuilder
from backend.builder.chroot_debloat import ChrootDebloatBuilder
from backend.builder.recompress_iso import RecompressIsoBuilder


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
    ):
        self.config = config
        self.logger = logger
        self.progress_callback = progress_callback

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
        self.log("Mounting special filesystems inside chroot.")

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
            self.log("Releasing chroot special filesystems.")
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

    # ---------------------------------------------------------
    # Phases 2, 3 and 4
    # ---------------------------------------------------------

    def run_chroot_phases(self):
        self.report_progress(
            20,
            "Starting chroot configuration phases...",
        )

        try:
            self.mount_chroot_filesystems()

            if getattr(self.config, "aggressive_debloat", False):
                if not getattr(self.config, "approve_debloat", False):
                    raise BuildError(
                        "Aggressive de-bloating requires an explicit approval flag."
                    )

                self.report_progress(20, "Starting Stage B controlled package review...")
                phase2 = ChrootDebloatBuilder(
                    self.config,
                    logger=self.logger,
                    progress_callback=self.phase_progress(20, 15),
                )
                plan_path, packages = phase2.generate_removal_plan()
                self.log(
                    f"Approved removal candidates: {len(packages)}; plan={plan_path}"
                )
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

        except BaseException as error:
            self.log(f"ISO BUILD FAILED: {error}")

            raise

        self.report_progress(
            100,
            "TruWipe custom ISO created successfully.",
        )

        self.log("=" * 60)
        self.log(f"BUILD SUCCESSFUL: {output_path}")
        self.log("=" * 60)

        return output_path
