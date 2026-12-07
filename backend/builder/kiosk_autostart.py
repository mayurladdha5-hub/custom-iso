import shlex
from pathlib import Path

from backend.builder.common_functions import (
    BuildError,
    is_mountpoint,
    require_root,
    run_command,
)


KIOSK_USER = "kiosk"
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

    def log(self, message):
        if self.logger:
            self.logger.info(message)

    def progress(self, value, message):
        self.log(message)

        if self.progress_callback:
            self.progress_callback(value, message)

    def run_chroot(self, arguments, check=True):
        """Execute a native command inside the target Ubuntu filesystem."""

        command = [
            "chroot",
            str(self.chroot_dir),
            "/usr/bin/env",
            "DEBIAN_FRONTEND=noninteractive",
            "LC_ALL=C",
        ] + [str(item) for item in arguments]

        return run_command(
            command,
            logger=self.logger,
            check=check,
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

        required_mounts = [
            "dev",
            "dev/pts",
            "proc",
            "sys",
        ]

        for item in required_mounts:
            mount_path = self.chroot_dir / item

            if not is_mountpoint(mount_path):
                raise BuildError(
                    f"Required chroot filesystem is not mounted: {mount_path}"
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

    def configure_sudoers(self):
        """
        Configure passwordless sudo for kiosk.

        SECURITY NOTE:
        NOPASSWD: ALL grants unrestricted root privileges.
        This preserves the original reference configuration.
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
        """Prevent virtual terminal login prompts."""

        self.progress(30, "Disabling virtual terminal getty services...")

        for number in range(1, 7):
            service = (
                f"/etc/systemd/system/getty@tty{number}.service"
            )

            self.create_symlink(service, "/dev/null")

        self.log("Getty services tty1 through tty6 masked.")

    def configure_kiosk_service(self):
        """Create and enable the kiosk systemd service."""

        self.progress(40, "Creating kiosk systemd service...")

        service_content = f"""\
[Unit]
Description=TruWipe Kiosk Session
After=systemd-user-sessions.service getty@tty1.service plymouth-quit-wait.service
Conflicts=getty@tty1.service

[Service]
User={KIOSK_USER}
Group={KIOSK_USER}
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
xset -dpms
xset s off
xset s noblank

# Use a black background during application startup.
xsetroot -solid black

# Detect the connected display resolution.
xrandr --auto

# Start the Openbox session.
exec openbox-session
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

# Launch TruWipe and exit Openbox when it closes.
(
    QT_AUTO_SCREEN_SCALE_FACTOR=0 {binary}
    openbox --exit
) &
""".format(binary=shlex.quote(str(TRUWIPE_BINARY)))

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
    Option "DontVTSwitch" "true"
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
        self.configure_sudoers()
        self.mask_getty_services()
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
