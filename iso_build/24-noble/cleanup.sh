#!/usr/bin/env bash
# noble/cleanup.sh
#
# Wipes all intermediate build state for a guaranteed fresh start:
#   - edit-chroot/   (the working rootfs)
#   - iso-extract/   (extracted source ISO contents)
#   - build-output/  (previous ISOs, staging tree)
#   - logs/          (previous iso-build-*.log / iso-packages-*.log files)
#
# NEVER touched: noble/iso/ (your source ISO) and common/version.conf.
#
# Run this before build.sh whenever you want a guaranteed clean rebuild.
# If you skip this and run build.sh directly on top of existing state,
# individual phase scripts will do what they can (e.g. Phase 1 will
# prompt before wiping a non-empty edit-chroot/, Phase 5 will reuse an
# already-built squashfs) — but for a true from-scratch build, always
# run this first.
#
# Usage:
#   sudo ./cleanup.sh

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NOBLE_ROOT="$PROJECT_ROOT/24-noble"

export LOG_MODULE="24-noble.cleanup"

# shellcheck source=../common/functions.sh
source "$PROJECT_ROOT/common/functions.sh"

require_root

log_warn "This will WIPE:"
log_warn "  - $NOBLE_ROOT/edit-chroot/"
log_warn "  - $NOBLE_ROOT/iso-extract/"
log_warn "  - $NOBLE_ROOT/build-output/ (previous ISOs, staging)"
log_warn "  - $NOBLE_ROOT/logs/ (previous build logs)"
log_warn ""
log_warn "Preserved: $NOBLE_ROOT/iso/ (source ISO) and common/version.conf"
log_warn ""
read -r -p "Type 'yes' to proceed with cleanup: " confirm
if [[ "$confirm" != "yes" ]]; then
    log_err "Aborted by user."
    exit 1
fi

log_info "Clearing any stale chroot mounts from a previous run..."
"$NOBLE_ROOT/unmount.sh" || true

log_info "Wiping edit-chroot/, iso-extract/, build-output/, and logs/ contents..."
rm -rf "${NOBLE_ROOT:?}/edit-chroot"/*
rm -rf "${NOBLE_ROOT:?}/iso-extract"/*
rm -rf "${NOBLE_ROOT:?}/build-output"/*
rm -rf "${NOBLE_ROOT:?}/logs"/*

log_ok "Cleanup complete. Ready for a fresh build via noble/build.sh"
