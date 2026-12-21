import secrets
import subprocess
from pathlib import Path

from backend.builder.common_functions import (
    BuildError,
    is_mountpoint,
    require_root,
    run_command,
    run_isolated_chroot_command,
)


KIOSK_USER = "kiosk"
RECOVERY_USER = "truwipe-recovery"
TRUWIPE_BINARY = Path("/opt/.phoenix/TruWipe/TruWipe")


class KioskAutostartBuilder:
    """
    Phase 4:
    Configure Ubuntu as a dedicated TruWipe kiosk system.

    All build-time operations are implemented in Python.
    Runtime configuration files may contain shell syntax where
    Ubuntu requires it during normal boot.
    """

    def __init__(self, config, logger=None, progress_callback=None):
        self.config = config
        self.chroot_dir = Path(config.chroot_dir)
        self.logger = logger
        self.progress_callback = progress_callback

        self.kiosk_home = self.chroot_dir / "home" / KIOSK_USER
        self.truwipe_binary = self.chroot_dir / TRUWIPE_BINARY.relative_to("/")
        self.systemd_dir = self.chroot_dir / "etc/systemd/system"
        self.recovery_username = RECOVERY_USER
        self.recovery_password = None

    def log(self, message):
        if self.logger:
            self.logger.info(message)

    def progress(self, value, message):
        self.log(message)

        if self.progress_callback:
            self.progress_callback(value, message)

    def run_chroot(
        self,
        arguments,
        check=True,
        share_network=False,
        input_text=None,
    ):
        """Execute a native command inside the target Ubuntu filesystem."""

        return run_isolated_chroot_command(
            self.chroot_dir,
            [
                "/usr/bin/env",
                "DEBIAN_FRONTEND=noninteractive",
                "LC_ALL=C",
                *arguments,
            ],
            logger=self.logger,
            check=check,
            share_network=share_network,
            input_text=input_text,
        )

    def write_file(self, relative_path, content, mode=0o644):
        """
        Safely create a configuration file.

        Identical existing files are accepted.
        Different existing files and symlinks are never overwritten.
        """

        destination = self.chroot_dir / relative_path.lstrip("/")
        destination.parent.mkdir(parents=True, exist_ok=True)

        if destination.is_symlink():
            raise BuildError(
                f"Refusing to overwrite configuration symlink: {destination}"
            )

        if destination.exists():
            if not destination.is_file():
                raise BuildError(
                    f"Configuration destination is not a regular file: {destination}"
                )

            existing_content = destination.read_text(encoding="utf-8")

            if existing_content != content:
                raise BuildError(
                    f"Existing configuration differs; refusing to overwrite: {destination}"
                )

            destination.chmod(mode)
            self.log(f"Existing identical configuration reused: {relative_path}")
            return destination

        destination.write_text(content, encoding="utf-8")
        destination.chmod(mode)

        self.log(f"Configuration written: {relative_path}")
        return destination

    def create_symlink(self, relative_path, target):
        """
        Safely create a symlink inside the target filesystem.

        An existing symlink is accepted only when its target matches.
        Existing files and conflicting symlinks are never replaced.
        """

        destination = self.chroot_dir / relative_path.lstrip("/")
        destination.parent.mkdir(parents=True, exist_ok=True)

        if destination.is_symlink():
            existing_target = str(destination.readlink())

            if existing_target == str(target):
                self.log(f"Existing correct symlink reused: {relative_path}")
                return

            raise BuildError(
                f"Conflicting symlink exists: {destination} -> {existing_target}"
            )

        if destination.exists():
            raise BuildError(
                f"Refusing to replace existing file: {destination}"
            )

        destination.symlink_to(target)
        self.log(f"Symlink created: {relative_path} -> {target}")

    def validate_environment(self):
        """Validate Phase 1-3 output before modifying the chroot."""

        require_root()

        if not self.chroot_dir.is_dir():
            raise BuildError(
                f"Chroot directory does not exist: {self.chroot_dir}"
            )

        isolation_directories = [
            "dev",
            "dev/pts",
            "proc",
            "sys",
        ]

        for item in isolation_directories:
            mount_path = self.chroot_dir / item

            if not mount_path.is_dir():
                raise BuildError(
                    f"Required chroot isolation directory is missing: "
                    f"{mount_path}"
                )
            if is_mountpoint(mount_path):
                raise BuildError(
                    f"Host filesystem is unexpectedly mounted in the chroot: "
                    f"{mount_path}"
                )

        if not self.truwipe_binary.is_file():
            raise BuildError(
                f"TruWipe binary is missing: {self.truwipe_binary}"
            )

        if not self.truwipe_binary.stat().st_mode & 0o111:
            raise BuildError(
                "TruWipe binary does not have executable permission."
            )

        required_directories = [
            self.chroot_dir / "etc",
            self.chroot_dir / "etc/systemd/system",
            self.chroot_dir / "home",
            self.chroot_dir / "opt/.phoenix",
        ]

        for directory in required_directories:
            if not directory.is_dir():
                raise BuildError(
                    f"Required directory is missing: {directory}"
                )

        self.log("Phase 4 environment validation passed.")

    def create_kiosk_user(self):
        """Create the dedicated kiosk account."""

        self.progress(10, "Creating kiosk user...")

        result = self.run_chroot(
            ["id", "-u", KIOSK_USER],
            check=False,
        )

        if result.returncode != 0:
            self.run_chroot([
                "useradd",
                "-m",
                "-s",
                "/bin/bash",
                "-G",
                "video,audio,input,plugdev",
                KIOSK_USER,
            ])

            self.log("Kiosk user created.")

        else:
            self.log("Kiosk user already exists.")

            self.run_chroot([
                "usermod",
                "-aG",
                "video,audio,input,plugdev",
                KIOSK_USER,
            ])

        self.run_chroot([
            "passwd",
            "-l",
            KIOSK_USER,
        ])

        self.log("Kiosk account password locked.")

    def create_recovery_user(self):
        """Create an unprivileged account for authenticated diagnostics."""

        self.progress(15, "Creating authenticated recovery account...")

        result = self.run_chroot(
            ["id", "-u", RECOVERY_USER],
            check=False,
        )
        if result.returncode == 0:
            raise BuildError(
                f"Recovery account already exists; refusing to reuse it: "
                f"{RECOVERY_USER}"
            )

        group_file = self.chroot_dir / "etc/group"
        if not group_file.is_file():
            raise BuildError("Target /etc/group is missing.")

        available_groups = {
            line.split(":", 1)[0]
            for line in group_file.read_text(
                encoding="utf-8",
                errors="replace",
            ).splitlines()
            if ":" in line
        }
        if KIOSK_USER not in available_groups:
            raise BuildError(
                "The kiosk group is missing; recovery cannot access kiosk diagnostics."
            )

        supplementary_groups = [
            group
            for group in (KIOSK_USER, "adm", "systemd-journal")
            if group in available_groups
        ]
        self.run_chroot([
            "useradd",
            "--create-home",
            "--shell",
            "/bin/bash",
            "--groups",
            ",".join(supplementary_groups),
            RECOVERY_USER,
        ])

        password = secrets.token_urlsafe(32)
        result = self.run_chroot(
            ["/usr/sbin/chpasswd"],
            check=False,
            input_text=f"{RECOVERY_USER}:{password}\n",
        )
        if result.returncode != 0:
            raise BuildError(
                "Could not set the recovery account password: "
                + (result.stderr.strip() or f"chpasswd exited {result.returncode}")
            )

        self.recovery_password = password
        self.log(
            "Created an authenticated, unprivileged recovery account; "
            "credentials are not written to build logs."
        )

    def configure_sudoers(self):
        """
        Retain the kiosk runtime sudo rule without granting it to recovery.

        NOPASSWD: ALL is unrestricted; the separate recovery account is
        intentionally excluded from this rule and privileged groups.
        """

        self.progress(20, "Configuring kiosk sudo permissions...")

        content = (
            f"{KIOSK_USER} ALL=(ALL) NOPASSWD: ALL\n"
        )

        self.write_file(
            "/etc/sudoers.d/kiosk",
            content,
            mode=0o440,
        )

        self.run_chroot([
            "visudo",
            "-cf",
            "/etc/sudoers.d/kiosk",
        ])

        self.log("Kiosk sudoers configuration validated.")

    def mask_getty_services(self):
        """Provide an authenticated-mode recovery shell on tty1 only."""

        self.progress(30, "Configuring the diagnostic tty recovery shell...")

        getty_unit = self.systemd_dir / "getty@tty1.service"
        if getty_unit.is_symlink():
            target = str(getty_unit.readlink())
            if target != "/dev/null":
                raise BuildError(
                    "Refusing to replace unexpected tty1 getty symlink: "
                    f"{getty_unit} -> {target}"
                )
            getty_unit.unlink()
            self.log("Removed inherited tty1 getty mask for recovery mode.")
        elif getty_unit.exists() and not getty_unit.is_file():
            raise BuildError(
                f"Unexpected tty1 getty unit type: {getty_unit}"
            )

        recovery_getty = """\
[Unit]
ConditionKernelCommandLine=truwipe.recovery

[Service]
ExecStart=
ExecStart=-/sbin/agetty --noclear %I 115200 linux
"""
        self.write_file(
            "/etc/systemd/system/getty@tty1.service.d/truwipe-recovery.conf",
            recovery_getty,
        )

        for number in range(2, 7):
            self.create_symlink(
                f"/etc/systemd/system/getty@tty{number}.service",
                "/dev/null",
            )

        self.log(
            "tty1 provides password-authenticated recovery only in diagnostic "
            "mode; tty2 through tty6 remain masked."
        )

    def mask_display_manager(self):
        """Prevent display-manager aliases and direct GDM starts."""

        self.progress(35, "Masking the desktop display manager...")

        display_manager = self.systemd_dir / "display-manager.service"
        if display_manager.is_symlink():
            target = str(display_manager.readlink())
            if target == "/dev/null":
                self.log("display-manager.service is already masked.")
            elif target in {
                "/lib/systemd/system/gdm3.service",
                "/usr/lib/systemd/system/gdm3.service",
            }:
                display_manager.unlink()
                display_manager.symlink_to("/dev/null")
            else:
                raise BuildError(
                    "Refusing to replace unexpected display-manager symlink: "
                    f"{display_manager} -> {target}"
                )
        elif display_manager.exists():
            raise BuildError(
                "Refusing to replace an existing display-manager unit: "
                f"{display_manager}"
            )
        else:
            display_manager.symlink_to("/dev/null")

        gdm_service = self.systemd_dir / "gdm3.service"
        if gdm_service.is_symlink():
            target = str(gdm_service.readlink())
            if target == "/dev/null":
                self.log("gdm3.service is already masked.")
            else:
                raise BuildError(
                    "Refusing to replace unexpected gdm3.service symlink: "
                    f"{gdm_service} -> {target}"
                )
        elif gdm_service.exists():
            raise BuildError(
                "Refusing to replace an existing gdm3.service unit: "
                f"{gdm_service}"
            )
        else:
            gdm_service.symlink_to("/dev/null")

        self.log(
            "Masked both display-manager.service and gdm3.service to prevent "
            "direct or alias-based GDM startup."
        )

    def configure_kiosk_service(self):
        """Create and enable the kiosk systemd service."""

        self.progress(40, "Creating kiosk systemd service...")

        service_content = f"""\
[Unit]
Description=TruWipe Kiosk Session
After=systemd-user-sessions.service getty@tty1.service plymouth-quit-wait.service
Conflicts=getty@tty1.service
StartLimitIntervalSec=300
StartLimitBurst=3
ConditionKernelCommandLine=!truwipe.recovery

[Service]
User={KIOSK_USER}
Group={KIOSK_USER}
WorkingDirectory=/home/{KIOSK_USER}
Environment=HOME=/home/{KIOSK_USER}
Environment=QT_AUTO_SCREEN_SCALE_FACTOR=0
Environment=QT_DEBUG_PLUGINS=1
PAMName=login
Type=idle
ExecStart=/usr/bin/startx -- -logfile /home/{KIOSK_USER}/Xorg.0.log -logverbose 6
Restart=on-failure
RestartSec=10
ExecStartPre=/bin/sh -c 'printf "===== kiosk.service start: %s =====\\n" "$(date --iso-8601=seconds)" >> /home/{KIOSK_USER}/truwipe-boot.log'
ExecStopPost=/bin/sh -c 'printf "kiosk result=%s exit=%s status=%s at %s\\n" "$SERVICE_RESULT" "$EXIT_CODE" "$EXIT_STATUS" "$(date --iso-8601=seconds)" >> /home/{KIOSK_USER}/truwipe-boot.log'
StandardInput=tty
StandardOutput=journal
StandardError=journal
TTYPath=/dev/tty1
TTYReset=yes
TTYVHangup=yes
TTYVTDisallocate=yes

[Install]
WantedBy=multi-user.target
"""

        self.write_file(
            "/etc/systemd/system/kiosk.service",
            service_content,
        )

        wants_directory = (
            self.chroot_dir
            / "etc/systemd/system/multi-user.target.wants"
        )

        wants_directory.mkdir(parents=True, exist_ok=True)

        self.create_symlink(
            "/etc/systemd/system/multi-user.target.wants/kiosk.service",
            "/etc/systemd/system/kiosk.service",
        )

        self.log("Kiosk systemd service enabled.")

    def configure_xinitrc(self):
        """Configure the X session startup."""

        self.progress(50, "Configuring X session...")

        content = """\
#!/bin/sh

# Disable display power management and screen blanking.
BOOT_LOG=/home/kiosk/truwipe-boot.log
{
    echo "===== X session startup: $(date --iso-8601=seconds) ====="
    id
    env | sort | grep -E '^(DISPLAY|HOME|PATH|QT_|XAUTHORITY|XDG_)=' || true
} >>"$BOOT_LOG" 2>&1
xset -dpms >>"$BOOT_LOG" 2>&1 || echo "xset -dpms failed: $?" >>"$BOOT_LOG"
xset s off >>"$BOOT_LOG" 2>&1 || echo "xset s off failed: $?" >>"$BOOT_LOG"
xset s noblank >>"$BOOT_LOG" 2>&1 || echo "xset s noblank failed: $?" >>"$BOOT_LOG"

# Use a black background during application startup.
xsetroot -solid black >>"$BOOT_LOG" 2>&1 || echo "xsetroot failed: $?" >>"$BOOT_LOG"

# Detect the connected display resolution.
xrandr --auto >>"$BOOT_LOG" 2>&1 || echo "xrandr --auto failed: $?" >>"$BOOT_LOG"

# Start the Openbox session.
exec openbox-session >>"$BOOT_LOG" 2>&1
"""

        self.write_file(
            "/home/kiosk/.xinitrc",
            content,
            mode=0o755,
        )

    def configure_openbox(self):
        """Configure Openbox and automatic TruWipe startup."""

        self.progress(60, "Configuring Openbox autostart...")

        autostart = """\
# Start compositor if available.
if command -v picom >/dev/null 2>&1; then
    picom --backend xrender --vsync &
elif command -v compton >/dev/null 2>&1; then
    compton --backend xrender --vsync drm &
fi

# Keep Openbox alive after TruWipe exits and provide a recovery terminal.
(
    LOG=/home/kiosk/truwipe-boot.log
    APP_LOG=/home/kiosk/truwipe.log
    cd /opt/.phoenix/TruWipe || exit 1
    {
        echo "===== TruWipe launch: $(date --iso-8601=seconds) ====="
        printf 'DISPLAY=%s\\nHOME=%s\\nPWD=%s\\nQT_PLUGIN_PATH=%s\\nQT_QPA_PLATFORM_PLUGIN_PATH=%s\\nLD_LIBRARY_PATH=%s\\n' \\
            "${DISPLAY-}" "${HOME-}" "$PWD" "${QT_PLUGIN_PATH-}" \\
            "${QT_QPA_PLATFORM_PLUGIN_PATH-}" "${LD_LIBRARY_PATH-}"
    } >>"$LOG" 2>&1
    QT_AUTO_SCREEN_SCALE_FACTOR=0 QT_DEBUG_PLUGINS=1 ./TruWipe >>"$APP_LOG" 2>&1
    app_status=$?
    printf '===== TruWipe exit: %s at %s =====\\n' "$app_status" "$(date --iso-8601=seconds)" >>"$LOG"
    printf 'TruWipe exited with code %s. Logs: %s and %s\\nUse: cd /opt/.phoenix/TruWipe && ./TruWipe\\nJournal: sudo journalctl -b -u kiosk.service\\n' "$app_status" "$APP_LOG" "$LOG" > /home/kiosk/recovery.txt
    if command -v xterm >/dev/null 2>&1; then
        xterm -title 'TruWipe recovery' -geometry 100x30 -e /bin/bash -lc \\
            'cat /home/kiosk/recovery.txt; echo; echo "Run: less /home/kiosk/truwipe-boot.log /home/kiosk/truwipe.log"; exec bash -i'
    fi
) &
"""

        self.write_file(
            "/home/kiosk/.config/openbox/autostart",
            autostart,
            mode=0o755,
        )

        menu_xml = """\
<?xml version="1.0" encoding="UTF-8"?>
<openbox_menu xmlns="http://openbox.org/3.4/menu">
</openbox_menu>
"""

        self.write_file(
            "/home/kiosk/.config/openbox/menu.xml",
            menu_xml,
        )

        rc_xml = """\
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
"""

        self.write_file(
            "/home/kiosk/.config/openbox/rc.xml",
            rc_xml,
        )

        self.log("Openbox configuration completed.")

    def configure_xorg(self):
        """Apply Xorg kiosk lockdown and touchpad configuration."""

        self.progress(70, "Configuring Xorg lockdown...")

        lockdown = """\
Section "ServerFlags"
    Option "DontZap" "true"
    Option "BlankTime" "0"
    Option "StandbyTime" "0"
    Option "SuspendTime" "0"
    Option "OffTime" "0"
EndSection
"""

        self.write_file(
            "/etc/X11/xorg.conf.d/99-kiosk-lockdown.conf",
            lockdown,
        )

        touchpad = """\
Section "InputClass"
    Identifier "kiosk touchpad scroll direction"
    MatchIsTouchpad "on"
    MatchDriver "libinput"
    Option "NaturalScrolling" "true"
EndSection
"""

        self.write_file(
            "/etc/X11/xorg.conf.d/40-touchpad-scroll.conf",
            touchpad,
        )

    def configure_timezone_dispatcher(self):
        """Create the NetworkManager automatic timezone dispatcher."""

        self.progress(80, "Configuring automatic timezone detection...")

        dispatcher = r"""#!/bin/bash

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
"""

        self.write_file(
            "/etc/NetworkManager/dispatcher.d/90-truwipe-timezone",
            dispatcher,
            mode=0o755,
        )

        self.run_chroot([
            "chown",
            "root:root",
            "/etc/NetworkManager/dispatcher.d/90-truwipe-timezone",
        ])

    def configure_polkit(self):
        """Allow kiosk user to manage NetworkManager."""

        self.progress(85, "Configuring NetworkManager permissions...")

        rule = """\
polkit.addRule(function(action, subject) {
    if (action.id.indexOf("org.freedesktop.NetworkManager.") == 0 &&
        subject.user == "kiosk") {
        return polkit.Result.YES;
    }
});
"""

        self.write_file(
            "/etc/polkit-1/rules.d/50-nmcli-kiosk.rules",
            rule,
        )

    def fix_ownership(self):
        """Assign kiosk ownership to its home and TruWipe directory."""

        self.progress(90, "Fixing kiosk and TruWipe ownership...")

        self.run_chroot([
            "chown",
            "-R",
            "kiosk:kiosk",
            "/home/kiosk",
        ])

        self.run_chroot([
            "chmod",
            "0750",
            "/home/kiosk",
        ])

        self.run_chroot([
            "chown",
            "-R",
            "kiosk:kiosk",
            "/opt/.phoenix/TruWipe",
        ])

        self.log("Kiosk ownership configuration completed.")

    def build(self):
        """Execute the complete Python Phase 4 implementation."""

        self.validate_environment()

        self.progress(5, "Phase 4 environment validated.")

        self.create_kiosk_user()
        self.create_recovery_user()
        self.configure_sudoers()
        self.mask_getty_services()
        self.mask_display_manager()
        self.configure_kiosk_service()
        self.configure_xinitrc()
        self.configure_openbox()
        self.configure_xorg()
        self.configure_timezone_dispatcher()
        self.configure_polkit()
        self.fix_ownership()

        self.progress(
            100,
            "Phase 4 kiosk configuration completed successfully.",
        )

        return True
