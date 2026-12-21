#!/usr/bin/env bash
# noble/01-extract-mount.sh
#
# PHASE 1 — ISO Extraction & Mount Setup (Ubuntu 24.04 Noble)
#
# What this does, in order:
#   1. Auto-detects the source ISO in noble/iso/ (never downloads it)
#   2. Loop-mounts the ISO read-only
#   3. Copies its contents to a working directory (iso-extract/)
#   4. Extracts filesystem.squashfs into edit-chroot/ (this becomes our rootfs)
#   5. Bind-mounts /dev, /dev/pts, /proc, /sys into edit-chroot/
#
# After this script finishes successfully, edit-chroot/ is ready to
# `chroot` into for Phase 2 (debloating).
#
# SAFETY: special filesystems (/proc,/sys,/dev) are bind-mounted into
# edit-chroot/. Do NOT rm -rf edit-chroot/ or reboot the host while
# these are mounted — always run unmount.sh (or let this script's
# own trap fire) before touching that directory outside of a chroot.

set -euo pipefail

echo "Legacy ISO build phases are disabled. Use the gated Python build workflow." >&2
exit 78

# ---- Paths ----------------------------------------------------------------

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NOBLE_ROOT="$PROJECT_ROOT/24-noble"

ISO_MOUNT="$NOBLE_ROOT/iso-mount"
ISO_EXTRACT="$NOBLE_ROOT/iso-extract"
CHROOT_DIR="$NOBLE_ROOT/edit-chroot"

# Noble (24.04+) Desktop ISOs use LAYERED squashfs (type: fsimage-layered
# in casper/install-sources.yaml). Layers are NOT purely additive: they can
# contain hardlinks and overlay whiteouts, so unsquashfs -f cannot merge them.
# We stack them with a read-only overlayfs and rsync the merged view out.
# minimal.standard.live.squashfs MUST be included: it carries the kernel,
# /lib/modules, firmware and initrd tooling. Phase 2 purges its casper UI.
SQUASHFS_LAYERS=(
    "casper/minimal.squashfs"
    "casper/minimal.standard.squashfs"
    "casper/minimal.standard.live.squashfs"
)

export LOG_MODULE="24-noble.phase1.extract"

# shellcheck source=../common/functions.sh
source "$PROJECT_ROOT/common/functions.sh"

# ---- Pre-flight -------------------------------------------------------------

require_root
require_commands mount umount rsync unsquashfs mksquashfs du mountpoint

log_info "Project root: $PROJECT_ROOT"
log_info "Noble root:   $NOBLE_ROOT"

# Auto-detect rather than hardcode an exact filename — works with any
# Ubuntu point-release ISO you drop in noble/iso/, no script edits needed.
ISO_PATH="$(detect_source_iso "$NOBLE_ROOT/iso")"
require_iso_present "$ISO_PATH"

if mountpoint -q "$CHROOT_DIR/proc" 2>/dev/null || mountpoint -q "$CHROOT_DIR/dev" 2>/dev/null; then
    log_err "$CHROOT_DIR already has special filesystems mounted."
    log_err "Run noble/unmount.sh first, then re-run this script."
    exit 1
fi

if [[ -d "$CHROOT_DIR" && -n "$(ls -A "$CHROOT_DIR" 2>/dev/null)" ]]; then
    log_warn "$CHROOT_DIR is not empty. It will be wiped and re-extracted."
    # read -p's prompt text is written to stderr, which build.sh redirects
    # into the packages log along with everything else — making it
    # invisible while read still silently blocks on stdin. Force this
    # specific prompt to the real terminal (fd 3) when one was saved.
    if { true >&3; } 2>/dev/null; then
        read -r -p "Type 'yes' to continue and delete existing contents: " confirm 2>&3
    else
        read -r -p "Type 'yes' to continue and delete existing contents: " confirm
    fi
    if [[ "$confirm" != "yes" ]]; then
        log_err "Aborted by user."
        exit 1
    fi
    rm -rf "${CHROOT_DIR:?}/"*
fi

mkdir -p "$ISO_MOUNT" "$ISO_EXTRACT" "$CHROOT_DIR"

# ---- Step 1: Loop-mount the source ISO -------------------------------------

mount_source_iso "$ISO_PATH" "$ISO_MOUNT"

# ---- Step 2: Copy ISO contents to a writable working directory ------------

log_info "Copying ISO contents to $ISO_EXTRACT (this preserves the original ISO untouched)"
EXCLUDE_ARGS=()
for layer in "${SQUASHFS_LAYERS[@]}"; do
    EXCLUDE_ARGS+=(--exclude="/${layer}")
done
rsync -a "${EXCLUDE_ARGS[@]}" "$ISO_MOUNT"/ "$ISO_EXTRACT"/

# Copy each squashfs layer separately so we can show progress on large files
for layer in "${SQUASHFS_LAYERS[@]}"; do
    mkdir -p "$(dirname "$ISO_EXTRACT/$layer")"
    log_info "Copying layer: $layer"
    rsync -a --info=progress2 "$ISO_MOUNT/$layer" "$ISO_EXTRACT/$layer"
done
log_ok "ISO contents copied to $ISO_EXTRACT"

# Noble's layered-squashfs layout check — confirm every expected layer
# actually exists before we proceed, so mistakes fail loudly here rather
# than silently later in Phase 5.
for layer in "${SQUASHFS_LAYERS[@]}"; do
    if [[ ! -f "$ISO_EXTRACT/$layer" ]]; then
        log_err "Expected squashfs layer not found: $layer"
        log_err "This does not look like a standard Ubuntu 24.04 Desktop ISO layout."
        log_err "Check casper/install-sources.yaml on the source ISO for the actual layer names."
        unmount_source_iso "$ISO_MOUNT"
        exit 1
    fi
done

if [[ -f "$ISO_EXTRACT/.disk/info" ]]; then
    log_info "Detected ISO: $(cat "$ISO_EXTRACT/.disk/info")"
fi

# We no longer need the loop mount once files are copied out
unmount_source_iso "$ISO_MOUNT"

# ---- Step 3: Stack the layers with overlayfs and copy out the merged rootfs
log_info "Mounting ${#SQUASHFS_LAYERS[@]} squashfs layers read-only and stacking with overlayfs"

LAYER_MNT_BASE="$NOBLE_ROOT/layer-mnt"
OVERLAY_MNT="$NOBLE_ROOT/layer-merged"
LAYER_MOUNTS=()
LOWERDIR=""

unmount_layers() {
    local i
    if mountpoint -q "$OVERLAY_MNT" 2>/dev/null; then
        umount "$OVERLAY_MNT" || true
    fi
    for (( i=${#LAYER_MOUNTS[@]}-1; i>=0; i-- )); do
        if mountpoint -q "${LAYER_MOUNTS[i]}" 2>/dev/null; then
            umount "${LAYER_MOUNTS[i]}" || true
        fi
    done
}
trap unmount_layers EXIT

idx=0
for layer in "${SQUASHFS_LAYERS[@]}"; do
    mnt="$LAYER_MNT_BASE/$idx"
    mkdir -p "$mnt"
    log_info "Mounting layer: $layer"
    mount -t squashfs -o loop,ro "$ISO_EXTRACT/$layer" "$mnt"
    LAYER_MOUNTS+=("$mnt")
    # Later layers go leftmost = top of the overlay stack
    LOWERDIR="$mnt${LOWERDIR:+:$LOWERDIR}"
    idx=$((idx + 1))
done

mkdir -p "$OVERLAY_MNT"
mount -t overlay overlay -o "ro,lowerdir=$LOWERDIR" "$OVERLAY_MNT"

log_info "Copying merged rootfs -> $CHROOT_DIR (hardlinks, ACLs, xattrs preserved)"
rsync -aHAX --numeric-ids --info=progress2 "$OVERLAY_MNT"/ "$CHROOT_DIR"/

unmount_layers
trap - EXIT
rmdir "$OVERLAY_MNT" "$LAYER_MNT_BASE"/* "$LAYER_MNT_BASE" 2>/dev/null || true

if ! compgen -G "$CHROOT_DIR/usr/lib/modules/*" >/dev/null; then
    log_err "No kernel modules in $CHROOT_DIR/usr/lib/modules after merge."
    exit 1
fi
log_ok "All squashfs layers flattened into $CHROOT_DIR"

# ---- Step 4: Bind-mount special filesystems --------------------------------

register_cleanup_trap "$CHROOT_DIR"
mount_chroot_special "$CHROOT_DIR"

log_ok "Phase 1 complete."
log_info "Chroot rootfs ready at: $CHROOT_DIR"
log_info "Special filesystems (dev, dev/pts, proc, sys) are mounted and live."
log_info ""
log_info "Next step: enter the chroot manually to sanity check, e.g.:"
log_info "  sudo chroot $CHROOT_DIR /bin/bash"
log_info ""
log_warn "Leaving this shell now: /proc,/sys,/dev remain bind-mounted"
log_warn "(the EXIT trap only fires when THIS script process exits)."
log_warn "Proceed directly to Phase 2 (noble/02-chroot-debloat.sh), or if"
log_warn "you need to stop here, run noble/unmount.sh before doing"
log_warn "anything else to $CHROOT_DIR."

# Deliberately do NOT unmount here — Phase 2 needs the chroot special
# filesystems still mounted. The trap above only protects against
# CTRL+C / unexpected errors during THIS script's own execution.
trap - EXIT
