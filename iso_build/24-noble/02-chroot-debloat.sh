#!/usr/bin/env bash
# noble/02-chroot-debloat.sh
#
# PHASE 2 — Chroot Debloating & Stripping (Ubuntu 24.04 Noble)
#
# Prerequisite: Phase 1 (01-extract-mount.sh) must have completed
# successfully and left /dev, /dev/pts, /proc, /sys bind-mounted into
# noble/edit-chroot/. This script verifies that before doing anything.
#
# What this does:
#   1. Verifies chroot special filesystems are mounted (fails loudly if not)
#   2. Copies payloads/debloat-payload.sh into the chroot
#   3. Executes it via `chroot`, non-interactively
#   4. Removes the payload script from the chroot afterward
#
# After this completes, edit-chroot/ has had desktop apps, snap/flatpak,
# telemetry agents, and GNOME Shell purged, plus docs/man/locales
# stripped and apt caches cleared. Ready for Phase 3 (installing the
# minimal X/openbox stack and the Nuitka app).

set -euo pipefail

echo "Legacy APT purge phase is disabled: it does not enforce the Python safety gates." >&2
exit 78

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NOBLE_ROOT="$PROJECT_ROOT/24-noble"
CHROOT_DIR="$NOBLE_ROOT/edit-chroot"
PAYLOAD_SRC="$NOBLE_ROOT/payloads/debloat-payload.sh"
PAYLOAD_DEST="$CHROOT_DIR/tmp/debloat-payload.sh"

# shellcheck source=../common/functions.sh
export LOG_MODULE="24-noble.phase2.debloat"
source "$PROJECT_ROOT/common/functions.sh"

require_root
require_commands chroot mountpoint du

log_info "Project root: $PROJECT_ROOT"

if [[ ! -f "$PAYLOAD_SRC" ]]; then
    log_err "Payload script not found: $PAYLOAD_SRC"
    exit 1
fi

# ---- Verify Phase 1 state is intact ----------------------------------------

for mp in dev dev/pts proc sys; do
    if ! mountpoint -q "$CHROOT_DIR/$mp"; then
        log_err "$CHROOT_DIR/$mp is not mounted."
        log_err "Phase 1 (01-extract-mount.sh) must be run first and left mounted."
        log_err "If you ran unmount.sh since then, re-run 01-extract-mount.sh."
        exit 1
    fi
done
log_ok "Chroot special filesystems confirmed mounted."

register_cleanup_trap "$CHROOT_DIR"

# ---- Copy payload into chroot and execute ----------------------------------

log_info "Copying debloat payload into chroot..."
mkdir -p "$CHROOT_DIR/tmp"
cp "$PAYLOAD_SRC" "$PAYLOAD_DEST"
chmod +x "$PAYLOAD_DEST"

log_info "Executing debloat payload inside chroot (this will take several minutes)..."
log_warn "Do not interrupt this step — apt operations mid-purge can leave dpkg"
log_warn "in an inconsistent state that is painful to recover from manually."

chroot "$CHROOT_DIR" /bin/bash /tmp/debloat-payload.sh

log_ok "Debloat payload finished executing inside chroot."

# ---- Cleanup ----------------------------------------------------------------

log_info "Removing payload script from chroot..."
rm -f "$PAYLOAD_DEST"

log_ok "Phase 2 complete."
log_info "Chroot rootfs at $CHROOT_DIR has been debloated."
log_info ""
log_warn "Special filesystems (dev, dev/pts, proc, sys) remain mounted for Phase 3."
log_warn "Do not rm -rf $CHROOT_DIR until you run noble/unmount.sh."

# Deliberately do NOT unmount here — Phase 3 needs the chroot special
# filesystems still mounted to install xorg/openbox and resolve deps.
trap - EXIT
