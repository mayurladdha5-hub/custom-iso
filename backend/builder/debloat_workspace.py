"""Safety helpers for isolated, recoverable debloat build workspaces."""

import hashlib
import json
import math
import re
import shutil
from pathlib import Path

from backend.builder.common_functions import BuildError


SNAPSHOT_DIRECTORY = "pre-debloat-snapshot"
SNAPSHOT_COMPLETE_MARKER = "DEBLOAT_SNAPSHOT_COMPLETE"
DEBLOAT_VERIFIED_MARKER = "DEBLOAT_VERIFIED"
DEBLOAT_FAILED_MARKER = "DEBLOAT_FAILED"
DEBLOAT_IN_PROGRESS_MARKER = "DEBLOAT_IN_PROGRESS"
TRANSACTION_EVIDENCE = "debloat-actual-transaction.json"
POST_INVENTORY = "debloat-post-transaction-packages.json"
SNAPSHOT_SPACE_RESERVE_BYTES = 1024 * 1024 * 1024


def preflight_snapshot_space(source_root, snapshot_parent, run_command):
    """Require room for a full rootfs snapshot plus a conservative reserve."""
    source_root = Path(source_root).resolve()
    snapshot_parent = Path(snapshot_parent).resolve()
    if not snapshot_parent.is_dir():
        raise BuildError(
            f"Snapshot destination parent is missing: {snapshot_parent}"
        )

    usage = run_command(
        [
            "du",
            "-sx",
            "--apparent-size",
            "--block-size=1",
            "--",
            str(source_root),
        ]
    )
    if usage.returncode != 0:
        raise BuildError("Could not measure filesystem size before snapshot.")
    try:
        source_bytes = int((usage.stdout or "").split()[0])
    except (IndexError, ValueError) as error:
        raise BuildError("Could not parse filesystem size before snapshot.") from error

    required_bytes = source_bytes + max(
        SNAPSHOT_SPACE_RESERVE_BYTES,
        math.ceil(source_bytes * 0.10),
    )
    available_bytes = shutil.disk_usage(snapshot_parent).free
    if available_bytes < required_bytes:
        raise BuildError(
            "Insufficient disk space for recoverable snapshot: "
            f"need at least {required_bytes:,} bytes, "
            f"have {available_bytes:,} bytes free."
        )
    return required_bytes


def validate_new_disposable_workspace(workspace, workspace_root):
    """Require the GUI's fresh per-build workspace for aggressive debloating."""
    workspace = Path(workspace).resolve()
    workspace_root = Path(workspace_root).resolve()
    if workspace.parent != workspace_root or not re.fullmatch(
        r"bootfix-[0-9a-f]{32}", workspace.name
    ):
        raise BuildError(
            "Aggressive debloating requires a dedicated per-build workspace "
            "under "
            f"{workspace_root}; refusing shared or caller-selected paths."
        )
    if workspace.exists():
        raise BuildError(
            f"Aggressive debloating requires a new disposable workspace: {workspace}"
        )
    return workspace


def create_recoverable_snapshot(source_root, snapshot_root, run_command):
    """Copy a package filesystem and verify the copy before APT may run."""
    source_root = Path(source_root).resolve()
    snapshot_root = Path(snapshot_root).resolve()
    if not source_root.is_dir():
        raise BuildError(f"Cannot snapshot missing filesystem: {source_root}")
    if (
        snapshot_root == source_root
        or source_root in snapshot_root.parents
        or snapshot_root in source_root.parents
    ):
        raise BuildError(
            "The recovery snapshot must be outside the filesystem being copied."
        )
    if snapshot_root.exists():
        raise BuildError(
            f"Refusing to overwrite a recoverable filesystem snapshot: {snapshot_root}"
        )

    preflight_snapshot_space(source_root, snapshot_root.parent, run_command)

    snapshot_root.mkdir(parents=True, mode=0o700)
    source_arg = str(source_root) + "/"
    snapshot_arg = str(snapshot_root) + "/"
    copied = run_command(
        ["rsync", "-aHAX", "--numeric-ids", "--", source_arg, snapshot_arg]
    )
    if copied.returncode != 0:
        raise BuildError("Recoverable pre-debloat snapshot copy failed.")
    verification = run_command(
        [
            "rsync",
            "-aHAXnci",
            "--numeric-ids",
            "--delete",
            "--out-format=%i %n",
            "--",
            source_arg,
            snapshot_arg,
        ]
    )
    if verification.returncode != 0 or (verification.stdout or "").strip():
        raise BuildError(
            "Recoverable pre-debloat snapshot did not verify against the "
            "extracted filesystem."
        )
    return snapshot_root


def restore_disposable_root(snapshot_root, destination_root, run_command):
    """Restore only this workspace's edit-chroot from its retained snapshot."""
    snapshot_root = Path(snapshot_root).resolve()
    destination_root = Path(destination_root).resolve()
    workspace = snapshot_root.parent
    if (
        snapshot_root.name != SNAPSHOT_DIRECTORY
        or destination_root != workspace / "edit-chroot"
        or not (workspace / SNAPSHOT_COMPLETE_MARKER).is_file()
    ):
        raise BuildError(
            "Refusing to restore from a path outside the verified disposable "
            "build workspace."
        )
    if not snapshot_root.is_dir() or not destination_root.is_dir():
        raise BuildError("Snapshot or disposable root is missing during restore.")

    restored = run_command(
        [
            "rsync",
            "-aHAX",
            "--numeric-ids",
            "--delete",
            "--",
            str(snapshot_root) + "/",
            str(destination_root) + "/",
        ]
    )
    if restored.returncode != 0:
        raise BuildError("Could not restore disposable root from snapshot.")
    verification = run_command(
        [
            "rsync",
            "-aHAXnci",
            "--numeric-ids",
            "--delete",
            "--out-format=%i %n",
            "--",
            str(snapshot_root) + "/",
            str(destination_root) + "/",
        ]
    )
    if verification.returncode != 0 or (verification.stdout or "").strip():
        raise BuildError("Restored disposable root did not match its snapshot.")
    return destination_root


def verify_debloat_workspace(workspace, aggressive_debloat):
    """Prevent an unverified or failed debloat workspace reaching Phase 5."""
    workspace = Path(workspace)
    failed = workspace / DEBLOAT_FAILED_MARKER
    in_progress = workspace / DEBLOAT_IN_PROGRESS_MARKER
    if failed.exists() or in_progress.exists():
        raise BuildError(
            "Debloat workspace is failed or incomplete; it cannot be used "
            f"for ISO generation: {failed if failed.exists() else in_progress}"
        )
    if not aggressive_debloat:
        return True

    snapshot = workspace / SNAPSHOT_DIRECTORY
    complete = workspace / SNAPSHOT_COMPLETE_MARKER
    verified = workspace / DEBLOAT_VERIFIED_MARKER
    package_db = snapshot / "var/lib/dpkg/status"
    inventory = workspace / "debloat-preflight-packages.txt"
    transaction = workspace / TRANSACTION_EVIDENCE
    post_inventory = workspace / POST_INVENTORY
    missing = [
        str(path)
        for path in (
            snapshot,
            complete,
            verified,
            package_db,
            inventory,
            transaction,
            post_inventory,
        )
        if not path.exists()
    ]
    if missing:
        raise BuildError(
            "Aggressive debloat workspace is missing its verified snapshot "
            "or package audit records: " + ", ".join(missing)
        )
    complete_text = complete.read_text(encoding="utf-8")
    pre_hash = hashlib.sha256(inventory.read_bytes()).hexdigest()
    if f"package_inventory_sha256={pre_hash}\n" not in complete_text:
        raise BuildError("Pre-debloat snapshot inventory hash is invalid.")
    verified_text = verified.read_text(encoding="utf-8")
    transaction_hash = hashlib.sha256(transaction.read_bytes()).hexdigest()
    post_hash = hashlib.sha256(post_inventory.read_bytes()).hexdigest()
    if (
        f"transaction_evidence_sha256={transaction_hash}\n" not in verified_text
        or f"post_inventory_sha256={post_hash}\n" not in verified_text
    ):
        raise BuildError("Post-debloat transaction verification hashes are invalid.")
    return True
