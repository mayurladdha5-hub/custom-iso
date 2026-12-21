#!/usr/bin/env bash
# noble/04-kiosk-autostart.sh
#
# PHASE 4 — Kiosk / Autostart Configuration (Ubuntu 24.04 Noble)
#
# Prerequisite: Phase 3 (03-xorg-nuitka-integration.sh) must have
# completed successfully, with /dev, /dev/pts, /proc, /sys still
# bind-mounted into noble/edit-chroot/.
#
# What this does:
#   1. Verifies chroot special filesystems are mounted
#   2. Copies payloads/kiosk-autostart-payload.sh into the chroot and
#      runs it — creates the kiosk user, configures passwordless sudo,
#      masks all getty units, installs kiosk.service (systemd unit that
#      launches X directly, no login process, no console text), plus
#      .xinitrc, openbox autostart wired to launch TruWipe, and Xorg
#      VT-switch lockdown.
#
# After this completes, edit-chroot/ boots straight to TruWipe fullscreen
# with a genuinely silent boot — no login banner, no MOTD, no Xorg startup
# log visible on screen (all diverted to the systemd journal instead).
# Ready for Phase 5 (recompression and final ISO generation).

set -euo pipefail

echo "Legacy ISO build phases are disabled. Use the gated Python build workflow." >&2
exit 78

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NOBLE_ROOT="$PROJECT_ROOT/24-noble"
CHROOT_DIR="$NOBLE_ROOT/edit-chroot"
PAYLOAD_SRC="$NOBLE_ROOT/payloads/kiosk-autostart-payload.sh"
PAYLOAD_DEST="$CHROOT_DIR/tmp/kiosk-autostart-payload.sh"

export LOG_MODULE="24-noble.phase4.kiosk_autostart"

# shellcheck source=../common/functions.sh
source "$PROJECT_ROOT/common/functions.sh"

require_root
require_commands chroot mountpoint

log_info "Project root: $PROJECT_ROOT"

if [[ ! -f "$PAYLOAD_SRC" ]]; then
    log_err "Payload script not found: $PAYLOAD_SRC"
    exit 1
fi

# ---- Verify Phase 1/2/3 state is intact ------------------------------------

for mp in dev dev/pts proc sys; do
    if ! mountpoint -q "$CHROOT_DIR/$mp"; then
        log_err "$CHROOT_DIR/$mp is not mounted."
        log_err "Phases 1-3 must have run and left mounts intact."
        log_err "If you ran unmount.sh since then, re-run 01, 02, and 03 first."
        exit 1
    fi
done
log_ok "Chroot special filesystems confirmed mounted."

if [[ ! -f "$CHROOT_DIR/opt/.phoenix/TruWipe/TruWipe" ]]; then
    log_err "TruWipe binary not found at /opt/.phoenix/TruWipe/TruWipe inside the chroot."
    log_err "Run Phase 3 (03-xorg-nuitka-integration.sh) first."
    exit 1
fi
log_ok "Confirmed TruWipe binary present in chroot."

register_cleanup_trap "$CHROOT_DIR"

# ---- Copy payload into chroot and execute -----------------------------------

log_info "Copying kiosk autostart payload into chroot..."
mkdir -p "$CHROOT_DIR/tmp"
cp "$PAYLOAD_SRC" "$PAYLOAD_DEST"
chmod +x "$PAYLOAD_DEST"

log_info "Executing payload inside chroot..."
chroot "$CHROOT_DIR" /bin/bash /tmp/kiosk-autostart-payload.sh

log_ok "Payload finished executing inside chroot."

# ---- Cleanup -----------------------------------------------------------------

log_info "Removing payload script from chroot..."
rm -f "$PAYLOAD_DEST"

log_ok "Phase 4 complete."
log_info ""
log_info "Kiosk boot chain configured:"
log_info "  kiosk.service (systemd, no login process, no console output)"
log_info "  -> startx -> .xinitrc -> xrandr --auto -> openbox-session"
log_info "  -> openbox autostart -> TruWipe (fullscreen, self-managed)"
log_info "  -> on exit: openbox --exit -> startx exits -> kiosk.service restarts (Restart=always)"
log_info ""
log_info "All getty units masked; Xorg/journal output redirected to the"
log_info "systemd journal, not the visible console — silent boot end to end."
log_info ""
log_warn "Special filesystems (dev, dev/pts, proc, sys) remain mounted for Phase 5."
log_warn "Do not rm -rf $CHROOT_DIR until you run noble/unmount.sh."

# Deliberately do NOT unmount here — Phase 5 needs the chroot special
# filesystems still mounted for final cleanup steps before repackaging.
trap - EXIT
