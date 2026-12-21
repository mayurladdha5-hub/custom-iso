#!/usr/bin/env bash
# noble/payloads/debloat-payload.sh
#
# Runs INSIDE the chroot (invoked by 02-chroot-debloat.sh via `chroot`).
# Do not run this directly on your host — it purges packages assuming
# it is operating on the isolated rootfs, not your real system.

set -euo pipefail

echo "Legacy debloat payload is disabled. It must not execute APT outside the gated Python workflow." >&2
exit 78

export DEBIAN_FRONTEND=noninteractive
export LC_ALL=C

echo "[chroot] ---- Phase 2: Debloat payload starting ----"

# ---- Step 0: Block service (re)starts and initramfs/grub rebuilds ---------
# Nothing in this chroot should try to actually start a daemon, and our
# kernel/initrd are handled outside this rootfs entirely (see Phase 1/5),
# so regenerating them here would be wasted work at best.

cat > /usr/sbin/policy-rc.d <<'EOF'
#!/bin/sh
exit 101
EOF
chmod +x /usr/sbin/policy-rc.d

for tool in update-initramfs update-grub grub-mkconfig; do
    if [[ -x "/usr/sbin/$tool" ]]; then
        dpkg-divert --local --rename --add "/usr/sbin/$tool"
        cat > "/usr/sbin/$tool" <<'EOF'
#!/bin/sh
exit 0
EOF
        chmod +x "/usr/sbin/$tool"
    fi
done

apt-get update

BEFORE_SIZE=$(du -sh --exclude=proc --exclude=sys --exclude=dev / 2>/dev/null | cut -f1)
echo "[chroot] Rootfs size before debloat: $BEFORE_SIZE"

# ---- Step 1: Purge named desktop applications ------------------------------

echo "[chroot] Purging desktop applications..."
apt-get purge -y \
    'libreoffice*' \
    'firefox*' \
    'thunderbird*' \
    'rhythmbox*' \
    'totem*' \
    'shotwell*' \
    2>&1 | grep -v "^Removing\|^Purging" || true

# ---- Step 2: Purge snap and flatpak entirely -------------------------------

echo "[chroot] Purging snapd and flatpak..."
apt-get purge -y snapd flatpak 2>&1 | grep -v "^Removing\|^Purging" || true
rm -rf /var/lib/snapd /var/cache/snapd /var/snap /snap /root/snap
rm -rf /var/lib/flatpak

# ---- Step 3: Remove telemetry and cloud agents -----------------------------

echo "[chroot] Purging telemetry and cloud agents..."
apt-get purge -y \
    ubuntu-pro-client \
    apport apport-symptoms \
    whoopsie \
    popularity-contest \
    ubuntu-report \
    cloud-init \
    2>&1 | grep -v "^Removing\|^Purging" || true

# ---- Step 4: Purge the desktop-shell metapackages and GNOME Shell ---------
# Purge the METAPACKAGES first so apt drops its "keep this installed"
# pin on the whole dependency tree, then autoremove sweeps the orphans.
# This is a kiosk box: no taskbars, no panels, no GNOME Shell, per spec.

echo "[chroot] Purging desktop shell metapackages (ubuntu-desktop, GNOME Shell)..."
apt-get purge -y \
    ubuntu-desktop \
    ubuntu-desktop-minimal \
    gnome-shell \
    gnome-shell-extension-appindicator \
    gdm3 \
    gnome-initial-setup \
    gnome-control-center \
    gnome-software \
    gnome-software-plugin-snap \
    gnome-terminal \
    nautilus \
    gnome-panel \
    2>&1 | grep -v "^Removing\|^Purging" || true

# ---- Step 5: Extended bloat — printing, discovery, unused hardware daemons -
# These are common desktop-install extras that add footprint but serve
# no purpose on a single-app kiosk box. Commented per-line so you can
# selectively re-enable anything you actually need for your hardware.

echo "[chroot] Purging extended bloat (printing, discovery daemons)..."
apt-get purge -y \
    cups cups-daemon cups-browsed printer-driver-gutenprint \
    avahi-daemon \
    modemmanager \
    evolution-data-server \
    2>&1 | grep -v "^Removing\|^Purging" || true


# ---- Protect the kernel and firmware from the autoremove sweep ------------
# On the live ISO these are marked auto-installed, pulled in as dependencies
# of the desktop metapackages purged above. Once those are gone, autoremove
# treats the whole kernel package set as orphaned and deletes it, taking
# /lib/modules with it. The image still boots, because the kernel and initrd
# come from the source ISO in Phase 5 and never pass through this chroot, so
# the only symptom is that every driver the initrd does not already carry is
# missing — no Wi-Fi, and nothing pointing at the cause.
apt-mark manual linux-firmware 2>/dev/null || true
for p in $(dpkg-query -W -f='${Package}\n' 'linux-image-*' 'linux-modules-*' \
                                           'linux-headers-*' 2>/dev/null); do
    apt-mark manual "$p" || true
done

# ---- Step 6: Sweep orphaned dependencies -----------------------------------

echo "[chroot] Running autoremove to sweep orphaned dependencies..."
apt-get autoremove -y --purge 2>&1 | grep -v "^Removing\|^Purging" || true

# ---- Step 7: Filesystem stripping (docs, man pages, locales) --------------

echo "[chroot] Stripping documentation, man pages, and non-English locales..."
rm -rf /usr/share/doc/*
rm -rf /usr/share/man/*

# Keep only the English locale (and the C/POSIX locale glibc itself
# depends on) — remove every other language's locale-gen data.
find /usr/share/locale -mindepth 1 -maxdepth 1 -type d \
    ! -name 'en' ! -name 'en_*' -exec rm -rf {} +

# Purge locale archive rebuild + regenerate with only en_US.UTF-8, to
# also shrink /usr/lib/locale/locale-archive itself.
if [[ -f /usr/sbin/locale-gen ]]; then
    sed -i 's/^en_US.UTF-8/en_US.UTF-8/;t;s/^/# /' /etc/locale.gen 2>/dev/null || true
    echo "en_US.UTF-8 UTF-8" > /etc/locale.gen
    locale-gen 2>&1 | tail -n 5 || true
fi

# ---- Step 8: Clean apt caches ----------------------------------------------

echo "[chroot] Cleaning apt caches..."
apt-get clean
rm -rf /var/lib/apt/lists/*
rm -rf /var/cache/apt/archives/*.deb
rm -rf /tmp/* /var/tmp/*

AFTER_SIZE=$(du -sh --exclude=proc --exclude=sys --exclude=dev / 2>/dev/null | cut -f1)
echo "[chroot] Rootfs size after debloat: $AFTER_SIZE (was $BEFORE_SIZE)"

echo "[chroot] ---- Phase 2: Debloat payload complete ----"

# ---- Refuse to ship an image with no drivers ------------------------------
if [ ! -d /lib/modules ] || [ -z "$(ls -A /lib/modules 2>/dev/null)" ]; then
    echo "[chroot] ERROR: /lib/modules is empty — the image has no drivers." >&2
    exit 1
fi
if ! find /lib/modules -name 'iwlwifi*' | grep -q .; then
    echo "[chroot] ERROR: wireless drivers missing from /lib/modules" >&2
    exit 1
fi
echo "[chroot] Driver check passed: $(find /lib/modules -name '*.ko*' | wc -l) modules present"
