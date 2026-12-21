#!/usr/bin/env bash
# noble/payloads/final-cleanup-payload.sh
#
# Runs INSIDE the chroot (invoked by 05-recompress-build-iso.sh) BEFORE
# special filesystems are unmounted. Do not run this directly on your host.

set -euo pipefail

echo "Legacy final-cleanup payload is disabled outside the gated Python workflow." >&2
exit 78
export LC_ALL=C

echo "[chroot] ---- Phase 5: Final cleanup payload starting ----"

# ---- Step 1: Revert the dpkg diversions set in Phase 2 ---------------------
# These blocked update-initramfs/update-grub/grub-mkconfig from running
# during our own package operations. The final image is stateless/live-
# only and never boots from this rootfs's own bootloader config, but
# reverting keeps the rootfs itself honest and undiverted for hygiene.

for tool in update-initramfs update-grub grub-mkconfig; do
    if [[ -L "/usr/sbin/$tool" || -f "/usr/sbin/$tool" ]]; then
        if dpkg-divert --list "/usr/sbin/$tool" | grep -q local; then
            rm -f "/usr/sbin/$tool"
            dpkg-divert --local --rename --remove "/usr/sbin/$tool"
            echo "[chroot] Reverted diversion for $tool"
        fi
    fi
done

rm -f /usr/sbin/policy-rc.d

# ---- Step 2: Clear machine identity — must be unique per real boot --------
# A baked-in /etc/machine-id would make every booted instance of this
# image report the SAME machine ID, which breaks systemd-journald,
# D-Bus, and any tooling that assumes machine-id uniqueness. systemd
# regenerates this automatically on first boot when the file is empty.

truncate -s 0 /etc/machine-id
rm -f /var/lib/dbus/machine-id
ln -sf /etc/machine-id /var/lib/dbus/machine-id

# ---- Step 3: Restore a clean, non-host-specific resolv.conf ---------------
# Phase 1 copied YOUR HOST's actual /etc/resolv.conf into the chroot so
# apt could resolve DNS during builds. That file must not ship in the
# final image. Restore the standard systemd-resolved stub symlink.

rm -f /etc/resolv.conf
if [[ -d /run/systemd/resolve ]] || dpkg -l systemd-resolved &>/dev/null; then
    ln -sf /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf
else
    : > /etc/resolv.conf
fi

# ---- Step 4: Clear shell histories, logs, and temp files ------------------

rm -f /root/.bash_history
rm -f /home/*/.bash_history
find /var/log -type f -exec truncate -s 0 {} \;
rm -rf /tmp/* /var/tmp/*
rm -f /var/cache/debconf/*.dat-old

echo "[chroot] ---- Phase 5: Final cleanup payload complete ----"
