#!/usr/bin/env bash
# noble/05-recompress-build-iso.sh
#
# PHASE 5 — Recompression & Hybrid ISO Generation (Ubuntu 24.04 Noble)
#
# Prerequisite: Phase 4 (04-kiosk-autostart.sh) must have completed
# successfully, with /dev, /dev/pts, /proc, /sys still bind-mounted into
# noble/edit-chroot/.
#
# What this does:
#   1. Runs final in-chroot cleanup (machine-id, histories, resolv.conf,
#      reverting Phase 2's dpkg diversions)
#   2. Unmounts special filesystems (REQUIRED before squashfs build —
#      otherwise mksquashfs would try to read your live host /dev,/proc)
#   3. Stages a pruned ISO root: boot/, EFI/, isolinux/, .disk/ only —
#      excludes the multi-GB Dell OEM pool/dists/preseed mirror and all
#      the old layered .squashfs variants entirely
#   4. Rebuilds edit-chroot/ into a single filesystem.squashfs at max
#      xz compression with the x86 BCJ filter
#   5. Extracts the exact El Torito (BIOS+UEFI hybrid) boot parameters
#      from your original source ISO and reuses them
#   6. Builds the final hybrid bootable ISO with xorriso, named per
#      common/version.conf: TruWipe_<Device>_UB24_v<Version>_<YYYYMMDD>.iso
#
# This step is SLOW (xz at max settings on several GB) — expect this to
# take well over 20 minutes depending on your CPU. That is expected.

set -euo pipefail

echo "Legacy ISO publication is disabled: it can delete existing output and has no strict size gate." >&2
exit 78

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NOBLE_ROOT="$PROJECT_ROOT/24-noble"
CHROOT_DIR="$NOBLE_ROOT/edit-chroot"
ISO_EXTRACT="$NOBLE_ROOT/iso-extract"
PAYLOAD_SRC="$NOBLE_ROOT/payloads/final-cleanup-payload.sh"
PAYLOAD_DEST="$CHROOT_DIR/tmp/final-cleanup-payload.sh"

STAGING="$NOBLE_ROOT/build-output/iso-root"
ISO_LABEL="TRUWIPE_KIOSK"
UBUNTU_CODE="UB24"

export LOG_MODULE="24-noble.phase5.iso_build"

# shellcheck source=../common/functions.sh
source "$PROJECT_ROOT/common/functions.sh"
# shellcheck source=../common/version.conf
source "$PROJECT_ROOT/common/version.conf"

# ---- Build the final ISO filename from version.conf ------------------------
# Pattern: TruWipe_<DEVICE_TARGET>_<UBUNTU_CODE>_v<VERSION>_<YYYYMMDD>.iso

: "${DEVICE_TARGET:?DEVICE_TARGET must be set in common/version.conf}"
: "${VERSION:?VERSION must be set in common/version.conf}"

BUILD_DATE="$(date +%Y%m%d)"
FINAL_ISO_NAME="TruWipe_${DEVICE_TARGET}_${UBUNTU_CODE}_v${VERSION}_${BUILD_DATE}.iso"
FINAL_ISO="$NOBLE_ROOT/build-output/$FINAL_ISO_NAME"

require_root
# require_commands chroot mountpoint mksquashfs xorriso rsync md5sum du date
require_commands chroot mountpoint mksquashfs unsquashfs xorriso rsync md5sum du date

# Auto-detect rather than hardcode an exact filename — works with any
# Ubuntu point-release ISO you drop in noble/iso/, no script edits needed.
SOURCE_ISO="$(detect_source_iso "$NOBLE_ROOT/iso")"

log_info "Project root: $PROJECT_ROOT"
log_info "Device target: $DEVICE_TARGET  |  Version: $VERSION  |  Output name: $FINAL_ISO_NAME"
log_info "Source ISO: $SOURCE_ISO"

if [[ ! -f "$SOURCE_ISO" ]]; then
    log_err "Source ISO not found at $SOURCE_ISO"
    log_err "It is required to extract the original El Torito boot parameters."
    exit 1
fi

# ---- Step 1: Final in-chroot cleanup ---------------------------------------
# This step is idempotent-aware: if a previous run already completed
# cleanup and unmounted special filesystems (e.g. an earlier attempt got
# partway through this script), we detect that and skip straight past
# it rather than failing on a precondition that no longer applies.

ALREADY_UNMOUNTED=true
for mp in dev dev/pts proc sys; do
    if mountpoint -q "$CHROOT_DIR/$mp"; then
        ALREADY_UNMOUNTED=false
    fi
done

if [[ "$ALREADY_UNMOUNTED" == true ]]; then
    log_info "Special filesystems already unmounted — a previous run must have"
    log_info "completed cleanup already. Skipping cleanup payload and proceeding"
    log_info "straight to staging."
else
    if [[ ! -f "$PAYLOAD_SRC" ]]; then
        log_err "Payload script not found: $PAYLOAD_SRC"
        exit 1
    fi

    register_cleanup_trap "$CHROOT_DIR"

    log_info "Copying final cleanup payload into chroot..."
    mkdir -p "$CHROOT_DIR/tmp"
    cp "$PAYLOAD_SRC" "$PAYLOAD_DEST"
    chmod +x "$PAYLOAD_DEST"

    log_info "Executing final cleanup payload inside chroot..."
    chroot "$CHROOT_DIR" /bin/bash /tmp/final-cleanup-payload.sh

    rm -f "$PAYLOAD_DEST"
    log_ok "Final in-chroot cleanup complete."

    # ---- Step 2: Unmount special filesystems (REQUIRED before squashfs) ---

    log_info "Unmounting special filesystems before squashfs build..."
    unmount_chroot_special "$CHROOT_DIR"
    trap - EXIT
fi

# Sanity check: /proc and /sys must be genuinely empty (kernel populates
# these entirely at runtime — nothing should ship baked into the image).
# /dev is different: Ubuntu's base rootfs intentionally ships a small
# set of static device nodes (console, null, zero, tty, random, urandom,
# ptmx, plus pts/ and shm/ dirs) for early boot before udev takes over.
# So we only fail if /dev contains something OUTSIDE that known-safe
# set — which would indicate real host hardware nodes leaked in.
for mp in proc sys; do
    if [[ -n "$(ls -A "$CHROOT_DIR/$mp" 2>/dev/null)" ]]; then
        log_err "$CHROOT_DIR/$mp is not empty after unmount — refusing to proceed."
        log_err "This would bake your live host's $mp into the final image."
        exit 1
    fi
done

EXPECTED_DEV_ENTRIES="console fd full null ptmx pts random shm stderr stdin stdout tty urandom zero"
UNEXPECTED_DEV=""
for entry in "$CHROOT_DIR/dev"/*; do
    name="$(basename "$entry")"
    if ! grep -qw "$name" <<< "$EXPECTED_DEV_ENTRIES"; then
        UNEXPECTED_DEV="$UNEXPECTED_DEV $name"
    fi
done

if [[ -n "$UNEXPECTED_DEV" ]]; then
    log_err "Unexpected entries found in $CHROOT_DIR/dev after unmount:$UNEXPECTED_DEV"
    log_err "These look like real host device nodes, not the standard static set."
    log_err "Refusing to proceed — investigate before continuing."
    exit 1
fi
log_ok "Confirmed proc/sys are empty and dev/ contains only the expected static nodes. Safe to proceed."

# ---- Step 3: Stage a pruned ISO root ---------------------------------------

log_info "Staging pruned ISO root at $STAGING ..."

# Preserve an already-built squashfs across re-runs (see Step 4 below) —
# only wipe and restage the boot-support directories, not the whole tree.
PRESERVE_SQUASHFS=""
if [[ -f "$STAGING/casper/minimal.standard.live.squashfs" ]]; then
    PRESERVE_SQUASHFS="$NOBLE_ROOT/build-output/.minimal.standard.live.squashfs.preserved"
    mv "$STAGING/casper/minimal.standard.live.squashfs" "$PRESERVE_SQUASHFS"
fi

rm -rf "$STAGING"
mkdir -p "$STAGING/casper"

if [[ -n "$PRESERVE_SQUASHFS" ]]; then
    mv "$PRESERVE_SQUASHFS" "$STAGING/casper/minimal.standard.live.squashfs"
    log_info "  restored previously-built minimal.standard.live.squashfs"
fi

for dir in boot EFI isolinux .disk; do
    if [[ -d "$ISO_EXTRACT/$dir" ]]; then
        rsync -a "$ISO_EXTRACT/$dir" "$STAGING/"
        log_info "  staged: $dir/"
    fi
done

cp "$ISO_EXTRACT/casper/vmlinuz" "$STAGING/casper/vmlinuz"
cp "$ISO_EXTRACT/casper/initrd" "$STAGING/casper/initrd"
log_ok "Staged kernel + initrd (unmodified from source ISO)."

log_info "Deliberately NOT staged (saves multiple GB): pool/, dists/,"
log_info "preseed/, and all old layered *.squashfs variants."

# ---- Step 3b: Rewrite grub.cfg — single entry showing app + version -------
# Replaces the stock 4-entry Ubuntu menu (Try/Install, safe graphics,
# boot from next volume, UEFI firmware settings) with a single entry
# labeled with the current TruWipe version from common/version.conf.
# Confirmed both BIOS and UEFI boot paths use this same grub.cfg on this
# ISO (no separate isolinux config — Ubuntu 24.04 dropped isolinux
# entirely in favor of GRUB for both boot modes), so one edit covers both.

GRUB_CFG="$STAGING/boot/grub/grub.cfg"
if [[ -f "$GRUB_CFG" ]]; then
    log_info "Rewriting grub.cfg menu to show: TruWipe v$VERSION"
    cat > "$GRUB_CFG" <<GRUBEOF
set timeout=30
loadfont unicode
set menu_color_normal=white/black
set menu_color_highlight=black/light-gray
menuentry "TruWipe v$VERSION" {
    set gfxpayload=keep
    linux   /casper/vmlinuz --- quiet splash
    initrd  /casper/initrd
}
GRUBEOF
    log_ok "grub.cfg rewritten."
else
    log_warn "grub.cfg not found at $GRUB_CFG — skipping menu customization."
fi

# ---- Step 4: Rebuild the squashfs at maximum compression -------------------
#
# IMPORTANT — layer naming: Noble's initrd hardcodes an expected layer
# CHAIN via /etc/conf.d/default-layer.conf's LAYERFS_PATH value
# (minimal.standard.live.squashfs), and casper's boot script derives
# minimal.squashfs + minimal.standard.squashfs + minimal.standard.live.squashfs
# as a REQUIRED chain from that single value — it does not fall back to
# a generic *.squashfs scan when this is set, despite that fallback
# logic existing elsewhere in the same script. Editing the initrd itself
# to change this is possible but fragile (multi-segment cpio with
# microcode blobs). Far simpler: since these layers are purely additive
# with no exclusion/whiteout semantics, we name our one real, fully
# populated squashfs as the topmost layer (minimal.standard.live.squashfs)
# and ship two EMPTY placeholder squashfs files for the other two
# required names. An empty layer contributes nothing to the merge, so
# empty + empty + our-real-content == exactly our real content.

MINIMAL_SQUASHFS="$STAGING/casper/minimal.squashfs"
MINIMAL_STANDARD_SQUASHFS="$STAGING/casper/minimal.standard.squashfs"
MINIMAL_STANDARD_LIVE_SQUASHFS="$STAGING/casper/minimal.standard.live.squashfs"
EMPTY_LAYER_DIR="$NOBLE_ROOT/build-output/.empty-layer"

# if [[ -f "$MINIMAL_STANDARD_LIVE_SQUASHFS" ]]; then
#     log_info "minimal.standard.live.squashfs already exists in staging — skipping rebuild."
#     log_info "(delete $MINIMAL_STANDARD_LIVE_SQUASHFS manually to force a rebuild)"
# else
#     log_notice "Building minimal.standard.live.squashfs (xz, max compression, x86 BCJ filter)..."
#     log_notice "This is the slow step. Expect well over 20 minutes. Do not interrupt."


# ---- Guard: the rootfs must actually contain kernel modules --------------
# The kernel and initrd are copied from the source ISO and never pass through
# this chroot, so an image whose rootfs has no /lib/modules still boots
# perfectly — and then has no driver for anything the initrd does not already
# carry. That failure shows up as "no Wi-Fi adapter" on one laptop and nothing
# at all on another, with no hint that the build is at fault. Catch it here.
if [[ -z "$(ls -A "$CHROOT_DIR/lib/modules" 2>/dev/null)" ]]; then
    log_err "$CHROOT_DIR/lib/modules is missing or empty."
    log_err "This ISO would boot with no drivers. Check Phase 1's SQUASHFS_LAYERS"
    log_err "and Phase 2's autoremove step before rebuilding."
    exit 1
fi
log_ok "Driver check passed: $(find "$CHROOT_DIR/lib/modules" -name '*.ko*' | wc -l) kernel modules present."
 
# Existence is not completeness. An interrupted mksquashfs (Ctrl+C, a full
# disk, an OOM kill) leaves a partial file that still mounts and boots, and
# only fails when something reads past the truncation point. Verify it reads
# before trusting it.
if [[ -f "$MINIMAL_STANDARD_LIVE_SQUASHFS" ]] \
&& unsquashfs -l "$MINIMAL_STANDARD_LIVE_SQUASHFS" >/dev/null 2>&1; then
    log_info "minimal.standard.live.squashfs already exists and reads cleanly — skipping rebuild."
    log_info "(delete $MINIMAL_STANDARD_LIVE_SQUASHFS manually to force a rebuild)"
else
    if [[ -f "$MINIMAL_STANDARD_LIVE_SQUASHFS" ]]; then
        log_warn "Existing minimal.standard.live.squashfs is truncated or unreadable — rebuilding it."
        rm -f "$MINIMAL_STANDARD_LIVE_SQUASHFS"
    fi
    log_notice "Building minimal.standard.live.squashfs (xz, max compression, x86 BCJ filter)..."
    log_notice "This is the slow step. Expect well over 20 minutes. Do not interrupt."
    START_TIME=$(date +%s)

    # This is the ONE genuinely slow, progress-bearing step in the whole
    # pipeline, so its output is deliberately routed differently from
    # everything else in this script: instead of going only into the
    # rough packages log (like all other command output here), it's
    # teed to BOTH the terminal (fd 3, if open — i.e. running under
    # build.sh) and the clean build log, and skips the packages log
    # entirely. Falls back to normal output (whatever fd1 currently is)
    # if fd 3 isn't open, e.g. when this script is run standalone.
    if { true >&3; } 2>/dev/null; then
        mksquashfs "$CHROOT_DIR" "$MINIMAL_STANDARD_LIVE_SQUASHFS" \
            -comp xz \
            -b 1M \
            -Xbcj x86 \
            -noappend \
            -no-recovery 2>&1 | tee -a "$CLEAN_LOG_FILE" >&3
    else
        mksquashfs "$CHROOT_DIR" "$MINIMAL_STANDARD_LIVE_SQUASHFS" \
            -comp xz \
            -b 1M \
            -Xbcj x86 \
            -noappend \
            -no-recovery 2>&1 | tee -a "$CLEAN_LOG_FILE"
    fi

    END_TIME=$(date +%s)
    ELAPSED=$(( (END_TIME - START_TIME) / 60 ))
    log_ok "squashfs build complete in ~${ELAPSED} minute(s)."
fi

log_info "Creating required empty placeholder layers (minimal.squashfs, minimal.standard.squashfs)..."
mkdir -p "$EMPTY_LAYER_DIR"
[[ -f "$MINIMAL_SQUASHFS" ]] || mksquashfs "$EMPTY_LAYER_DIR" "$MINIMAL_SQUASHFS" -noappend
[[ -f "$MINIMAL_STANDARD_SQUASHFS" ]] || mksquashfs "$EMPTY_LAYER_DIR" "$MINIMAL_STANDARD_SQUASHFS" -noappend
log_ok "Empty placeholder layers in place."

SQUASHFS_SIZE=$(du -h "$MINIMAL_STANDARD_LIVE_SQUASHFS" | cut -f1)
log_info "Final minimal.standard.live.squashfs size: $SQUASHFS_SIZE"

# ---- Step 5: Generate filesystem.size and filesystem.manifest -------------

log_info "Generating filesystem.size..."
du -sx --block-size=1 "$CHROOT_DIR" | cut -f1 > "$STAGING/casper/filesystem.size"

log_info "Generating filesystem.manifest..."
chroot "$CHROOT_DIR" dpkg-query -W --showformat='${Package}\t${Version}\n' \
    > "$STAGING/casper/filesystem.manifest" 2>/dev/null || \
    log_warn "Could not generate filesystem.manifest (non-critical, skipping)."

# ---- Step 6: Regenerate md5sum.txt -----------------------------------------

log_info "Regenerating md5sum.txt over staged ISO root..."
(
    cd "$STAGING"
    # isolinux/boot.cat and isolinux/isolinux.bin are EXCLUDED deliberately:
    # xorriso legitimately rewrites both files' content when building the
    # final hybrid ISO (the boot catalog and boot-info-table encode
    # absolute sector offsets specific to this exact ISO layout, only
    # knowable once the image is actually assembled). Including them here
    # would always produce a false "errors found in 2 files" warning from
    # casper's integrity check at boot, even on a perfectly valid image —
    # confirmed via 20-focal on real hardware: TruWipe still launched fine
    # despite the warning, but it's an unnecessary scare for anyone
    # testing the ISO. A no-op on 24-noble, which has no isolinux/ at all.
    find . -type f \
        ! -name "md5sum.txt" \
        ! -path "./isolinux/boot.cat" \
        ! -path "./isolinux/isolinux.bin" \
        -exec md5sum {} \; > md5sum.txt
)
log_ok "md5sum.txt regenerated."

# ---- Step 7: Extract El Torito boot parameters from the source ISO --------

log_info "Extracting El Torito (BIOS+UEFI hybrid) boot parameters from source ISO..."
ELTORITO_ARGS_FILE="$NOBLE_ROOT/build-output/eltorito-args.txt"
xorriso -indev "$SOURCE_ISO" -report_el_torito as_mkisofs > "$ELTORITO_ARGS_FILE" 2>/dev/null

if [[ ! -s "$ELTORITO_ARGS_FILE" ]]; then
    log_err "Failed to extract El Torito boot parameters from $SOURCE_ISO"
    log_err "Cannot safely build a hybrid bootable ISO without these."
    exit 1
fi
log_ok "El Torito parameters extracted to $ELTORITO_ARGS_FILE"

# ---- Step 8: Build the final hybrid bootable ISO ---------------------------

log_info "Building final hybrid ISO at $FINAL_ISO ..."
mkdir -p "$(dirname "$FINAL_ISO")"
rm -f "$FINAL_ISO"

# The reported args include a -V 'some multi-word volume label' line from
# the SOURCE ISO. We supply our own -V "$ISO_LABEL" below, so strip that
# line entirely rather than risk word-splitting a quoted multi-word value
# via naive unquoted expansion (which silently turns each word of the
# label into a separate, garbage positional argument to xorriso).
grep -v "^-V " "$ELTORITO_ARGS_FILE" > "${ELTORITO_ARGS_FILE}.filtered"

# Parse the remaining reported arguments through the shell's own
# quote-aware word splitting via eval, rather than blind unquoted
# command substitution — this correctly handles any remaining
# single-quoted or double-quoted tokens in the report instead of
# mangling them.
eval "ELTORITO_ARGS=($(cat "${ELTORITO_ARGS_FILE}.filtered"))"

xorriso -as mkisofs \
    -r -V "$ISO_LABEL" \
    -J -joliet-long \
    "${ELTORITO_ARGS[@]}" \
    -o "$FINAL_ISO" \
    "$STAGING"

log_ok "Final ISO built: $FINAL_ISO"
FINAL_SIZE=$(du -h "$FINAL_ISO" | cut -f1)
log_info "Final ISO size: $FINAL_SIZE"

# Write the final ISO path to a marker file so run-all.sh's summary can
# report the correct dynamically-named file without duplicating this
# naming logic itself (avoids the two ever drifting out of sync).
echo "$FINAL_ISO" > "$NOBLE_ROOT/build-output/.last-iso-path"

log_ok "Phase 5 complete."
log_info ""
log_info "Ready to write to a USB drive for testing, e.g.:"
log_info "  sudo dd if=$FINAL_ISO of=/dev/sdX bs=4M status=progress oflag=sync"
log_info "(replace /dev/sdX with your actual USB device — verify with lsblk first)"
