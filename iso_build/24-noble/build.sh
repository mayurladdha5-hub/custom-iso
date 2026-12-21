#!/usr/bin/env bash
# noble/build.sh
#
# Runs Phases 1 through 5 in sequence to build the Noble kiosk ISO.
# Does NOT wipe anything itself — run noble/cleanup.sh first if you
# want a guaranteed fresh start. This still works fine running directly
# on top of existing state where individual phase scripts support it
# (e.g. Phase 5 reuses an already-built squashfs), but for a true
# from-scratch rebuild, always run cleanup.sh first:
#
# Usage:
#   sudo ./cleanup.sh   (optional but recommended for a clean build)
#   sudo ./build.sh
#
# Stops immediately on the first phase that fails — it will not proceed
# into a later phase on top of a broken/partial rootfs.
#
# Produces TWO log files under 24-noble/logs/, both named by today's
# date (multiple runs on the same day append to the same files):
#   iso-build-YYYYMMDD.log    - clean, curated log: ONLY this script's
#                                and every phase script's own structured
#                                log_info/log_warn/log_err/log_ok/
#                                log_notice lines.
#   iso-packages-YYYYMMDD.log - rough, verbose log: EVERYTHING, including
#                                raw apt-get, mksquashfs, xorriso, and
#                                chroot payload output. A superset of the
#                                clean log.
# Both are wiped by cleanup.sh along with everything else — run cleanup.sh
# first if you want to start a fresh log history along with a fresh build.
#
# TERMINAL OUTPUT: kept minimal on purpose. Routine output (all of the
# above) is written ONLY to the log files, not the screen. Only genuine
# milestones (build start/complete, each phase starting/completing) and
# any error, from anywhere in the pipeline, print to the terminal — full
# detail is always in the log files regardless of what's on screen.

set -euo pipefail

echo "Legacy ISO build is disabled: it bypasses Python safety gates and may modify or overwrite protected build inputs." >&2
exit 78

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NOBLE_ROOT="$PROJECT_ROOT/24-noble"

export LOG_MODULE="24-noble.orchestrator"

# shellcheck source=../common/functions.sh
source "$PROJECT_ROOT/common/functions.sh"

require_root

LOG_DIR="$NOBLE_ROOT/logs"
mkdir -p "$LOG_DIR"
DATE_STAMP="$(date +%Y%m%d)"

# Exported so every phase script's own `source functions.sh` inherits
# this and writes its structured log lines into the same clean log.
export CLEAN_LOG_FILE="$LOG_DIR/iso-build-$DATE_STAMP.log"
PACKAGES_LOG_FILE="$LOG_DIR/iso-packages-$DATE_STAMP.log"

touch "$CLEAN_LOG_FILE" "$PACKAGES_LOG_FILE"

# Save a reference to the real terminal as fd 3 BEFORE redirecting
# stdout/stderr below. log_err and log_notice in functions.sh write to
# fd 3 explicitly, so they stay visible on screen even though normal
# stdout/stderr (this script's and every phase script's) is about to be
# redirected into the packages log file only.
exec 3>&1

# Everything printed to stdout/stderr from here on (by this script AND
# every phase script it calls, AND their chroot payloads) goes ONLY into
# the rough packages log — nothing mirrors to the terminal by default.
# Structured log_* calls additionally self-append into CLEAN_LOG_FILE
# via functions.sh, so they end up in both log files regardless.
exec >> "$PACKAGES_LOG_FILE" 2>&1

BUILD_START_EPOCH=$(date +%s)
BUILD_START_HUMAN="$(date '+%Y-%m-%d %H:%M:%S')"

log_notice "=============================================="
log_notice "ISO - 24-NOBLE TRUWIPE BUILD STARTING"
log_notice "=============================================="
log_notice "Start Time      : $BUILD_START_HUMAN"
log_notice "Build Location  : $NOBLE_ROOT"
log_notice "Clean Build Log : $CLEAN_LOG_FILE"
log_notice "Packages Log    : $PACKAGES_LOG_FILE"
log_notice "=============================================="

log_info "Clearing any stale mounts from a previous run..."
"$NOBLE_ROOT/unmount.sh" || true

# ---- Verify the TruWipe build is present and executable, before anything else --
# Confirmed twice in practice: the TruWipe binary losing its executable
# bit after being copied/replaced (cp/rsync without -p, certain file
# managers, etc.) causes the kiosk session to fail silently and restart
# in a loop at boot — a failure mode that's expensive to diagnose after
# a full build-and-flash cycle. Checking and fixing this before Phase 1
# even starts catches it in seconds instead, and fails fast with a clear
# message if the build is missing entirely rather than proceeding
# through ~5 minutes of Phases 1-2 only to fail deep in Phase 3.
source "$PROJECT_ROOT/common/version.conf"
: "${NUITKA_SRC_HOST:?NUITKA_SRC_HOST must be set in common/version.conf}"
NUITKA_BIN_HOST="$NUITKA_SRC_HOST/TruWipe"

if [[ ! -f "$NUITKA_BIN_HOST" ]]; then
    log_err "TruWipe binary not found at: $NUITKA_BIN_HOST"
    log_err "Check NUITKA_SRC_HOST in common/version.conf."
    exit 1
fi

chmod +x "$NUITKA_BIN_HOST"
log_notice "TruWipe binary confirmed executable: $(ls -la "$NUITKA_BIN_HOST")"

# ---- Run all 5 phases in sequence, stopping on first failure --------------

PHASES=(
    "01-extract-mount.sh"
    "02-chroot-debloat.sh"
    "03-xorg-nuitka-integration.sh"
    "04-kiosk-autostart.sh"
    "05-recompress-build-iso.sh"
)

for phase in "${PHASES[@]}"; do
    PHASE_SCRIPT="$NOBLE_ROOT/$phase"
    if [[ ! -x "$PHASE_SCRIPT" ]]; then
        log_err "Phase script not found or not executable: $PHASE_SCRIPT"
        exit 1
    fi

    log_notice "Starting: $phase"
    PHASE_START=$(date +%s)

    if ! "$PHASE_SCRIPT"; then
        log_err "=============================================="
        log_err "FAILED: $phase"
        log_err "Build stopped. See logs at:"
        log_err "  Clean    : $CLEAN_LOG_FILE"
        log_err "  Packages : $PACKAGES_LOG_FILE"
        log_err "=============================================="
        exit 1
    fi

    PHASE_END=$(date +%s)
    PHASE_ELAPSED=$(( (PHASE_END - PHASE_START) / 60 ))
    log_notice "Completed: $phase (~${PHASE_ELAPSED} min)"
done

# ---- Done -------------------------------------------------------------------

BUILD_END_EPOCH=$(date +%s)
BUILD_END_HUMAN="$(date '+%Y-%m-%d %H:%M:%S')"
TOTAL_SECONDS=$(( BUILD_END_EPOCH - BUILD_START_EPOCH ))
DURATION_HUMAN="$(printf '%02dh %02dm %02ds' $((TOTAL_SECONDS/3600)) $((TOTAL_SECONDS%3600/60)) $((TOTAL_SECONDS%60)))"

FINAL_ISO_PATH_MARKER="$NOBLE_ROOT/build-output/.last-iso-path"
if [[ -f "$FINAL_ISO_PATH_MARKER" ]]; then
    FINAL_ISO_PATH="$(cat "$FINAL_ISO_PATH_MARKER")"
else
    FINAL_ISO_PATH="(unknown — marker file not found)"
fi

if [[ -f "$FINAL_ISO_PATH" ]]; then
    FINAL_ISO_SIZE=$(du -h "$FINAL_ISO_PATH" | cut -f1)
else
    FINAL_ISO_SIZE="(not found)"
fi

log_notice "=============================================="
log_notice "ISO - 24-NOBLE TRUWIPE BUILD COMPLETE"
log_notice "=============================================="
log_notice "Start Time      : $BUILD_START_HUMAN"
log_notice "End Time        : $BUILD_END_HUMAN"
log_notice "Duration        : $DURATION_HUMAN"
log_notice "Output ISO Size : $FINAL_ISO_SIZE"
log_notice "Output ISO Path : $FINAL_ISO_PATH"
log_notice "Clean Build Log : $CLEAN_LOG_FILE"
log_notice "Packages Log    : $PACKAGES_LOG_FILE"
log_notice "=============================================="

# ---- Reset ownership/permissions on the whole project tree ----------------
# Everything above ran as root (chroot operations require it), which
# leaves plenty of root-owned files scattered through the project tree
# (edit-chroot/, build-output/, logs/, etc). Hand it all back to whoever
# invoked sudo so the whole tree is normal to browse/copy/delete without
# needing sudo for basic operations afterward. $SUDO_USER (set by sudo
# to the original, non-root account) is used rather than $USER, since
# $USER inside this root shell would just be "root".

if [[ -n "${SUDO_USER:-}" ]]; then
    log_notice "Resetting ownership to $SUDO_USER and normalizing permissions on $PROJECT_ROOT ..."
    chown -R "$SUDO_USER:$SUDO_USER" "$PROJECT_ROOT"

    # Type-aware permissions instead of a blanket chmod -R 777: ownership
    # (above) already gives $SUDO_USER full read/write/execute as the
    # owner, so world-writable access was never actually needed. A
    # blanket 777 also flipped the executable bit onto plain data files
    # (README.md, version.conf.example, .gitkeep placeholders) — harmless
    # in practice, but it shows up as spurious permission-only diffs in
    # git on every single build. Directories and .sh scripts need the
    # executable bit; everything else (docs, configs, .gitkeep, logs,
    # the built ISO itself) does not.
    find "$PROJECT_ROOT" -type d -exec chmod 755 {} +
    find "$PROJECT_ROOT" -type f -name "*.sh" -exec chmod 755 {} +
    find "$PROJECT_ROOT" -type f ! -name "*.sh" -exec chmod 644 {} +

    log_notice "Ownership and permissions normalized for $PROJECT_ROOT."
else
    log_warn "SUDO_USER not set (script not run via sudo?) — skipping ownership reset."
fi
