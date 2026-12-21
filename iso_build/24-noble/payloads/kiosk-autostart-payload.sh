#!/usr/bin/env bash
# payloads/kiosk-autostart-payload.sh
#
# Runs INSIDE the chroot (invoked by 04-kiosk-autostart.sh).
# Do not run this directly on your host.

set -euo pipefail

echo "Legacy kiosk payload is disabled outside the gated Python workflow." >&2
exit 78

export DEBIAN_FRONTEND=noninteractive
export LC_ALL=C

KIOSK_USER="kiosk"
KIOSK_HOME="/home/$KIOSK_USER"
NUITKA_BIN="/opt/.phoenix/TruWipe/TruWipe"

echo "[chroot] ---- Phase 4: Kiosk autostart payload starting ----"

# ---- Step 1: Create the dedicated kiosk user -------------------------------

if id "$KIOSK_USER" &>/dev/null; then
    echo "[chroot] User '$KIOSK_USER' already exists, skipping creation."
else
    echo "[chroot] Creating user '$KIOSK_USER'..."
    useradd -m -s /bin/bash -G video,audio,input,plugdev "$KIOSK_USER"
fi

# Lock the password entirely (not empty — a locked hash means no password
# will ever authenticate this account interactively). Autologin below
# bypasses the password prompt entirely via systemd, so this account
# never needs a working password, and locking it closes off login on
# any other still-reachable tty as a defense-in-depth measure.
# >>> TERM-CLOSE BEGIN (lock kiosk password)
passwd -l "$KIOSK_USER"
echo "[chroot] Password locked for '$KIOSK_USER'."
# <<< TERM-CLOSE END

# ---- Step 2: Passwordless sudo, scoped to this user only -------------------

echo "[chroot] Configuring passwordless sudo for '$KIOSK_USER'..."
cat > "/etc/sudoers.d/$KIOSK_USER" <<EOF
$KIOSK_USER ALL=(ALL) NOPASSWD: ALL
EOF
chmod 0440 "/etc/sudoers.d/$KIOSK_USER"

# Validate the sudoers file syntax before trusting it — a malformed
# sudoers.d file can break sudo system-wide, so fail loudly here rather
# than discovering it at boot.
if ! visudo -cf "/etc/sudoers.d/$KIOSK_USER"; then
    echo "[chroot] ERROR: sudoers file for $KIOSK_USER failed validation." >&2
    exit 1
fi
echo "[chroot] sudoers entry validated OK."

# ---- Step 3: Mask ALL virtual terminal getty units --------------------------
# We are NOT using agetty/login at all for the kiosk session — see Step 4.
# agetty's own banner ("<host> login: kiosk (automatic login)"), the MOTD,
# and everything printed by an interactive shell are all avoided entirely
# by never running a login process on any tty. This is also why previous
# builds showed visible boot text: agetty --autologin still runs the full
# login/PAM/banner sequence even with no password prompt, and startx
# launched from that shell had its own console still attached, so every
# line Xorg logged at startup was visible too.

echo "[chroot] Masking getty@tty1 through getty@tty6 (no login process anywhere)..."
for n in 1 2 3 4 5 6; do   # TERM-CLOSE: tty2 masked again
    ln -sf /dev/null "/etc/systemd/system/getty@tty${n}.service" 2>/dev/null || true
done

# ---- Step 4: kiosk.service — launches X directly, no login, no console output -
# Replaces the getty+autologin+.bash_profile chain entirely. This is a
# systemd service, not an interactive shell, so:
#   - no agetty banner, no MOTD, no shell startup text
#   - StandardOutput/StandardError go to the journal, NOT the visible
#     console, so Xorg's own startup log (X.Org X Server version, kernel
#     command line, xorg-server version, etc.) never appears on screen
#   - PAMName=login still runs a proper PAM session (logind registers a
#     real session for the kiosk user), which is required for udev/logind
#     device ACLs to grant access to /dev/input, /dev/dri, etc. without
#     running anything as root
#   - Type=idle + After=...getty@tty1... waits for any other console
#     activity to settle first, avoiding any interleaved flicker
#   - Restart=always means if TruWipe/openbox exits for any reason, the
#     whole kiosk session restarts cleanly, same self-healing behavior
#     the old getty-respawn approach had

echo "[chroot] Writing kiosk.service (replaces getty/login entirely)..."
cat > /etc/systemd/system/kiosk.service <<EOF
[Unit]
Description=TruWipe Kiosk Session
After=systemd-user-sessions.service getty@tty1.service plymouth-quit-wait.service
Conflicts=getty@tty1.service

[Service]
User=$KIOSK_USER
Group=$KIOSK_USER
PAMName=login
Type=idle
ExecStart=/usr/bin/startx
Restart=always
RestartSec=1
StandardInput=tty
StandardOutput=journal
StandardError=journal
TTYPath=/dev/tty1
TTYReset=yes
TTYVHangup=yes
TTYVTDisallocate=yes

[Install]
WantedBy=multi-user.target
EOF

mkdir -p /etc/systemd/system/multi-user.target.wants
ln -sf /etc/systemd/system/kiosk.service /etc/systemd/system/multi-user.target.wants/kiosk.service
echo "[chroot] kiosk.service written and enabled (multi-user.target)."

# ---- Step 5: .xinitrc — display setup, then hand off to openbox-session ---

echo "[chroot] Writing .xinitrc for '$KIOSK_USER'..."
cat > "$KIOSK_HOME/.xinitrc" <<'EOF'
#!/bin/sh
# Kill all power management / screen blanking — this is a kiosk, the
# display must never blank or sleep mid-operation.
xset -dpms
xset s off
xset s noblank

# Force the root window to solid black immediately, before anything else
# starts. Without this, X's own default root background (a light gray)
# is briefly visible during the gap between Xorg starting and TruWipe
# painting its first frame — normally too fast to notice, but the
# compositor (picom/compton) adds just enough delay establishing its
# buffers to make that gap visible. xsetroot ships with
# x11-xserver-utils, already installed for xrandr below.
xsetroot -solid black

# Autodetect and apply the connected display's preferred resolution.
# Deliberately no hardcoded mode: this image boots on multiple test
# laptops with different panels.
xrandr --auto

exec openbox-session
EOF

# ---- Step 6: openbox autostart — launch TruWipe, exit openbox when it does -

echo "[chroot] Writing openbox autostart for '$KIOSK_USER'..."
mkdir -p "$KIOSK_HOME/.config/openbox"

cat > "$KIOSK_HOME/.config/openbox/autostart" <<'AUTOSTART_EOF'
# Start the compositor first, backgrounded. Without one, window redraws
# are pushed straight to the display with no vsync sync, causing visible
# tearing during fast redraws — confirmed on real hardware: page
# navigation/scrolling in TruWipe tears without this, idle/static
# screens are unaffected either way. picom isn't packaged on Ubuntu
# 20.04 Focal at all, so this detects whichever compositor Phase 3
# actually installed (picom on Focal, else compton) rather than
# assuming — a single shared autostart across both pipelines. xrender
# backend avoids requiring a GLX/OpenGL context on either tool. Neither
# --unredir-if-possible (picom) nor an equivalent unredirect flag is
# passed for compton: fullscreen windows stay composited, since
# TruWipe always runs fullscreen and that's the whole reason this
# compositor exists.
if command -v picom >/dev/null 2>&1; then
    picom --backend xrender --vsync &
elif command -v compton >/dev/null 2>&1; then
    compton --backend xrender --vsync drm &
fi

# Launch TruWipe. When it exits (normal close, crash, or completion),
# tell openbox to exit too — this cascades back through .xinitrc ->
# startx exiting -> kiosk.service (Restart=always) restarting the whole
# session cleanly, same self-healing behavior as before, now handled by
# systemd directly instead of a getty respawn.
#
# QT_AUTO_SCREEN_SCALE_FACTOR=0 disables Qt's automatic DPI/scale-factor
# detection, forcing a fixed 1:1 pixel mapping. Confirmed on real
# hardware: clicks/hover on TruWipe's sidebar buttons landed on the
# WRONG element specifically on the 20-focal kiosk (offset growing with
# distance from top-left) — classic scale-factor mismatch between how
# Qt renders vs how X11 reports input coordinates — while 24-noble's
# kiosk and a normal (non-kiosk) TruWipe install were both unaffected,
# despite running the identical bundled Qt/PySide6. Points at Focal's
# older Xorg reporting different DPI than Noble's, which Qt's
# auto-detection then mishandles. Applied to both pipelines
# unconditionally: harmless no-op if Noble was never actually affected.
(
    QT_AUTO_SCREEN_SCALE_FACTOR=0 NUITKA_BIN_PLACEHOLDER
    openbox --exit
) &
AUTOSTART_EOF
sed -i "s|NUITKA_BIN_PLACEHOLDER|$NUITKA_BIN|" "$KIOSK_HOME/.config/openbox/autostart"
chmod +x "$KIOSK_HOME/.config/openbox/autostart"

# Empty right-click menu — no desktop menu should be reachable at all,
# this is a single-app kiosk.
cat > "$KIOSK_HOME/.config/openbox/menu.xml" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<openbox_menu xmlns="http://openbox.org/3.4/menu">
</openbox_menu>
EOF

# Minimal rc.xml: no keybindings for workspace switching / app cycling,
# since there is only ever one application and one desktop.
cat > "$KIOSK_HOME/.config/openbox/rc.xml" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<openbox_config xmlns="http://openbox.org/3.4/rc">
  <desktops>
    <number>1</number>
  </desktops>
  <keyboard>
  </keyboard>
  <mouse>
  </mouse>
  <applications>
    <application class="*" type="normal">    
      <decor>no</decor>
      <fullscreen>yes</fullscreen>
    </application>
  </applications>
</openbox_config>
EOF

# ---- Step 7: Xorg lockdown — disable VT switching and zap -----------------

echo "[chroot] Writing Xorg lockdown config..."
mkdir -p /etc/X11/xorg.conf.d
cat > /etc/X11/xorg.conf.d/99-kiosk-lockdown.conf <<'EOF'
Section "ServerFlags"
    Option "DontVTSwitch" "true"
    Option "DontZap" "true"
    Option "BlankTime" "0"
    Option "StandbyTime" "0"
    Option "SuspendTime" "0"
    Option "OffTime" "0"
EndSection
EOF

# ---- Step 7b: Touchpad scroll direction ------------------------------------
# Touchpad scrolled inverted while mice were correct. Natural scrolling ON
# for touchpads fixes it (mice are untouched). Same fix as 20-focal.
echo "[chroot] Writing touchpad scroll config..."
mkdir -p /etc/X11/xorg.conf.d
cat > /etc/X11/xorg.conf.d/40-touchpad-scroll.conf <<'EOF'
Section "InputClass"
    Identifier "kiosk touchpad scroll direction"
    MatchIsTouchpad "on"
    MatchDriver "libinput"
    Option "NaturalScrolling" "true"
EndSection
EOF

# >>> TZ-FIX BEGIN (Step 8c: auto-set timezone when WiFi comes up)
# The live image has no installer step, so the timezone stays Etc/UTC.
# TruWipe follows the system timezone (confirmed: set manually, clock
# corrected). This NetworkManager dispatcher detects the zone from the
# public IP once, after the network is up, and applies it system-wide.
# Falls back to UTC silently if every lookup fails.
echo "[chroot] Writing NetworkManager timezone dispatcher..."
mkdir -p /etc/NetworkManager/dispatcher.d
cat > /etc/NetworkManager/dispatcher.d/90-truwipe-timezone <<'TZEOF'
#!/bin/bash
ACTION="$2"
if [ "$ACTION" != "up" ] && [ "$ACTION" != "connectivity-change" ]; then
    exit 0
fi

(
    flock -n 9 || exit 0
    [ -e /run/truwipe-tz.done ] && exit 0

    for attempt in 1 2 3 4 5 6; do
        for url in https://ipapi.co/timezone https://ipinfo.io/timezone; do
            TZ_NAME="$(curl -fsS --max-time 5 "$url" 2>/dev/null | tr -d '[:space:]')"
            if [ -n "$TZ_NAME" ] && [ -f "/usr/share/zoneinfo/$TZ_NAME" ]; then
                timedatectl set-timezone "$TZ_NAME"
                touch /run/truwipe-tz.done
                logger -t truwipe-tz "timezone set to $TZ_NAME via $url"
                exit 0
            fi
        done
        sleep 5
    done
    logger -t truwipe-tz "timezone lookup failed, staying on UTC"
) 9>/run/truwipe-tz.lock &

exit 0
TZEOF
chmod 755 /etc/NetworkManager/dispatcher.d/90-truwipe-timezone
chown root:root /etc/NetworkManager/dispatcher.d/90-truwipe-timezone
echo "[chroot] Wrote /etc/NetworkManager/dispatcher.d/90-truwipe-timezone"
# <<< TZ-FIX END

# ---- Step 7c: polkit - allow kiosk to manage NetworkManager ----------------
# TruWipe calls nmcli as the unprivileged kiosk user. polkit checks the
# D-Bus caller, not sudo rights, so WiFi changes need an explicit rule.
# Noble ships polkit 124 (.rules format; .pkla was removed in 0.106).
echo "[chroot] Writing polkit NetworkManager rule for '$KIOSK_USER'..."
mkdir -p /etc/polkit-1/rules.d
cat > /etc/polkit-1/rules.d/50-nmcli-kiosk.rules <<EOF
polkit.addRule(function(action, subject) {
    if (action.id.indexOf("org.freedesktop.NetworkManager.") == 0 &&
        subject.user == "$KIOSK_USER") {
        return polkit.Result.YES;
    }
});
EOF
chmod 644 /etc/polkit-1/rules.d/50-nmcli-kiosk.rules

# ---- Step 8: Fix ownership -------------------------------------------------

echo "[chroot] Fixing ownership of kiosk home and Nuitka app directory..."
chown -R "$KIOSK_USER:$KIOSK_USER" "$KIOSK_HOME"
chown -R "$KIOSK_USER:$KIOSK_USER" /opt/.phoenix

echo "[chroot] ---- Phase 4 payload complete ----"
