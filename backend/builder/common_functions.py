import logging
import os
import shutil
import subprocess
import time
from pathlib import Path


class BuildError(Exception):
    """Raised when an ISO build operation fails."""


def create_logger(log_file=None):
    """Create a reusable logger with console and optional file output."""

    logger = logging.getLogger("TruWipeISOBuilder")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    has_console = any(
        getattr(handler, "_truwipe_console", False)
        for handler in logger.handlers
    )

    if not has_console:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        console_handler._truwipe_console = True
        logger.addHandler(console_handler)

    if log_file:
        log_path = Path(log_file).expanduser().resolve()
        log_path.parent.mkdir(parents=True, exist_ok=True)

        existing_files = {
            Path(handler.baseFilename).resolve()
            for handler in logger.handlers
            if isinstance(handler, logging.FileHandler)
        }

        if log_path not in existing_files:
            file_handler = logging.FileHandler(
                log_path,
                encoding="utf-8",
            )
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)

    return logger


def require_root():
    """Ensure the build process is running with root privileges."""

    if os.geteuid() != 0:
        raise BuildError(
            "Root privileges are required for ISO creation. "
            "Start the application with appropriate authorization."
        )


def require_command(command):
    """Check whether a Linux utility is installed."""

    if shutil.which(command) is None:
        raise BuildError(
            f"Required Linux utility is missing: {command}"
        )


def require_commands(commands):
    """Validate multiple Linux utilities."""

    missing = [
        command
        for command in commands
        if shutil.which(command) is None
    ]

    if missing:
        raise BuildError(
            "Missing required utilities: " + ", ".join(missing)
        )


def run_command(
    command,
    logger=None,
    cwd=None,
    env=None,
    check=True,
    input_text=None,
):
    """
    Execute a native Linux command without using a shell.

    Output is streamed to the logger.
    """

    if isinstance(command, (str, bytes)):
        raise BuildError(
            "Commands must be supplied as a list of arguments, "
            "not as a shell command string."
        )

    command = [str(item) for item in command]

    if not command:
        raise BuildError("Cannot execute an empty command.")

    if logger:
        logger.info("Executing: %s", " ".join(command))

    try:
        if input_text is not None:
            process = subprocess.run(
                command,
                cwd=str(cwd) if cwd else None,
                env=env,
                input=input_text,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            output_lines = (process.stdout or "").splitlines()
            if logger:
                for line in output_lines:
                    if line:
                        logger.info("%s", line)
            result = subprocess.CompletedProcess(
                args=command,
                returncode=process.returncode,
                stdout="\n".join(output_lines),
                stderr=None,
            )
            if check and result.returncode != 0:
                raise BuildError(
                    f"Command failed with exit code {result.returncode}: "
                    f"{command[0]}"
                )
            return result

        process = subprocess.Popen(
            command,
            cwd=str(cwd) if cwd else None,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )

        output_lines = []

        if process.stdout:
            for line in process.stdout:
                line = line.rstrip()
                output_lines.append(line)

                if logger and line:
                    logger.info("%s", line)

        return_code = process.wait()

        result = subprocess.CompletedProcess(
            args=command,
            returncode=return_code,
            stdout="\n".join(output_lines),
            stderr=None,
        )

        if check and return_code != 0:
            raise BuildError(
                f"Command failed with exit code {return_code}: "
                f"{command[0]}"
            )

        return result

    except FileNotFoundError as error:
        raise BuildError(
            f"Command not found: {command[0]}"
        ) from error

    except OSError as error:
        raise BuildError(
            f"Unable to execute {command[0]}: {error}"
        ) from error


def run_isolated_chroot_command(
    chroot_dir,
    command,
    logger=None,
    check=True,
    share_network=False,
    input_text=None,
):
    """Run a target-root command without exposing host devices or processes."""
    root = Path(chroot_dir).resolve()
    if not root.is_dir() or root.name != "edit-chroot":
        raise BuildError(
            "Chroot commands require the dedicated edit-chroot workspace: "
            f"{root}"
        )

    command = [str(item) for item in command]
    if not command:
        raise BuildError("Cannot execute an empty chroot command.")

    if share_network:
        if not command or command[0] != "/usr/bin/env":
            raise BuildError(
                "Network sharing is limited to APT index and package downloads."
            )
        command_index = 1
        while (
            command_index < len(command)
            and "=" in command[command_index]
        ):
            command_index += 1
        executable = (
            Path(command[command_index]).name
            if command_index < len(command)
            else ""
        )
        apt_arguments = command[command_index + 1:]
        is_index_update = apt_arguments == ["update"]
        is_package_download = (
            apt_arguments[:1] == ["--download-only"]
            and "install" in apt_arguments
            and "--no-download" not in apt_arguments
        )
        if executable != "apt-get" or not (
            is_index_update or is_package_download
        ):
            raise BuildError(
                "Network sharing is limited to APT index and package downloads."
            )

    for relative in ("dev", "dev/pts", "proc", "sys"):
        directory = root / relative
        if not directory.is_dir() or directory.is_symlink():
            raise BuildError(
                f"Required chroot isolation directory is missing: {directory}"
            )
        if is_mountpoint(directory):
            raise BuildError(
                "Refusing to run a chroot command with a host filesystem "
                f"mounted at {directory}."
            )

    isolated_command = [
        "bwrap",
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-uts",
        "--unshare-ipc",
        "--unshare-cgroup-try",
        "--bind",
        str(root),
        "/",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/sys",
        "--chdir",
        "/",
        "--",
        *command,
    ]
    if not share_network:
        isolated_command.insert(1, "--unshare-net")

    return run_command(
        isolated_command,
        logger=logger,
        check=check,
        input_text=input_text,
    )


def is_mountpoint(path):
    """Check whether a directory is currently a mount point."""

    path = Path(path)

    if not path.exists():
        return False

    result = subprocess.run(
        ["mountpoint", "-q", str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )

    return result.returncode == 0


def mount_source_iso(source_iso, mount_point, logger=None):
    """Mount the selected source ISO read-only."""

    source_iso = Path(source_iso).resolve()
    mount_point = Path(mount_point).resolve()

    if not source_iso.is_file():
        raise BuildError(f"Source ISO not found: {source_iso}")

    mount_point.mkdir(parents=True, exist_ok=True)

    if is_mountpoint(mount_point):
        raise BuildError(
            f"ISO mount directory is already mounted: {mount_point}"
        )

    if any(mount_point.iterdir()):
        raise BuildError(
            f"ISO mount directory is not empty: {mount_point}"
        )

    run_command(
        [
            "mount",
            "-o",
            "loop,ro",
            str(source_iso),
            str(mount_point),
        ],
        logger=logger,
    )

    if not is_mountpoint(mount_point):
        verification_error = BuildError(
            "Source ISO mount could not be verified."
        )

        # The mount command succeeded, so attempt normal cleanup
        # before reporting the verification failure.
        try:
            run_command(
                ["umount", str(mount_point)],
                logger=logger,
            )
        except BuildError as cleanup_error:
            raise BuildError(
                f"{verification_error} Cleanup attempt also failed: "
                f"{cleanup_error}"
            ) from cleanup_error

        raise verification_error

    if logger:
        logger.info("Source ISO mounted: %s", source_iso)

    return mount_point


def unmount_path(path, logger=None, lazy_fallback=False):
    """Unmount a mount point safely."""

    path = Path(path)

    if not is_mountpoint(path):
        return True

    result = subprocess.run(
        ["umount", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode != 0 and lazy_fallback:
        if logger:
            logger.warning(
                "Normal unmount failed for %s. Trying lazy unmount.",
                path,
            )

        result = subprocess.run(
            ["umount", "-l", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )

    if result.returncode != 0:
        message = result.stderr.strip() or "Unknown unmount error"
        raise BuildError(
            f"Could not unmount {path}: {message}"
        )

    if logger:
        logger.info("Unmounted: %s", path)

    return True


def unmount_source_iso(mount_point, logger=None):
    """Unmount the source ISO."""

    return unmount_path(mount_point, logger=logger)


class ChrootMountManager:
    """
    Prepare chroot DNS without exposing host devices or kernel interfaces.

    Each chroot command creates its own Bubblewrap PID and mount namespaces.
    """

    def __init__(self, chroot_dir, logger=None):
        self.chroot_dir = Path(chroot_dir).resolve()
        self.logger = logger
        self.mounted_paths = []
        self.resolv_backup = None
        self.resolv_path = self.chroot_dir / "etc/resolv.conf"

    def _prepare_resolv_conf(self):
        """Temporarily use host DNS while preserving the original chroot entry."""

        if not self.resolv_path.parent.is_dir():
            raise BuildError("Chroot /etc directory does not exist.")

        # Preserve the original entry, including dangling symlinks.
        if self.resolv_path.is_symlink():
            self.resolv_backup = {
                "kind": "symlink",
                "target": os.readlink(self.resolv_path),
            }

        elif self.resolv_path.exists():
            if not self.resolv_path.is_file():
                raise BuildError(
                    "Chroot /etc/resolv.conf is not a regular file or symlink."
                )

            metadata = self.resolv_path.stat()

            self.resolv_backup = {
                "kind": "file",
                "content": self.resolv_path.read_bytes(),
                "mode": metadata.st_mode & 0o7777,
                "uid": metadata.st_uid,
                "gid": metadata.st_gid,
            }

        else:
            self.resolv_backup = {"kind": "missing"}

        host_resolv = Path("/etc/resolv.conf")

        if not host_resolv.is_file():
            raise BuildError("Host /etc/resolv.conf is unavailable.")

        host_content = host_resolv.read_bytes()

        if self.resolv_path.is_symlink() or self.resolv_path.exists():
            self.resolv_path.unlink()

        self.resolv_path.write_bytes(host_content)
        self.resolv_path.chmod(0o644)

        if self.logger:
            self.logger.info(
                "Temporary host DNS configuration installed in chroot."
            )

    def _restore_resolv_conf(self):
        """Restore the exact original chroot resolv.conf entry."""

        if self.resolv_backup is None:
            return

        backup = self.resolv_backup

        if self.resolv_path.is_symlink() or self.resolv_path.exists():
            if not self.resolv_path.is_file() and not self.resolv_path.is_symlink():
                raise BuildError(
                    "Cannot restore resolv.conf: destination is not a file."
                )
            self.resolv_path.unlink()

        if backup["kind"] == "symlink":
            self.resolv_path.symlink_to(backup["target"])

        elif backup["kind"] == "file":
            self.resolv_path.write_bytes(backup["content"])
            os.chown(self.resolv_path, backup["uid"], backup["gid"])
            self.resolv_path.chmod(backup["mode"])

        elif backup["kind"] != "missing":
            raise BuildError("Unknown resolv.conf backup type.")

        self.resolv_backup = None

        if self.logger:
            self.logger.info("Original chroot resolv.conf restored.")

    def mount(self):
        """Prepare DNS and reject pre-existing host filesystem mounts."""

        if not self.chroot_dir.is_dir():
            raise BuildError(
                f"Chroot directory does not exist: {self.chroot_dir}"
            )

        dev = self.chroot_dir / "dev"
        dev_pts = dev / "pts"
        proc = self.chroot_dir / "proc"
        sys = self.chroot_dir / "sys"

        required_dirs = [dev, dev_pts, proc, sys]

        for directory in required_dirs:
            if not directory.is_dir():
                raise BuildError(
                    f"Required chroot directory missing: {directory}"
                )

        exposed_mounts = [
            directory
            for directory in required_dirs
            if is_mountpoint(directory)
        ]
        if exposed_mounts:
            raise BuildError(
                "Refusing to continue with host filesystems mounted in the "
                "chroot: "
                + ", ".join(str(path) for path in exposed_mounts)
            )

        try:
            self._prepare_resolv_conf()

            if self.logger:
                self.logger.info(
                    "Host device, process, and sysfs mounts are not exposed "
                    "to the chroot."
                )

        except Exception:
            self.unmount()
            raise

    def unmount(self):
        """Unmount all managed chroot filesystems in reverse order."""

        errors = []

        for path in reversed(self.mounted_paths[:]):
            try:
                unmount_path(path, logger=self.logger)
                self.mounted_paths.remove(path)
            except Exception as error:
                errors.append(str(error))

        if not self.mounted_paths:
            try:
                self._restore_resolv_conf()
            except Exception as error:
                errors.append(
                    f"Could not restore chroot resolv.conf: {error}"
                )

        if errors:
            raise BuildError("\n".join(errors))

        if self.logger:
            self.logger.info("Chroot special mounts cleaned up.")

        return True
