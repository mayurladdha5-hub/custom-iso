#!/usr/bin/env bash
# payloads/xorg-nuitka-payload.sh
#
# Runs INSIDE the chroot (invoked by 03-xorg-nuitka-integration.sh).
# Do not run this directly on your host. Shared verbatim between the
# 24-noble and 20-focal pipelines — keep changes generic (OS-agnostic)
# rather than release-specific where possible.

set -euo pipefail

echo "Legacy integration payload is disabled because it performs package-manager transactions." >&2
exit 78

export DEBIAN_FRONTEND=noninteractive
export LC_ALL=C

NUITKA_APP_DIR="/opt/.phoenix/TruWipe"

echo "[chroot] ---- Phase 3: Xorg + Nuitka integration payload starting ----"

BEFORE_SIZE=$(du -sh --exclude=proc --exclude=sys --exclude=dev / 2>/dev/null | cut -f1)

# ---- Step 0: Ensure the universe component is enabled ----------------------
# Confirmed: some baked-in chroot sources.list files (Ubuntu 20.04 Focal
# squashfs snapshots) ship with only main+restricted enabled, omitting
# universe entirely — openbox and other packages we need live in
# universe. Safe to run unconditionally: if universe is already present
# (confirmed: Ubuntu 24.04 Noble ships it enabled by default), this is a
# harmless no-op rather than a duplicate/conflicting entry.

if ! grep -rq "^deb .* universe" /etc/apt/sources.list /etc/apt/sources.list.d/ 2>/dev/null; then
    echo "[chroot] universe component not found in sources.list — adding it..."
    UBUNTU_CODENAME="$(. /etc/os-release && echo "$VERSION_CODENAME")"
    cat >> /etc/apt/sources.list <<EOF
deb http://archive.ubuntu.com/ubuntu/ ${UBUNTU_CODENAME} universe
deb http://archive.ubuntu.com/ubuntu/ ${UBUNTU_CODENAME}-updates universe
EOF
    echo "[chroot] universe component added for codename: $UBUNTU_CODENAME"
else
    echo "[chroot] universe component already present in sources.list, skipping."
fi

# ---- Step 1: Drop i386 multiarch entirely -----------------------------
# Confirmed: the Nuitka build and all target hardware are 64-bit only.
# Keeping i386 enabled means every apt-get update pulls i386 Packages
# indices for zero benefit.

if dpkg --print-foreign-architectures | grep -q '^i386$'; then
    echo "[chroot] Removing i386 multiarch support..."
    apt-get purge -y '*:i386' 2>&1 | tail -n 20 || true
    dpkg --remove-architecture i386
else
    echo "[chroot] i386 multiarch already absent, skipping."
fi

apt-get update

# ---- Step 2: Install minimal display stack -----------------------------
# xorg          - the X server itself and required input/video drivers
# xinit         - provides startx / xinit to launch a session from a shell
# openbox       - micro window manager, strictly for fullscreen management
# a compositor  - without one, window redraws are pushed straight to the
#                 display with no vsync sync, causing visible tearing
#                 during fast redraws (confirmed on real hardware: page
#                 navigation/scrolling in TruWipe). Idle/static screens
#                 are unaffected either way. picom isn't packaged on
#                 Ubuntu 20.04 Focal at all (postdates that release), so
#                 detect whichever is actually available rather than
#                 hardcoding one per pipeline — picom if present, else
#                 compton (its direct predecessor, same option lineage).
# x11-xserver-utils - provides xrandr, used for autodetecting display
#                      resolution at boot across your different test laptops

if apt-cache show picom &>/dev/null; then
    COMPOSITOR_PKG="picom"
elif apt-cache show compton &>/dev/null; then
    COMPOSITOR_PKG="compton"
else
    echo "[chroot] ERROR: Neither picom nor compton is available via apt." >&2
    exit 1
fi
echo "[chroot] Selected compositor package: $COMPOSITOR_PKG"

echo "[chroot] Installing minimal Xorg + openbox display stack..."
apt-get install -y --no-install-recommends \
    xserver-xorg \
    xserver-xorg-input-all \
    xserver-xorg-video-all \
    xinit \
    openbox \
    "$COMPOSITOR_PKG" \
    x11-xserver-utils \
    curl \
    ca-certificates \
    2>&1 | tail -n 60

# nvme-cli: NVMe drive info/SMART via the `nvme` command.
# smartmontools: SATA/other drive SMART via `smartctl`.
# --no-install-recommends keeps mail tools out of the image.
apt-get install -y --no-install-recommends nvme-cli smartmontools 2>&1 | tail -n 20
command -v nvme >/dev/null 2>&1 || { echo "[chroot] ERROR: nvme missing after install." >&2; exit 1; }
command -v smartctl >/dev/null 2>&1 || { echo "[chroot] ERROR: smartctl missing after install." >&2; exit 1; }
# smartd is a background monitoring daemon the kiosk doesn't need.
# TruWipe only calls smartctl on demand, so keep the daemon off.
systemctl disable smartd.service 2>/dev/null || true
ln -sf /dev/null /etc/systemd/system/smartd.service
echo "[chroot] nvme-cli + smartmontools installed (smartd masked)."

# Purge the legacy Intel DDX driver specifically, if it got pulled in by
# the video-all metapackage above. xserver-xorg-video-intel was never
# properly updated for Gen11+/Iris Xe (Tiger Lake and newer) hardware —
# Intel itself recommends against it there — and using it causes visible
# screen corruption/flicker on that hardware class. The generic
# "modesetting" driver (built into xserver-xorg-core, no package needed)
# is the correct, well-supported choice on modern Intel iGPUs and is
# used automatically once this legacy driver is out of the way. Safe
# no-op if the package isn't present at all (e.g. already absent from
# the repo on newer Ubuntu releases, or non-Intel hardware).
if dpkg -l xserver-xorg-video-intel &>/dev/null; then
    echo "[chroot] Purging legacy xserver-xorg-video-intel (poor Tiger Lake/Xe support)..."
    apt-get purge -y xserver-xorg-video-intel 2>&1 | tail -n 20 || true
else
    echo "[chroot] xserver-xorg-video-intel not installed, skipping."
fi

# ---- Step 3: Verify the Nuitka app directory was copied in --------------

if [[ ! -d "$NUITKA_APP_DIR" ]]; then
    echo "[chroot] ERROR: Nuitka app directory not found at $NUITKA_APP_DIR" >&2
    echo "[chroot] The host wrapper should have copied it here before this payload ran." >&2
    exit 1
fi
echo "[chroot] Confirmed Nuitka app directory present: $NUITKA_APP_DIR"

# ---- Step 4: Detect candidate executables and check their dependencies --

echo "[chroot] Scanning for executable candidates in $NUITKA_APP_DIR ..."
mapfile -t CANDIDATES < <(find "$NUITKA_APP_DIR" -maxdepth 1 -type f -executable ! -name "*.so" ! -name "*.so.*")

if [[ ${#CANDIDATES[@]} -eq 0 ]]; then
    echo "[chroot] WARNING: No top-level executable file found in $NUITKA_APP_DIR" >&2
    echo "[chroot] Listing directory contents for manual inspection:" >&2
    ls -la "$NUITKA_APP_DIR" >&2
else
    echo "[chroot] Found ${#CANDIDATES[@]} executable candidate(s):"
    for exe in "${CANDIDATES[@]}"; do
        echo "[chroot]   -> $exe"
    done

    echo ""
    echo "[chroot] ---- ldd dependency check per candidate ----"
    for exe in "${CANDIDATES[@]}"; do
        echo ""
        echo "[chroot] Checking: $exe"
        MISSING=$(ldd "$exe" 2>&1 | grep "not found" || true)
        if [[ -n "$MISSING" ]]; then
            echo "[chroot] MISSING SHARED LIBRARIES for $exe:"
            echo "$MISSING"
        else
            echo "[chroot] All shared library dependencies resolved for $exe."
        fi
    done
fi

# ---- Cleanup --------------------------------------------------------------

apt-get clean
rm -rf /var/lib/apt/lists/*

AFTER_SIZE=$(du -sh --exclude=proc --exclude=sys --exclude=dev / 2>/dev/null | cut -f1)
echo ""
echo "[chroot] Rootfs size after Phase 3: $AFTER_SIZE (was $BEFORE_SIZE)"
echo "[chroot] ---- Phase 3 payload complete ----"
