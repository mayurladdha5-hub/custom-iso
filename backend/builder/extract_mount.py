from pathlib import Path
import shutil

from backend.builder.common_functions import (
    BuildError,
    is_mountpoint,
    mount_source_iso,
    run_command,
    require_root,
    unmount_path,
)


SQUASHFS_LAYERS = [
    "minimal.squashfs",
    "minimal.standard.squashfs",
    "minimal.standard.live.squashfs",
]


class ExtractMountBuilder:
    """
    Phase 1:
    Extract the Ubuntu ISO and merge its layered SquashFS filesystem.
    """

    def __init__(self, config, logger=None, progress_callback=None):
        self.config = config
        self.logger = logger
        self.progress_callback = progress_callback

        self.source_mount = config.iso_mount
        self.iso_extract = config.iso_extract
        self.chroot_dir = config.chroot_dir

        self.layer_mount_base = config.layer_mount_base
        self.merged_mount = config.merged_layer_mount

        self.mounted_paths = []
        self.completed = False

    def log(self, message):
        if self.logger:
            self.logger.info(message)

    def progress(self, value, message):
        self.log(message)

        if self.progress_callback:
            self.progress_callback(value, message)

    def check_directory(self, directory):
        """
        Refuse to overwrite existing workspace data.
        """

        directory = Path(directory)

        if is_mountpoint(directory):
            raise BuildError(
                f"Workspace directory is already mounted: {directory}"
            )

        if directory.exists() and any(directory.iterdir()):
            raise BuildError(
                f"Workspace directory is not empty: {directory}. "
                "Existing build data will not be removed."
            )

        directory.mkdir(parents=True, exist_ok=True)

    def check_workspace(self):
        """
        Validate all directories before starting extraction.
        """

        directories = [
            self.source_mount,
            self.iso_extract,
            self.chroot_dir,
            self.layer_mount_base,
            self.merged_mount,
        ]

        for directory in directories:
            self.check_directory(directory)

        for index in range(len(SQUASHFS_LAYERS)):
            layer_mount = self.layer_mount_base / f"layer-{index + 1}"
            self.check_directory(layer_mount)

    def mount_squashfs_layers(self, casper_dir):
        """
        Mount all Ubuntu filesystem layers read-only.
        """

        mounted_layers = []

        for index, layer_name in enumerate(SQUASHFS_LAYERS, start=1):
            image_path = casper_dir / layer_name
            mount_dir = self.layer_mount_base / f"layer-{index}"

            if not image_path.is_file():
                raise BuildError(
                    f"Required Ubuntu SquashFS layer missing: {image_path}"
                )

            self.log(f"Mounting SquashFS layer: {layer_name}")

            run_command(
                [
                    "mount",
                    "-t",
                    "squashfs",
                    "-o",
                    "loop,ro",
                    str(image_path),
                    str(mount_dir),
                ],
                logger=self.logger,
            )

            self.mounted_paths.append(mount_dir)

            if not is_mountpoint(mount_dir):
                raise BuildError(
                    f"Could not verify SquashFS mount: {mount_dir}"
                )

            mounted_layers.append(mount_dir)

        return mounted_layers

    def mount_overlay(self, mounted_layers):
        """
        Create a read-only merged filesystem.

        OverlayFS gives priority to the leftmost lowerdir.
        The live layer is therefore placed first.
        """

        if len(mounted_layers) != 3:
            raise BuildError(
                "Exactly three Ubuntu SquashFS layers are required."
            )

        lower_directories = [
            str(path)
            for path in reversed(mounted_layers)
        ]

        lowerdir_option = ":".join(lower_directories)

        self.log("Creating merged Ubuntu OverlayFS filesystem.")

        run_command(
            [
                "mount",
                "-t",
                "overlay",
                "overlay",
                "-o",
                f"ro,lowerdir={lowerdir_option}",
                str(self.merged_mount),
            ],
            logger=self.logger,
        )

        self.mounted_paths.append(self.merged_mount)

        if not is_mountpoint(self.merged_mount):
            raise BuildError(
                "Could not verify merged OverlayFS mount."
            )

    def extract_iso_files(self):
        """
        Copy the complete original ISO tree, including all Casper SquashFS
        layers and Ubuntu installer repositories, into the workspace.
        """

        self.log("Copying complete Ubuntu ISO tree into workspace.")

        command = [
            "rsync",
            "-aHAX",
            "--numeric-ids",
            f"{self.source_mount}/",
            f"{self.iso_extract}/",
        ]

        run_command(command, logger=self.logger)

    def copy_merged_rootfs(self):
        """
        Copy the combined Ubuntu filesystem into edit-chroot.
        """

        self.log("Copying merged Ubuntu filesystem into chroot.")

        run_command(
            [
                "rsync",
                "-aHAX",
                "--numeric-ids",
                f"{self.merged_mount}/",
                f"{self.chroot_dir}/",
            ],
            logger=self.logger,
        )

    def cleanup_mounts(self):
        """
        Unmount only mounts created by this builder.

        Directories and copied files are deliberately preserved.
        """

        errors = []

        for mount_dir in reversed(self.mounted_paths[:]):
            try:
                unmount_path(mount_dir, logger=self.logger)
                self.mounted_paths.remove(mount_dir)
            except Exception as error:
                errors.append(str(error))

        if errors:
            raise BuildError(
                "Some workspace mounts could not be removed:\n"
                + "\n".join(errors)
            )

    def build(self):
        """
        Execute Phase 1.

        This method requires root privileges and performs real
        filesystem operations. It is not a dry-run.
        """

        try:
            require_root()
            self.progress(2, "Checking workspace directories...")
            self.check_workspace()

            self.progress(5, "Mounting Ubuntu source ISO...")
            mount_source_iso(
                self.config.source_iso,
                self.source_mount,
                logger=self.logger,
            )
            self.mounted_paths.append(self.source_mount)

            casper_dir = self.source_mount / "casper"

            if not casper_dir.is_dir():
                raise BuildError(
                    "Selected ISO does not contain a casper directory."
                )

            self.progress(12, "Checking Ubuntu filesystem layers...")

            if getattr(self.config, "is_focal", False):
                squashfs_path = casper_dir / "filesystem.squashfs"
                if not squashfs_path.is_file():
                    raise BuildError(
                        f"Ubuntu 20.04 classic Casper SquashFS not found: {squashfs_path}"
                    )

                self.progress(20, "Extracting ISO contents...")
                self.extract_iso_files()

                self.progress(50, "Extracting classic Casper filesystem.squashfs...")
                run_command(
                    [
                        "unsquashfs",
                        "-f",
                        "-no-progress",
                        "-d",
                        str(self.chroot_dir),
                        str(squashfs_path),
                    ],
                    logger=self.logger,
                )
            else:
                for layer_name in SQUASHFS_LAYERS:
                    layer_path = casper_dir / layer_name

                    if not layer_path.is_file():
                        raise BuildError(
                            f"Ubuntu layer not found: {layer_path}"
                        )

                self.progress(20, "Extracting ISO contents...")
                self.extract_iso_files()

                self.progress(35, "Mounting Ubuntu filesystem layers...")
                mounted_layers = self.mount_squashfs_layers(casper_dir)

                self.progress(50, "Merging Ubuntu filesystem layers...")
                self.mount_overlay(mounted_layers)

                self.progress(65, "Copying merged Ubuntu filesystem...")
                self.copy_merged_rootfs()

            self.progress(85, "Verifying extracted filesystem...")

            required_paths = [
                self.chroot_dir / "etc",
                self.chroot_dir / "usr",
                self.chroot_dir / "var",
                self.chroot_dir / "lib",
            ]

            missing = [
                str(path)
                for path in required_paths
                if not path.exists()
            ]

            if missing:
                raise BuildError(
                    "Merged filesystem verification failed. "
                    "Missing directories: " + ", ".join(missing)
                )

            self.progress(92, "Unmounting temporary filesystems...")
            self.cleanup_mounts()

            self.completed = True

            self.progress(
                100,
                "Phase 1 completed successfully."
            )

            return True

        except Exception:
            self.log("Phase 1 failed. Attempting safe mount cleanup.")

            try:
                self.cleanup_mounts()
            except Exception as cleanup_error:
                self.log(
                    f"WARNING: Mount cleanup incomplete: {cleanup_error}"
                )

            raise
