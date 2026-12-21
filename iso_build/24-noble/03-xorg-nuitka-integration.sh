#!/usr/bin/env bash
# noble/03-xorg-nuitka-integration.sh
#
# PHASE 3 — Nuitka Directory & Display Server Integration (Ubuntu 24.04 Noble)
#
# Prerequisite: Phase 2 (02-chroot-debloat.sh) must have completed
# successfully, with /dev, /dev/pts, /proc, /sys still bind-mounted into
# noble/edit-chroot/.
#
# What this does:
#   1. Verifies chroot special filesystems are mounted
#   2. Copies your Nuitka standalone build folder (path set in
#      common/version.conf as NUITKA_SRC_HOST) into the chroot at
#      /opt/.phoenix/TruWipe
#   3. Copies payloads/xorg-nuitka-payload.sh into the chroot and runs it,
#      which: drops i386 multiarch, installs the minimal Xorg/openbox
#      stack, and runs ldd against the Nuitka binary to catch missing
#      shared library dependencies now rather than at boot.

set -euo pipefail

echo "Legacy integration phase is disabled: it contains unapproved APT operations." >&2
exit 78

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NOBLE_ROOT="$PROJECT_ROOT/24-noble"
CHROOT_DIR="$NOBLE_ROOT/edit-chroot"
PAYLOAD_SRC="$NOBLE_ROOT/payloads/xorg-nuitka-payload.sh"
PAYLOAD_DEST="$CHROOT_DIR/tmp/xorg-nuitka-payload.sh"
NUITKA_DEST_IN_CHROOT="$CHROOT_DIR/opt/.phoenix/TruWipe"

export LOG_MODULE="24-noble.phase3.xorg_nuitka"

# shellcheck source=../common/functions.sh
source "$PROJECT_ROOT/common/functions.sh"
# shellcheck source=../common/version.conf
source "$PROJECT_ROOT/common/version.conf"

: "${NUITKA_SRC_HOST:?NUITKA_SRC_HOST must be set in common/version.conf}"

require_root
require_commands chroot mountpoint rsync du

log_info "Project root: $PROJECT_ROOT"
log_info "Nuitka source (host): $NUITKA_SRC_HOST"

if [[ ! -f "$PAYLOAD_SRC" ]]; then
    log_err "Payload script not found: $PAYLOAD_SRC"
    exit 1
fi

if [[ ! -d "$NUITKA_SRC_HOST" ]]; then
    log_err "Nuitka build folder not found at: $NUITKA_SRC_HOST"
    log_err "Edit NUITKA_SRC_HOST in common/version.conf if the path has changed."
    exit 1
fi
log_ok "Found Nuitka build folder: $NUITKA_SRC_HOST ($(du -sh "$NUITKA_SRC_HOST" | cut -f1))"

# ---- Verify Phase 1/2 state is intact --------------------------------------

for mp in dev dev/pts proc sys; do
    if ! mountpoint -q "$CHROOT_DIR/$mp"; then
        log_err "$CHROOT_DIR/$mp is not mounted."
        log_err "Phase 1 (01-extract-mount.sh) must have run and left mounts intact."
        log_err "If you ran unmount.sh since then, re-run 01-extract-mount.sh"
        log_err "and 02-chroot-debloat.sh before this script."
        exit 1
    fi
done
log_ok "Chroot special filesystems confirmed mounted."

register_cleanup_trap "$CHROOT_DIR"

# ---- Copy the Nuitka build folder into the chroot --------------------------

log_info "Copying Nuitka build folder into chroot at /opt/.phoenix/TruWipe ..."
mkdir -p "$(dirname "$NUITKA_DEST_IN_CHROOT")"

if [[ -d "$NUITKA_DEST_IN_CHROOT" ]]; then
    log_warn "Destination already exists — it will be overwritten with the current build."
    rm -rf "$NUITKA_DEST_IN_CHROOT"
fi

rsync -a --info=progress2 "$NUITKA_SRC_HOST"/ "$NUITKA_DEST_IN_CHROOT"/
log_ok "Nuitka build folder copied to $NUITKA_DEST_IN_CHROOT"

# ---- Copy payload into chroot and execute -----------------------------------

log_info "Copying Xorg/Nuitka integration payload into chroot..."
mkdir -p "$CHROOT_DIR/tmp"
cp "$PAYLOAD_SRC" "$PAYLOAD_DEST"
chmod +x "$PAYLOAD_DEST"

log_info "Executing payload inside chroot (installing Xorg/openbox, this will take a few minutes)..."
chroot "$CHROOT_DIR" /bin/bash /tmp/xorg-nuitka-payload.sh

log_ok "Payload finished executing inside chroot."

# ---- Cleanup -----------------------------------------------------------------

log_info "Removing payload script from chroot..."
rm -f "$PAYLOAD_DEST"

log_ok "Phase 3 complete."
log_info "Nuitka app is at: /opt/.phoenix/TruWipe (inside the chroot)"
log_info "Review the executable candidates and any MISSING SHARED LIBRARIES"
log_info "output above before proceeding."
log_info ""
log_warn "Special filesystems (dev, dev/pts, proc, sys) remain mounted for Phase 4."
log_warn "Do not rm -rf $CHROOT_DIR until you run noble/unmount.sh."

# Deliberately do NOT unmount here — Phase 4 needs the chroot special
# filesystems still mounted to configure autostart/kiosk launch.
trap - EXIT
