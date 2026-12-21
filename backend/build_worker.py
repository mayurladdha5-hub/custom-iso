import json
import shutil
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from backend.config_manager import (
    BuildConfig,
    DISPOSABLE_BUILD_ROOT,
    validate_config,
)


HELPER_PATH = Path(__file__).resolve().parent / "privileged_build.py"

WORKSPACE_ROOT = DISPOSABLE_BUILD_ROOT


class BuildWorker(QThread):
    """Launch the trusted privileged helper outside the GUI thread."""

    progress_updated = pyqtSignal(int, str)
    status_updated = pyqtSignal(str)
    debloat_plan_ready = pyqtSignal(dict)
    build_succeeded = pyqtSignal(str, str, str)
    build_failed = pyqtSignal(str)
    build_cancelled = pyqtSignal(str)

    def __init__(
        self,
        source_iso,
        truwipe_build,
        output_iso,
        parent=None,
        os_type="Ubuntu (Linux)",
        os_version="24.04.4 LTS",
        aggressive_debloat=True,
    ):
        super().__init__(parent)

        self.os_type = os_type
        self.os_version = os_version
        self.workspace_path = WORKSPACE_ROOT / (
            f"bootfix-{uuid.uuid4().hex}"
        )
        self.config = BuildConfig(
            source_iso=Path(source_iso),
            truwipe_build=Path(truwipe_build),
            output_iso=Path(output_iso),
            aggressive_debloat=True if aggressive_debloat is None else bool(aggressive_debloat or True),
            os_version=os_version,
            project_root=Path(__file__).resolve().parent.parent,
            workspace=self.workspace_path,
        )

        self._cancel_event = threading.Event()
        self.output_path = None
        self.recovery_username = None
        self.recovery_password = None
        self.error_message = None
        self.process = None
        self.cancel_file = None
        self.pending_debloat_plan_hash = None
        self._approval_lock = threading.Lock()

    def cancel(self):
        self.request_cancel()

    def request_cancel(self):
        """Request cancellation at the next safe build checkpoint."""
        self._cancel_event.set()

        if self.cancel_file:
            try:
                self.cancel_file.write_text("cancel\n", encoding="utf-8")
            except OSError:
                pass
        self.respond_debloat_approval(None)

    def respond_debloat_approval(self, plan_hash):
        """Return the user's explicit plan-hash approval to the privileged helper."""
        with self._approval_lock:
            if self.pending_debloat_plan_hash is None or self.process is None:
                return None
            approved = (
                isinstance(plan_hash, str)
                and plan_hash == self.pending_debloat_plan_hash
            )
            response = {
                "approved": approved,
                "plan_hash": plan_hash if approved else None,
            }
            try:
                self.process.stdin.write(json.dumps(response) + "\n")
                self.process.stdin.flush()
            except (AttributeError, OSError, BrokenPipeError):
                return None
            self.pending_debloat_plan_hash = None
            return approved

    @property
    def cancellation_requested(self):
        return self._cancel_event.is_set()

    def handle_event(self, event):
        event_type = event.get("type")

        if event_type == "progress":
            self.progress_updated.emit(
                int(event.get("value", 0)),
                str(event.get("message", "")),
            )

        elif event_type == "status":
            self.status_updated.emit(str(event.get("message", "")))

        elif event_type == "debloat_plan":
            plan_hash = event.get("plan_hash")
            if isinstance(plan_hash, str):
                with self._approval_lock:
                    self.pending_debloat_plan_hash = plan_hash
                self.debloat_plan_ready.emit(event)

        elif event_type == "success":
            self.output_path = Path(event["path"]).resolve()
            self.recovery_username = str(event.get("recovery_username", ""))
            self.recovery_password = str(event.get("recovery_password", ""))

        elif event_type in ("error", "cancelled"):
            self.error_message = str(
                event.get("message", "Unknown build error.")
            )

    def run(self):
        if shutil.which("pkexec") is None:
            self.error_message = "pkexec is not installed."
            self.build_failed.emit(self.error_message)
            return

        if not HELPER_PATH.is_file():
            self.error_message = (
                "Privileged helper is not installed.\n"
                f"Expected location: {HELPER_PATH}"
            )
            self.build_failed.emit(self.error_message)
            return

        if self.cancellation_requested:
            self.build_cancelled.emit("Build cancelled before starting.")
            return

        try:
            validate_config(self.config)

            cancel_directory = Path(
                tempfile.mkdtemp(prefix="truwipe_iso_cancel_")
            )
            self.cancel_file = cancel_directory / "cancel"

            command = [
                "pkexec",
                "/usr/bin/python3",
                str(HELPER_PATH),
                "--source-iso",
                str(self.config.source_iso),
                "--truwipe-build",
                str(self.config.truwipe_build),
                "--output-iso",
                str(self.config.output_iso),
                "--project-root",
                str(self.config.project_root),
                "--workspace",
                str(self.workspace_path),
                "--cancel-file",
                str(self.cancel_file),
                "--os-version",
                str(self.os_version),
            ]
            if self.config.aggressive_debloat:
                command.append("--aggressive-debloat")

            self.progress_updated.emit(
                0,
                "Waiting for administrator authorization...",
            )

            self.process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )

            stderr_lines = []

            def read_stderr():
                for line in self.process.stderr:
                    stderr_lines.append(line.rstrip())

            stderr_thread = threading.Thread(
                target=read_stderr,
                daemon=True,
            )
            stderr_thread.start()

            # Helper writes one JSON object per stdout line.
            for line in self.process.stdout:
                line = line.strip()

                if not line:
                    continue

                try:
                    event = json.loads(line)
                    self.handle_event(event)

                except (json.JSONDecodeError, ValueError) as error:
                    stderr_lines.append(
                        f"Invalid helper output: {line} ({error})"
                    )

            return_code = self.process.wait()
            stderr_thread.join(timeout=5)

            if self.output_path is not None and return_code == 0:
                self.build_succeeded.emit(
                    str(self.output_path),
                    self.recovery_username or "",
                    self.recovery_password or "",
                )
                return

            if self.error_message:
                message = self.error_message
            elif self.cancellation_requested:
                message = "Build cancellation was requested."
            else:
                message = (
                    "Privileged build failed or authorization was denied."
                )

            if stderr_lines:
                message += "\n\nDetails:\n" + "\n".join(stderr_lines[-15:])

            self.error_message = message

            if self.cancellation_requested and return_code == 130:
                self.build_cancelled.emit(message)
            else:
                self.build_failed.emit(message)

        except Exception as error:
            self.error_message = str(error)
            self.build_failed.emit(self.error_message)

        finally:
            self.process = None

            if self.cancel_file:
                try:
                    cancel_directory = self.cancel_file.parent
                    self.cancel_file.unlink(missing_ok=True)
                    cancel_directory.rmdir()
                except OSError:
                    pass
