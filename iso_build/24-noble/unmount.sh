#!/usr/bin/env bash
# noble/unmount.sh
#
# Safety script — run this any time you need to stop mid-workflow, or if
# you suspect /proc, /sys, /dev, /dev/pts are still bind-mounted inside
# noble/edit-chroot/. Safe to run even if nothing is mounted (no-op).
#
# ALWAYS run this before: rm -rf edit-chroot/, rebooting the host, or
# walking away from the project for an extended period.

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHROOT_DIR="$PROJECT_ROOT/24-noble/edit-chroot"
ISO_MOUNT="$PROJECT_ROOT/24-noble/iso-mount"

# shellcheck source=../common/functions.sh
export LOG_MODULE="24-noble.unmount"
source "$PROJECT_ROOT/common/functions.sh"

require_root

unmount_chroot_special "$CHROOT_DIR"
unmount_source_iso "$ISO_MOUNT"

log_ok "All known mounts for the Noble build have been cleared."
log_info "It is now safe to delete, move, or rebuild $CHROOT_DIR"
