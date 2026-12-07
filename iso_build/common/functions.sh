#!/usr/bin/env bash
# common/functions.sh
# Shared functions sourced by 24-noble/*.sh and (later) 20-focal/*.sh
# This file is NOT executed directly.

set -euo pipefail

# ---- Logging -----------------------------------------------------------
# Format: TIMESTAMP | LEVEL    | module | message
# LOG_MODULE should be exported by each calling script (e.g.
# "24-noble.phase1.extract") before sourcing this file, so log lines are
# traceable to exactly which phase produced them when reading a combined
# build log. Falls back to "24-noble.build" if a script forgets to set it.
#
# If CLEAN_LOG_FILE is exported (build.sh does this), every structured
# log_* call is ALSO appended there directly — a curated log containing
# only these structured lines, with none of the raw apt/mksquashfs/xorriso
# output that a caller may separately be redirecting into a broader
# "rough" log via stdout redirection.
#
# Terminal visibility: build.sh redirects normal stdout/stderr into a log
# file only (no terminal mirroring), so log_info/log_warn/log_ok are
# silent on-screen by default — full detail still always lands in the
# log files. Two levels are ALWAYS also echoed to the real terminal (via
# fd 3, saved by build.sh before its redirection): ERROR (log_err) and
# NOTICE (log_notice) — use log_notice for genuine milestones (phase
# start/complete, build start/complete) that should stay visible without
# flooding the screen with every routine line.

: "${LOG_MODULE:=24-noble.build}"

log_line() {
    local level="$1"
    shift
    local line
    line="$(printf '%s | %-8s | %s | %s' "$(date '+%Y-%m-%d %H:%M:%S')" "$level" "$LOG_MODULE" "$*")"
    echo "$line"
    if [[ -n "${CLEAN_LOG_FILE:-}" ]]; then
        echo "$line" >> "$CLEAN_LOG_FILE" 2>/dev/null || true
    fi
    if [[ "$level" == "ERROR" || "$level" == "NOTICE" ]]; then
        # Check fd 3 is actually open BEFORE attempting to write to it.
        # A bare `echo ... >&3 2>/dev/null` is not enough: a failed
        # redirection target is reported by the shell itself, before the
        # command even runs, so it bypasses that command's own stderr
        # suppression entirely — this is exactly what leaked a raw
        # "Bad file descriptor" error whenever this ran outside build.sh
        # (e.g. cleanup.sh, unmount.sh, or any phase script run alone).
        if { true >&3; } 2>/dev/null; then
            echo "$line" >&3
        fi
    fi
}

log_info()   { log_line "INFO" "$1"; }
log_warn()   { log_line "WARNING" "$1"; }
log_err()    { log_line "ERROR" "$1" >&2; }
log_ok()     { log_line "OK" "$1"; }
log_notice() { log_line "NOTICE" "$1"; }

# ---- Root / dependency checks ------------------------------------------

require_root() {
    if [[ "$(id -u)" -ne 0 ]]; then
        log_err "This script must be run as root (use sudo). Aborting."
        exit 1
    fi
}

require_command() {
    local cmd="$1"
    if ! command -v "$cmd" >/dev/null 2>&1; then
        log_err "Required command '$cmd' not found on this host. Install it and re-run."
        exit 1
    fi
}

require_commands() {
    for c in "$@"; do
        require_command "$c"
    done
}

# ---- ISO presence check (NEVER downloads) -------------------------------

require_iso_present() {
    local iso_path="$1"
    if [[ ! -f "$iso_path" ]]; then
        log_err "Expected ISO not found at: $iso_path"
        log_err "This pipeline never downloads ISOs automatically."
        log_err "Place the Ubuntu ISO at that exact path and re-run."
        exit 1
    fi
    log_ok "Found source ISO: $iso_path ($(du -h "$iso_path" | cut -f1))"
}

# ---- Safe bind-mount / unmount helpers for chroot -----------------------
# These are the ONLY functions that should touch /proc, /sys, /dev inside
# the chroot target. Always mount in this order, always unmount in
# REVERSE order (unmount_chroot_special does this for you).

mount_chroot_special() {
    local chroot_dir="$1"

    if [[ ! -d "$chroot_dir" ]]; then
        log_err "Chroot target directory does not exist: $chroot_dir"
        exit 1
    fi

    log_info "Bind-mounting /dev, /dev/pts, /proc, /sys into $chroot_dir"

    mount --bind /dev "$chroot_dir/dev"
    mount --bind /dev/pts "$chroot_dir/dev/pts"
    mount -t proc proc "$chroot_dir/proc"
    mount -t sysfs sysfs "$chroot_dir/sys"

    # Needed for apt/dpkg and networking tools to resolve names inside chroot
    if [[ -f /etc/resolv.conf ]]; then
        cp --dereference /etc/resolv.conf "$chroot_dir/etc/resolv.conf"
    fi

    log_ok "Special filesystems mounted into chroot."
}

unmount_chroot_special() {
    local chroot_dir="$1"

    log_info "Unmounting special filesystems from $chroot_dir (reverse order)"

    # -l (lazy) as a safety net if something inside still holds a handle,
    # but we try a clean unmount first every time.
    for target in "$chroot_dir/sys" "$chroot_dir/proc" "$chroot_dir/dev/pts" "$chroot_dir/dev"; do
        if mountpoint -q "$target"; then
            umount "$target" 2>/dev/null || umount -l "$target"
        fi
    done

    log_ok "Special filesystems unmounted from $chroot_dir"
}

# Trap helper: call this once near the top of any script that mounts
# special filesystems, so that CTRL+C or an unexpected error still
# unmounts everything instead of leaving your HOST /proc bind-mounted
# inside a directory that later gets rm -rf'd.
register_cleanup_trap() {
    local chroot_dir="$1"
    # shellcheck disable=SC2064
    trap "unmount_chroot_special '$chroot_dir' || true" EXIT INT TERM
}

# ---- Loopback ISO mount helpers -----------------------------------------

mount_source_iso() {
    local iso_path="$1"
    local mount_point="$2"

    mkdir -p "$mount_point"

    if mountpoint -q "$mount_point"; then
        log_warn "$mount_point already mounted — unmounting stale mount first."
        umount "$mount_point"
    fi

    log_info "Loop-mounting $iso_path -> $mount_point (read-only)"
    mount -o loop,ro "$iso_path" "$mount_point"
    log_ok "ISO mounted read-only."
}

unmount_source_iso() {
    local mount_point="$1"
    if mountpoint -q "$mount_point"; then
        log_info "Unmounting source ISO from $mount_point"
        umount "$mount_point"
        log_ok "Source ISO unmounted."
    fi
}

# ---- ISO auto-detection ---------------------------------------------------
# Rather than hardcoding an exact ISO filename (which breaks the moment
# you update to a newer point release, e.g. 24.04.4 -> 24.04.5), scan the
# given directory for the single .iso file present. Fails loudly if zero
# or more than one is found, rather than silently guessing which to use.

detect_source_iso() {
    local iso_dir="$1"
    local candidates=("$iso_dir"/*.iso)

    if [[ ! -f "${candidates[0]:-}" ]]; then
        log_err "No .iso file found in $iso_dir"
        log_err "This pipeline never downloads ISOs automatically."
        log_err "Place your Ubuntu ISO there before running this script."
        exit 1
    fi

    if [[ ${#candidates[@]} -gt 1 ]]; then
        log_err "Multiple .iso files found in $iso_dir — expected exactly one:"
        for c in "${candidates[@]}"; do
            log_err "  $c"
        done
        log_err "Remove the ones you don't want to use and re-run."
        exit 1
    fi

    echo "${candidates[0]}"
}
