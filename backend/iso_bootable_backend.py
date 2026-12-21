# =====================================================================================
# BACKEND  -  iso_bootable_backend_updated.py   (USB detection, writing, pause/resume, cancel)
# RUN THIS FILE:  python3 iso_bootable_backend_updated.py
# Needs iso_bootable_frontend_updated.py in the same folder.
# =====================================================================================
import json, os, shutil, signal, subprocess, sys, threading, re, time, tempfile, queue, shlex
from pathlib import Path
from PyQt6.QtCore import QEvent, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication, QComboBox, QFileDialog, QGridLayout, QMainWindow

from pathlib import Path


# from iso_bootable_frontend_updated import APP_VERSION, Ui_MainWindow, install_app_identity, popup_is_open, show_popup, show_toast

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

if str(FRONTEND_DIR) not in sys.path:
    sys.path.insert(0, str(FRONTEND_DIR))

from backend.build_worker import BuildWorker

from iso_bootable_frontend_updated import (
    APP_VERSION,
    Ui_MainWindow,
    install_app_identity,
    popup_is_open,
    show_popup,
    show_toast
)


from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QMainWindow,
    QWidget,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QComboBox,
    QProgressBar,
    QMessageBox,
    QCheckBox,
    QDialog,
    QPlainTextEdit,
)


CHUNK_SIZE = 4 * 1024 * 1024
# Linux/Wayland lets an app NOT choose its own window position, so the window cannot open centred.
# With True the app runs through XWayland (X11) when its libraries are present, which allows centring.
PREFER_X11 = True
MIN_USB_BYTES = 2 * 10**9          # the ISO is at least 2 GB: smaller drives are listed but cannot be selected

# What to remove from the USB when the user cancels:
#   "quick" -> erase partition table + filesystem signatures and zero the first 32 MiB (fast)
#   "full"  -> additionally zero every byte that was written (as slow as the write itself)
WIPE_ON_CANCEL = "quick"

# Runs as root through ONE pkexec call (a normal user cannot signal or clean up after a root process).
# dd uses the same options as the original code. On cancel the app creates the cancel file; the watcher
# stops dd and the same root script then erases what was already written, so no second password prompt.
# Args: $1 iso  $2 device  $3 cancel file  $4 max MiB (ISO size)  $5 wipe mode  $6 pause file
# Pause = SIGSTOP on dd while the pause file exists, resume = SIGCONT when it is removed (continues exactly where it stopped).
WRITE_SCRIPT = r'''
# Limit unwritten (cached) data for THIS device to 32 MiB: progress becomes real and cancel has little to flush.
# Needs a recent kernel (strict_limit, 6.2+); on older kernels these lines are harmless no-ops.
bdi="/sys/block/$(basename "$2")/bdi"
if [ -w "$bdi/max_bytes" ]; then
  echo 33554432 > "$bdi/max_bytes" 2>/dev/null
  echo 1 > "$bdi/strict_limit" 2>/dev/null
fi
dd if="$1" of="$2" bs=4M iflag=fullblock conv=fsync status=progress &
pid=$!
( paused=0
  while kill -0 "$pid" 2>/dev/null; do
    if [ -e "$3" ]; then kill -CONT "$pid" 2>/dev/null; kill -TERM "$pid"; exit 0; fi
    if [ -e "$6" ]; then
      if [ "$paused" = 0 ]; then kill -STOP "$pid" && paused=1; fi
    elif [ "$paused" = 1 ]; then
      kill -CONT "$pid" && paused=0
    fi
    sleep 0.2
  done ) 2>/dev/null &
wait "$pid"
code=$?
if [ -e "$3" ]; then
  n=$(cat "$3" 2>/dev/null)
  case "$n" in ''|*[!0-9]*) n=64 ;; esac
  [ "$n" -gt "$4" ] && n="$4"
  if [ "$5" != "full" ] && [ "$n" -gt 32 ]; then n=32; fi
  wipefs -a "$2" >/dev/null 2>&1
  dd if=/dev/zero of="$2" bs=1M count="$n" conv=fsync status=none 2>/dev/null
  blockdev --rereadpt "$2" >/dev/null 2>&1
fi
echo 0 > "$bdi/strict_limit" 2>/dev/null
echo 100 > "$bdi/max_ratio" 2>/dev/null
exit $code
'''
CREATE_TEXT = "Create Bootable USB"
CANCEL_TEXT = "Cancel"
WRITING_FORMAT = "Writing… %p%"


# ----------------------------------------------------------------- helpers
def format_gb(n):
    """File size in decimal GB with two decimals, e.g. 1.88 GB (same unit as the USB sizes)."""
    return f"{n/10**9:.2f} GB"

def prefer_x11_for_positioning():
    """Wayland does not let an app choose its window position, so it cannot open centred there; X11 (XWayland) can.
    X11 mode is tested first in a throw-away process, so a missing library can never stop the app from starting."""
    if not PREFER_X11 or os.environ.get("QT_QPA_PLATFORM"): return
    if os.environ.get("XDG_SESSION_TYPE","").lower()!="wayland" or not os.environ.get("DISPLAY"): return
    r=None
    try:
        r=subprocess.run([sys.executable,"-c","from PyQt6.QtWidgets import QApplication; print(QApplication([]).platformName())"],
                         env={**os.environ,"QT_QPA_PLATFORM":"xcb"},capture_output=True,text=True,timeout=20)
    except (OSError,subprocess.TimeoutExpired): pass
    if r and r.returncode==0 and r.stdout.strip()=="xcb":
        os.environ["QT_QPA_PLATFORM"]="xcb"; return
    lines=[l for l in ((r.stderr if r else "") or "").splitlines() if l.strip()]
    print("[app] X11 mode is NOT available, so the window cannot be centred under Wayland.")
    print("[app] reason: "+(" | ".join(lines[-3:]) if lines else "the test run failed"))
    print("[app] fix:    sudo apt install libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4   (then start the app again)")

def format_size(n):
    """Marketing-style size: 26GB, 512MB, 1.5TB."""
    if n <= 0: return "Unknown size"
    if n >= 10**12: return f"{n/10**12:.1f}TB".replace(".0TB", "TB")
    if n >= 10**9: return f"{round(n/10**9)}GB"
    if n >= 10**6: return f"{round(n/10**6)}MB"
    return f"{n}B"

def spaced_size(n):
    """Size with a space before the unit, e.g. 32 GB (used in the popups)."""
    return re.sub(r"(\d)([A-Za-z])", r"\1 \2", format_size(n))

def usb_name(d):
    name = " ".join(str(d.get("model") or "").replace("_", " ").split())
    return name or "USB Drive"

def get_block_devices():
    p = subprocess.run(["lsblk","--json","--bytes","--paths","--output",
        "NAME,PATH,TYPE,TRAN,RM,SIZE,FSTYPE,MOUNTPOINTS,MODEL,SERIAL"],
        capture_output=True,text=True,check=True,timeout=10)
    return json.loads(p.stdout).get("blockdevices", [])

def find_device(path, devices=None):
    if devices is None: devices = get_block_devices()
    for d in devices:
        if d.get("path") == path: return d
        found = find_device(path, d.get("children") or [])
        if found: return found
    return None

def mounts_for(d):
    result = [m for m in (d.get("mountpoints") or []) if m]
    for c in d.get("children") or []: result.extend(mounts_for(c))
    return list(dict.fromkeys(result))

def mount_entries(d):
    """(device path, mountpoint) pairs for a disk and its partitions."""
    out = [(d.get("path"), m) for m in (d.get("mountpoints") or []) if m]
    for c in d.get("children") or []: out.extend(mount_entries(c))
    return list(dict.fromkeys(out))

def unmount_partition(dev, mount, cancel_event, tries=4):
    """Try the desktop unmount (no password) a few times, then pkexec umount once.
    Returns "" on success, else an error message."""
    last = ""
    if shutil.which("udisksctl"):
        for _ in range(tries):
            if cancel_event.is_set(): raise InterruptedError()
            p = subprocess.run(["udisksctl","unmount","-b",dev],capture_output=True,text=True,timeout=60)
            if p.returncode == 0: return ""
            last = (p.stderr or p.stdout or "").strip()
            if "not mounted" in last.lower(): return ""
            time.sleep(1)
    if cancel_event.is_set(): raise InterruptedError()
    p = subprocess.run(["pkexec","umount","--",mount],capture_output=True,text=True,timeout=60)
    if p.returncode == 0: return ""
    last = (p.stderr or p.stdout or last or "target is busy").strip()
    return (f"Could not unmount {mount}: {last}\n\n"
            "Close any file manager window, terminal or app that is using the USB "
            "(or eject it from the file manager), then try again.")

def stray_writers(target):
    """PIDs of dd processes already writing to this device (e.g. left over from an old cancelled run)."""
    pids = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit(): continue
        try:
            with open(f"/proc/{pid}/cmdline","rb") as fh: args = fh.read().split(b"\0")
        except OSError: continue
        if args and os.path.basename(args[0].decode(errors="ignore")) == "dd" and f"of={target}".encode() in args:
            pids.append(pid)
    return pids

def eject_drive(target):
    """Safely remove a USB disk: unmount its partitions, flush buffers, power the drive off.
    Returns "" on success, else a readable error message."""
    try: d = find_device(target)
    except Exception as e: return f"Could not read the drive state: {e}"
    if d is None: return ""                                   # already gone = nothing left to eject
    for dev, mount in mount_entries(d):
        err = unmount_partition(dev, mount, threading.Event())
        if err: return err
    try: subprocess.run(["sync"], timeout=120)
    except (OSError, subprocess.TimeoutExpired): pass
    if shutil.which("udisksctl"):
        p = subprocess.run(["udisksctl","power-off","-b",target],capture_output=True,text=True,timeout=60)
    elif shutil.which("eject"):
        p = subprocess.run(["eject",target],capture_output=True,text=True,timeout=60)
    else:
        return "Neither udisksctl nor eject is installed, so the drive cannot be ejected from here."
    if p.returncode == 0: return ""
    return f"Could not eject {target}: {(p.stderr or p.stdout or 'unknown error').strip()}"

def identity(d):
    return (d.get("path"), str(d.get("size") or ""), str(d.get("model") or "").strip(),
            str(d.get("serial") or "").strip(), str(d.get("tran") or "").lower())

def find_usb_disks():
    result = []
    def visit(d):
        if d.get("type") == "disk" and str(d.get("tran") or "").lower() == "usb" and d.get("path"):
            result.append(d)
        for c in d.get("children") or []: visit(c)
    for d in get_block_devices(): visit(d)
    return result

def repolish(w):
    w.style().unpolish(w); w.style().polish(w); w.update()


# ----------------------------------------------------------------- writer thread
class UsbWriterThread(QThread):
    progress = pyqtSignal(int)
    status = pyqtSignal(str)
    success = pyqtSignal(str)
    error = pyqtSignal(str)
    cancelled = pyqtSignal(str)
    def __init__(self, iso, target, expected, parent=None):
        super().__init__(parent); self.iso=iso; self.target=target; self.expected=expected
        self.cancel_event=threading.Event(); self.process=None; self.lock=threading.Lock()
        self.cancel_file=None; self.cancel_dir=None; self.pause_file=None; self.pause_requested=False
        self.bytes_written=0; self.cancel_requested=False; self.poll_stop=threading.Event()
    def cancel(self):
        self.cancel_event.set()
        f = self.cancel_file
        if f and not self.cancel_requested:
            self.cancel_requested = True
            mib = self.bytes_written // (1024*1024) + 64      # margin: progress lines lag by ~1 s
            try:
                with open(f + ".tmp", "w") as fh: fh.write(str(mib))
                os.replace(f + ".tmp", f)                      # atomic: watcher never sees an empty file
            except OSError: pass
    def _touch_pause(self):
        if self.pause_file:
            try: open(self.pause_file, "a").close()
            except OSError: pass
    def pause(self):
        self.pause_requested = True; self._touch_pause()
    def resume(self):
        self.pause_requested = False
        if self.pause_file:
            try: os.remove(self.pause_file)
            except OSError: pass
    def _device_sectors(self):
        """512-byte sectors the kernel has completed writing to the device (real USB progress, not RAM cache)."""
        try:
            with open(f"/sys/block/{os.path.basename(self.target)}/stat") as fh: return int(fh.read().split()[6])
        except (OSError, ValueError, IndexError): return None
    def _poll_progress(self, base, size):
        last = -1
        while not self.poll_stop.wait(0.5):
            if self.cancel_event.is_set(): return
            cur = self._device_sectors()
            if cur is None: return
            pct = min(99, max(0, int((cur - base) * 512 * 100 / size)))
            if pct != last: last = pct; self.progress.emit(pct)
    def check_cancel(self):
        if self.cancel_event.is_set(): raise InterruptedError()
    def run(self):
        try:
            if not sys.platform.startswith("linux"): raise RuntimeError("USB writing is Linux-only.")
            if not shutil.which("pkexec"): raise RuntimeError("pkexec is unavailable; configure PolicyKit.")
            iso=Path(self.iso)
            if not iso.is_file() or not os.access(iso, os.R_OK) or iso.stat().st_size <= 0:
                raise RuntimeError("ISO is missing, unreadable, or empty.")
            size=iso.stat().st_size; self.check_cancel()
            d=find_device(self.target)
            if not d or d.get("type")!="disk" or str(d.get("tran") or "").lower()!="usb":
                raise RuntimeError("Target is not a detected whole USB disk.")
            if identity(d)!=self.expected: raise RuntimeError("USB identity changed; select it again.")
            capacity=int(d.get("size") or 0)
            if capacity<=0 or size>capacity: raise RuntimeError("ISO exceeds USB capacity or capacity is unknown.")
            stray=stray_writers(self.target)
            if stray:
                raise RuntimeError(f"Another dd (PID {', '.join(stray)}) is still writing to {self.target}, probably from an "
                                   f"earlier cancelled run. It slows down every new write.\n\nStop it with:  sudo kill {' '.join(stray)}  and try again.")
            mounts=mounts_for(d)
            if any(m in {"/","/boot","/boot/efi","/usr","/var"} for m in mounts):
                raise RuntimeError("Safety check: target contains a protected system mount.")
            for dev,m in mount_entries(d):
                self.check_cancel(); self.status.emit("Unmounting "+m+"...")
                err=unmount_partition(dev,m,self.cancel_event)
                if err: raise RuntimeError(err)
            self.check_cancel(); d=find_device(self.target)
            if not d or identity(d)!=self.expected: raise RuntimeError("USB changed or disconnected before writing.")
            if mounts_for(d): raise RuntimeError("Some USB filesystems are still mounted.")
            self.status.emit("Writing ISO to USB...")
            base=self._device_sectors()
            self.cancel_dir=tempfile.mkdtemp(prefix="isowriter_")
            self.cancel_file=os.path.join(self.cancel_dir,"cancel")
            self.pause_file=os.path.join(self.cancel_dir,"pause")
            if self.pause_requested: self._touch_pause()
            p=subprocess.Popen(["pkexec","sh","-c",WRITE_SCRIPT,"sh",self.iso,self.target,self.cancel_file,
                 str(-(-size//(1024*1024))),WIPE_ON_CANCEL,self.pause_file],
                stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True,bufsize=1,start_new_session=True)
            with self.lock: self.process=p
            if base is not None: threading.Thread(target=self._poll_progress,args=(base,size),daemon=True).start()
            buf=""
            while True:
                if self.cancel_event.is_set() and p.poll() is None: self.cancel()
                ch=p.stderr.read(1)
                if ch=="": break
                if ch in "\r\n":
                    m=re.search(r"(\d+)\s+bytes",buf)
                    if m:
                        self.bytes_written=int(m.group(1))        # used for the cancel clean-up size
                        if base is None: self.progress.emit(min(99,int(self.bytes_written*100/size)))
                    buf=""
                else: buf=(buf+ch)[-4096:]
            code=p.wait(); self.poll_stop.set()
            with self.lock: self.process=None
            if self.cancel_event.is_set():
                self.cancelled.emit("Writing was cancelled and the data already written to the USB was erased."); return
            if code: raise RuntimeError("ISO writing failed or authorization was denied. USB may be partially written.")
            self.progress.emit(100)
            self.success.emit(f"Bootable USB created successfully.\n\nISO: {self.iso}\nUSB: {self.target}\nBytes written: {size:,}")
        except InterruptedError:
            self.cancelled.emit("Writing was cancelled. The USB may contain an incomplete image.")
        except Exception as e: self.error.emit(str(e))
        finally:
            self.poll_stop.set()
            if self.cancel_dir:
                shutil.rmtree(self.cancel_dir, ignore_errors=True); self.cancel_file=None; self.cancel_dir=None; self.pause_file=None
            with self.lock: p=self.process; self.process=None
            if p and p.poll() is None:
                try: os.killpg(p.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError):
                    try: p.terminate()
                    except OSError: pass
                try: p.wait(timeout=5)
                except subprocess.TimeoutExpired: p.kill()


# ----------------------------------------------------------------- eject thread
class EjectThread(QThread):
    done = pyqtSignal(str)          # carries the drive label
    failed = pyqtSignal(str)
    def __init__(self, target, label, parent=None):
        super().__init__(parent); self.target=target; self.label=label
    def run(self):
        try: err = eject_drive(self.target)
        except Exception as e: err = str(e)
        if err: self.failed.emit(err)
        else: self.done.emit(self.label)



# ----------------------------------------------------------------- main window

class IsoBootableWindow(QMainWindow, Ui_MainWindow):
    def __init__(self):
        super().__init__()
        self.setupUi(self)

        # ================= CUSTOM ISO VARIABLES =================
        self.selected_custom_iso = ""
        self.selected_truwipe_build = ""
        self.selected_os_type = "Ubuntu (Linux)"
        self.selected_os_version = "24.04.4 LTS"
        self.custom_workspace = None
        self.custom_worker = None
        self.custom_build_running = False
        self.setup_custom_iso_ui()

        self._centered = False; self.cancelling = False
        self.paused = False
        self.worker=None; self.last_operation=None; self.state="idle"; self.ejector=None

        self.navGroup.idClicked.connect(self.stackedWidget_pages.setCurrentIndex)   # highlighted nav = current page
        self.pushButton_browseISO.clicked.connect(self.browse_iso)
        self.pushButton_createISO.clicked.connect(self.on_action_clicked)           # create / cancel toggle
        self.lineEdit_isoPath.textChanged.connect(self.on_iso_changed)

        self.set_idle(); self.set_strip("idle", "Ready", 0); self.refresh_usb()
        self.timer=QTimer(self); self.timer.timeout.connect(self.refresh_usb); self.timer.start(3000)



    # -----------------------------------------------------------------
    # CUSTOM ISO UI
    def setup_custom_iso_ui(self):

        panel = QWidget(self.page_customISO)
        panel.setObjectName("customIsoPanel")

        main_layout = QVBoxLayout(panel)
        main_layout.setContentsMargins(0, 10, 0, 0)
        main_layout.setSpacing(14)

        # Operating System
        self.customTypeLabel = QLabel("Operating System:")
        self.customTypeLabel.setObjectName("customFieldLabel")

        self.customOsType = QComboBox()
        self.customOsType.setObjectName("customOsType")
        self.customOsType.addItem("Ubuntu (Linux)")

        main_layout.addWidget(self.customTypeLabel)
        main_layout.addWidget(self.customOsType)

        # OS Version
        self.customVersionLabel = QLabel("Ubuntu Version:")
        self.customVersionLabel.setObjectName("customFieldLabel")

        self.customOsVersion = QLineEdit()
        self.customOsVersion.setObjectName("customOsVersion")
        self.customOsVersion.setText("24.04.4 LTS")
        self.customOsVersion.setReadOnly(True)

        main_layout.addWidget(self.customVersionLabel)
        main_layout.addWidget(self.customOsVersion)

        # TruWipe Build Folder
        self.truwipeBuildLabel = QLabel("TruWipe Build Folder:")
        self.truwipeBuildLabel.setObjectName("customFieldLabel")

        build_layout = QHBoxLayout()

        self.truwipeBuildPath = QLineEdit()
        self.truwipeBuildPath.setObjectName("truwipeBuildPath")
        self.truwipeBuildPath.setReadOnly(True)

        self.truwipeBuildBrowse = QPushButton("Browse...")
        self.truwipeBuildBrowse.setObjectName("truwipeBuildBrowse")

        build_layout.addWidget(self.truwipeBuildPath, 1)
        build_layout.addWidget(self.truwipeBuildBrowse)

        main_layout.addWidget(self.truwipeBuildLabel)
        main_layout.addLayout(build_layout)

        # Original Ubuntu ISO
        self.customIsoLabel = QLabel("Original Ubuntu ISO:")
        self.customIsoLabel.setObjectName("customFieldLabel")

        iso_layout = QHBoxLayout()

        self.customIsoPath = QLineEdit()
        self.customIsoPath.setObjectName("customIsoPath")
        self.customIsoPath.setReadOnly(True)

        self.customIsoBrowse = QPushButton("Browse...")
        self.customIsoBrowse.setObjectName("customIsoBrowse")

        iso_layout.addWidget(self.customIsoPath, 1)
        iso_layout.addWidget(self.customIsoBrowse)

        main_layout.addWidget(self.customIsoLabel)
        main_layout.addLayout(iso_layout)

        # Reuse the existing output widgets, but place them inside this form
        # after the ISO field instead of leaving them behind in customLayout.
        self.customLayout.removeWidget(self.label_customOutput)
        self.customLayout.removeItem(self.outputPathLayout)
        main_layout.addWidget(self.label_customOutput)
        main_layout.addLayout(self.outputPathLayout)

        self.aggressiveDebloatCheck = QCheckBox(
            "Optimize Ubuntu by removing selected packages"
        )
        self.aggressiveDebloatCheck.setObjectName("aggressiveDebloatCheck")
        self.aggressiveDebloatCheck.setChecked(False)
        self.aggressiveDebloatCheck.setToolTip(
            "When enabled, APT will first generate a removal plan. "
            "No packages are removed until you review and approve that plan."
        )
        main_layout.addWidget(self.aggressiveDebloatCheck)

        # Workspace controls
        self.customCleanupButton = QPushButton("Cleanup Workspace")
        self.customCleanupButton.setObjectName("customCleanupButton")

        self.customUnmountButton = QPushButton("Unmount")
        self.customUnmountButton.setObjectName("customUnmountButton")
        self.customUnmountButton.setEnabled(False)

        controls = QHBoxLayout()
        controls.addWidget(self.customUnmountButton)
        controls.addWidget(self.customCleanupButton)

        main_layout.addLayout(controls)

        # Progress
        self.customProgress = QProgressBar()
        self.customProgress.setObjectName("customProgress")
        self.customProgress.setRange(0, 100)
        self.customProgress.setValue(0)
        self.customProgress.setFormat("%p%")

        main_layout.addWidget(self.customProgress)

        # Status
        self.customStatus = QLabel(
            "Ready to create a custom Ubuntu ISO."
        )
        self.customStatus.setObjectName("customStatus")
        self.customStatus.setWordWrap(True)

        main_layout.addWidget(self.customStatus)

        # Build button
        self.customBuildButton = QPushButton("BUILD")
        self.customBuildButton.setObjectName("customBuildButton")
        self.customBuildButton.setMinimumHeight(46)

        main_layout.addWidget(self.customBuildButton)

        # Insert custom controls into existing frontend layout.
        self.customLayout.insertWidget(2, panel)

        # Signals
        self.customIsoBrowse.clicked.connect(self.browse_custom_iso)
        self.truwipeBuildBrowse.clicked.connect(self.browse_truwipe_build)
        self.customOutputBrowse.clicked.connect(self.browse_custom_output)

        self.customOsType.currentTextChanged.connect(
            self.on_custom_os_changed
        )

        self.customOsVersion.textChanged.connect(
            self.on_custom_version_changed
        )

        self.customBuildButton.clicked.connect(
            self.validate_custom_iso_inputs
        )

        self.customCleanupButton.clicked.connect(
            self.cleanup_custom_workspace
        )

        self.selected_os_type = self.customOsType.currentText()
        self.selected_os_version = self.customOsVersion.text().strip()

    # def browse_custom_iso(self):
    #     if self.custom_build_running:
    #         return
    #     file_path, _ = QFileDialog.getOpenFileName(
    #         self,
    #         "Select Fresh Ubuntu ISO",
    #         str(Path.home()),
    #         "ISO Files (*.iso)"
    #     )
    #     if file_path:
    #         self.selected_custom_iso = file_path
    #         self.customIsoPath.setText(file_path)

    def browse_custom_iso(self):
        if self.custom_build_running:
            return

        default_dir = PROJECT_ROOT / "iso_build" / "24-noble" / "iso"
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Ubuntu 24.04.4 or 20.04 Desktop ISO",
            str(default_dir),
            "ISO Files (*.iso)",
        )

        if file_path:
            path = Path(file_path)
            if path.suffix.lower() != ".iso" or not path.is_file() or not os.access(path, os.R_OK):
                QMessageBox.warning(self, "Invalid Ubuntu ISO", "Please select a readable .iso file.")
                return
            self.selected_custom_iso = str(path)
            self.customIsoPath.setText(str(path))
            if path.name.lower().startswith("ubuntu-20.04"):
                self.selected_os_version = "20.04 LTS"
            else:
                self.selected_os_version = "24.04.4 LTS"
            self.customOsVersion.setText(self.selected_os_version)

    def browse_truwipe_build(self):
        if self.custom_build_running:
            return

        default_dir = Path("/opt/.phoenix/TruWipe")
        if not default_dir.is_dir():
            default_dir = PROJECT_ROOT

        folder_path = QFileDialog.getExistingDirectory(
            self,
            "Select TruWipe Build Folder",
            str(default_dir),
            QFileDialog.Option.ShowDirsOnly,
        )

        if folder_path:
            path = Path(folder_path)
            if not path.is_dir() or not (path / "TruWipe").is_file():
                QMessageBox.warning(
                    self,
                    "Invalid TruWipe Build",
                    "The selected folder must contain the TruWipe executable.",
                )
                return
            self.selected_truwipe_build = str(path)
            self.truwipeBuildPath.setText(str(path))

    def browse_custom_output(self):
        if self.custom_build_running:
            return

        source_text = self.customIsoPath.text().strip()
        source_iso = Path(source_text) if source_text else None
        output_dir = PROJECT_ROOT / "output"

        iso_tag = "20.04" if (source_iso and source_iso.name.lower().startswith("ubuntu-20.04")) else "24.04.4"
        default_output = (
            output_dir / f"TruWipe-Ubuntu-{iso_tag}-amd64-bootfix.iso"
        )

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Boot-Fixed Ubuntu ISO",
            str(default_output),
            "ISO Files (*.iso)",
        )

        if file_path:
            path = Path(file_path)
            if path.suffix.lower() != ".iso":
                path = path.with_name(path.name + ".iso")

            if source_iso and path.resolve() == source_iso.resolve():
                QMessageBox.warning(self, "Invalid Output", "The custom ISO cannot overwrite the source ISO.")
                return

            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                if not os.access(path.parent, os.W_OK):
                    raise PermissionError("The output directory is not writable.")
            except OSError as error:
                QMessageBox.critical(self, "Invalid Output Location", str(error))
                return

            if path.exists():
                QMessageBox.warning(
                    self,
                    "Output Already Exists",
                    f"The file already exists:\n{path}\n\nChoose a different filename. Existing files are never overwritten.",
                )
                return

            self.customOutputPath.setText(str(path))

    def on_custom_os_changed(self, os_type):
        self.selected_os_type = os_type

    def on_custom_version_changed(self, version):
        self.selected_os_version = version.strip()

    # def validate_custom_iso_inputs(self):
    #     # The same BUILD button becomes Cancel while the worker is running.
    #     if self.custom_build_running:
    #         self.customStatus.setText("Cancelling custom ISO creation...")
    #         self.customBuildButton.setEnabled(False)
    #         if self.custom_worker:
    #             self.custom_worker.cancel()
    #         return

    #     os_type = self.customOsType.currentText().strip()
    #     version = self.customOsVersion.text().strip()
    #     build_text = self.truwipeBuildPath.text().strip()
    #     iso_text = self.customIsoPath.text().strip()

    #     if os_type != "Linux (Ubuntu)":
    #         QMessageBox.warning(
    #             self, "Unsupported Operating System",
    #             "Currently, only Linux (Ubuntu) is supported."
    #         )
    #         return
    #     if not build_text:
    #         QMessageBox.warning(
    #             self, "Missing TruWipe Build",
    #             "Please select your TruWipe build folder."
    #         )
    #         return
    #     build = Path(build_text)
    #     if not build.is_dir() or not any(build.iterdir()):
    #         QMessageBox.warning(
    #             self, "Invalid TruWipe Build",
    #             "The selected TruWipe build folder does not exist or is empty."
    #         )
    #         return
    #     if not iso_text:
    #         QMessageBox.warning(
    #             self, "Missing Ubuntu ISO",
    #             "Please select the fresh Ubuntu ISO file."
    #         )
    #         return
    #     iso = Path(iso_text)
    #     if not iso.is_file() or iso.suffix.lower() != ".iso" or iso.stat().st_size == 0:
    #         QMessageBox.warning(
    #             self, "Invalid Ubuntu ISO",
    #             "Choose an existing, non-empty .iso file."
    #         )
    #         return

    #     version_label = version or iso.stem.replace("ubuntu-", "")
    #     safe_version = re.sub(r"[^A-Za-z0-9._-]+", "-", version_label).strip("-")
    #     default_output = Path.home() / "Desktop" / f"TruWipe-Ubuntu-{safe_version}-custom.iso"
    #     output_text, _ = QFileDialog.getSaveFileName(
    #         self,
    #         "Save Custom Ubuntu ISO",
    #         str(default_output),
    #         "ISO Images (*.iso)"
    #     )
    #     if not output_text:
    #         return
    #     if not output_text.lower().endswith(".iso"):
    #         output_text += ".iso"
    #     output = Path(output_text)

    #     if output.resolve() == iso.resolve():
    #         QMessageBox.warning(
    #             self, "Invalid Output",
    #             "The custom ISO must be saved as a new file, not over the original ISO."
    #         )
    #         return
    #     if output.exists():
    #         QMessageBox.warning(
    #             self, "Output Already Exists",
    #             "A file with that name already exists. Choose a different filename."
    #         )
    #         return

    #     # Confirm before starting a potentially long multi-gigabyte operation.
    #     answer = QMessageBox.question(
    #         self,
    #         "Start Custom ISO Build",
    #         "The application will inspect the Ubuntu ISO, add TruWipe to its layered "
    #         "Live filesystem, update the initramfs and create a new ISO.\n\n"
    #         "Only Ubuntu images using the supported layered Casper + Zstandard initramfs "
    #         "layout can be built by this version.\n\n"
    #         f"Original ISO:\n{iso}\n\nOutput:\n{output}\n\nContinue?",
    #         QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
    #         QMessageBox.StandardButton.No
    #     )
    #     if answer != QMessageBox.StandardButton.Yes:
    #         return

    #     self.selected_os_type = os_type
    #     self.selected_os_version = version
    #     self.custom_build_running = True
    #     self.customBuildButton.setText("Cancel")
    #     self.customBuildButton.setEnabled(True)
    #     self.customProgress.setRange(0, 100)
    #     self.customProgress.setValue(0)
    #     self.customStatus.setText("Starting custom ISO creation...")
    #     self.statusBar().showMessage("Preparing Custom ISO build...")

    #     self.customIsoBrowse.setEnabled(False)
    #     self.truwipeBuildBrowse.setEnabled(False)
    #     self.customOsType.setEnabled(False)
    #     self.customOsVersion.setEnabled(False)
    #     self.customCleanupButton.setEnabled(False)

    #     self.custom_worker = CustomIsoWorker(
    #         str(iso), str(build), str(output), version, self
    #     )
    #     self.custom_worker.progress.connect(self.customProgress.setValue)
    #     self.custom_worker.status.connect(self.customStatus.setText)
    #     self.custom_worker.status.connect(self.statusBar().showMessage)
    #     self.custom_worker.workspace_ready.connect(self.on_custom_workspace_ready)
    #     self.custom_worker.success.connect(self.custom_iso_success)
    #     self.custom_worker.error.connect(self.custom_iso_error)
    #     self.custom_worker.finished.connect(self.custom_worker_finished)
    #     self.custom_worker.start()


    def validate_custom_iso_inputs(self):

        if self.custom_build_running:
            self.customStatus.setText(
                "Cancelling custom ISO creation..."
            )
            self.customBuildButton.setEnabled(False)

            if self.custom_worker:
                self.custom_worker.cancel()

            return

        os_type = self.customOsType.currentText().strip()
        version = self.customOsVersion.text().strip()

        build_text = self.truwipeBuildPath.text().strip()
        iso_text = self.customIsoPath.text().strip()
        output_text = self.customOutputPath.text().strip()

        if os_type != "Ubuntu (Linux)":
            QMessageBox.warning(
                self,
                "Unsupported Operating System",
                "Currently, only Ubuntu Linux is supported."
            )
            return

        if not build_text:
            QMessageBox.warning(
                self,
                "Missing TruWipe Build",
                "Please select your TruWipe build folder."
            )
            return

        build = Path(build_text)

        if not build.is_dir() or not (build / "TruWipe").is_file():
            QMessageBox.warning(
                self,
                "Invalid TruWipe Build",
                "The selected TruWipe build folder must contain the TruWipe executable."
            )
            return

        truwipe_executable = build / "TruWipe"
        if not os.access(truwipe_executable, os.X_OK) or truwipe_executable.stat().st_size == 0:
            QMessageBox.warning(
                self,
                "Invalid TruWipe Executable",
                "The TruWipe executable is missing, empty, or not marked executable."
            )
            return

        if not iso_text:
            QMessageBox.warning(
                self,
                "Missing Ubuntu ISO",
                "Please select the original Ubuntu Desktop ISO."
            )
            return

        iso = Path(iso_text)

        if (
            not iso.is_file()
            or iso.suffix.lower() != ".iso"
            or iso.stat().st_size == 0
        ):
            QMessageBox.warning(
                self,
                "Invalid Ubuntu ISO",
                "Choose a valid, non-empty Ubuntu ISO."
            )
            return

        if not output_text:
            QMessageBox.warning(
                self,
                "Missing Output Location",
                "Please select where the custom ISO should be saved."
            )
            return

        output = Path(output_text)

        if not output_text.lower().endswith(".iso"):
            QMessageBox.warning(
                self,
                "Invalid Output",
                "Output filename must end with .iso."
            )
            return

        if output.resolve() == iso.resolve():
            QMessageBox.warning(
                self,
                "Invalid Output",
                "The output ISO cannot overwrite the original ISO."
            )
            return

        if output.exists():
            QMessageBox.warning(
                self,
                "Output Already Exists",
                "The selected output file already exists. Choose another filename."
            )
            return

        # Strict target compatibility check. Do not let an incompatible release
        # proceed merely because of an editable or misleading filename.
        iso_name = iso.name.lower()
        is_noble = iso_name == "ubuntu-24.04.4-desktop-amd64.iso"
        is_focal = iso_name.startswith("ubuntu-20.04") and iso_name.endswith("-desktop-amd64.iso")
        if not (is_noble or is_focal):
            QMessageBox.warning(
                self,
                "Unsupported Ubuntu ISO",
                "This builder supports Ubuntu 24.04.4 or Ubuntu 20.04 Desktop AMD64.\n\n"
                f"Selected file: {iso.name}",
            )
            return

        self.selected_os_version = "20.04 LTS" if is_focal else "24.04.4 LTS"
        self.customOsVersion.setText(self.selected_os_version)

        try:
            inspection = subprocess.run(
                ["xorriso", "-indev", str(iso), "-ls", "/casper", "-end"],
                capture_output=True,
                text=True,
                timeout=180,
            )
            listing = (inspection.stdout or "") + "\n" + (inspection.stderr or "")
            if is_focal:
                if inspection.returncode != 0 or "filesystem.squashfs" not in listing:
                    QMessageBox.warning(
                        self,
                        "Incompatible Ubuntu ISO",
                        "The selected ISO is not a compatible Ubuntu 20.04 Desktop AMD64 classic Casper ISO "
                        "(missing casper/filesystem.squashfs).",
                    )
                    return
            else:
                required_layers = (
                    "minimal.squashfs",
                    "minimal.standard.squashfs",
                    "minimal.standard.live.squashfs",
                )
                missing_layers = [name for name in required_layers if name not in listing]
                if inspection.returncode != 0 or missing_layers:
                    QMessageBox.warning(
                        self,
                        "Incompatible Ubuntu ISO",
                        "The selected ISO is not a compatible Ubuntu 24.04.4 Desktop AMD64 layered ISO.\n\n"
                        + (f"Missing Casper layers: {', '.join(missing_layers)}" if missing_layers else "Could not inspect the ISO with xorriso."),
                    )
                    return
        except (OSError, subprocess.TimeoutExpired) as error:
            QMessageBox.critical(self, "ISO Validation Failed", f"Could not inspect the source ISO:\n{error}")
            return

        answer = QMessageBox.question(
            self,
            "Start Custom ISO Build",
            "Create a custom Ubuntu ISO containing TruWipe?\n\n"
            f"Original ISO:\n{iso}\n\n"
            f"TruWipe Build:\n{build}\n\n"
            f"Output ISO:\n{output}\n\n"
            "This operation may take several minutes.\n\nContinue?",
            QMessageBox.StandardButton.Yes |
            QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        self.selected_os_type = os_type
        self.selected_os_version = version
        self.selected_custom_iso = str(iso)
        self.selected_truwipe_build = str(build)

        self.start_custom_iso_build(
            os_type,
            version,
            iso,
            build,
            output,
            self.aggressiveDebloatCheck.isChecked(),
        )

    def start_custom_iso_build(
        self,
        os_type,
        version,
        iso,
        build,
        output,
        aggressive_debloat=False,
    ):
        """Apply the running UI state and start the existing Python builder worker."""
        if self.custom_build_running:
            return

        self.custom_build_running = True
        self.customBuildButton.setText("Cancel")
        self.customBuildButton.setEnabled(True)
        self.customProgress.setRange(0, 100)
        self.customProgress.setValue(0)
        self.customStatus.setText("Starting Ubuntu 24.04.4 Custom ISO creation...")
        self.statusBar().showMessage("Preparing Custom ISO build...")

        self.customIsoBrowse.setEnabled(False)
        self.truwipeBuildBrowse.setEnabled(False)
        self.customOutputBrowse.setEnabled(False)
        self.customOsType.setEnabled(False)
        self.customOsVersion.setEnabled(False)
        self.aggressiveDebloatCheck.setEnabled(False)
        self.customCleanupButton.setEnabled(False)

        self.start_build_worker(
            iso,
            build,
            output,
            os_type,
            version,
            aggressive_debloat,
        )

    def start_build_worker(
        self,
        iso,
        build,
        output,
        os_type="Ubuntu (Linux)",
        version="24.04.4 LTS",
        aggressive_debloat=False,
    ):
        """Start BuildWorker, which launches the existing privileged IsoBuilder pipeline."""
        if self.custom_worker is not None:
            return

        self.custom_worker = BuildWorker(
            str(iso),
            str(build),
            str(output),
            parent=self,
            os_type=os_type,
            os_version=version,
            aggressive_debloat=aggressive_debloat,
        )

        self.custom_worker.progress_updated.connect(
            self.handle_custom_build_progress
        )
        self.custom_worker.status_updated.connect(
            self.handle_custom_build_status
        )
        self.custom_worker.debloat_plan_ready.connect(
            self.handle_debloat_plan
        )
        self.custom_worker.build_succeeded.connect(
            self.handle_custom_build_success
        )
        self.custom_worker.build_failed.connect(
            self.handle_custom_build_error
        )
        self.custom_worker.build_cancelled.connect(
            self.handle_custom_build_error
        )
        self.custom_worker.finished.connect(
            self.custom_worker_finished
        )
        self.custom_worker.start()

    def handle_debloat_plan(self, plan):
        packages = plan.get("removal_packages", [])
        installations = plan.get("installation_packages", [])
        selected = plan.get("selected_packages", [])
        savings_kib = int(plan.get("estimated_savings_kib", 0))
        safe_to_execute = plan.get("safe_to_execute") is True
        lines = [
            "Initial selected packages:",
            *(f"  {package}" for package in selected),
            "",
            "Complete APT purge/autoremove closure:",
            *(f"  {package}" for package in packages),
            "",
            "Packages APT would install:",
            *(f"  {package}" for package in installations),
            *("  (none)" for _ in [None] if not installations),
            "",
            "Selected candidates retained by protection:",
            *(
                f"  {package}"
                for package in plan.get("protected_candidates", [])
            ),
            "",
            "Essential package check: " + str(plan.get("essential_check")),
            "Protected package check: " + str(plan.get("protected_check")),
            "Essential packages in removal set: "
            + (", ".join(plan.get("essential_removals", [])) or "(none)"),
            "Protected packages in removal set: "
            + (", ".join(plan.get("protected_removals", [])) or "(none)"),
            f"Estimated installed-size savings: {savings_kib:,} KiB "
            f"({savings_kib / 1024:.1f} MiB)",
            "",
            "Plan SHA-256: " + str(plan.get("plan_hash", "")),
        ]

        dialog = QDialog(self)
        dialog.setWindowTitle("Review APT Package Removal Plan")
        dialog.resize(700, 620)
        layout = QVBoxLayout(dialog)
        explanation = QLabel(
            "APT has completed a simulation. Review the exact removal set "
            "below. No packages have been removed."
            if safe_to_execute
            else "APT's simulated transaction includes unsafe or unsupported "
            "package actions. No package removal can be approved or executed."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)

        details = QPlainTextEdit(dialog)
        details.setReadOnly(True)
        details.setPlainText("\n".join(lines))
        layout.addWidget(details, 1)

        confirmation = QCheckBox(
            "I reviewed this exact package list and approve its removal."
        )
        confirmation.setEnabled(safe_to_execute)
        layout.addWidget(confirmation)

        buttons = QHBoxLayout()
        approve_button = QPushButton("Approve Package Removal")
        approve_button.setEnabled(False)
        cancel_button = QPushButton("Cancel Build" if safe_to_execute else "Close")
        buttons.addWidget(approve_button)
        buttons.addWidget(cancel_button)
        layout.addLayout(buttons)
        confirmation.toggled.connect(approve_button.setEnabled)
        approve_button.clicked.connect(dialog.accept)
        cancel_button.clicked.connect(dialog.reject)

        approved = dialog.exec() == QDialog.DialogCode.Accepted
        plan_hash = plan.get("plan_hash") if approved else None
        if self.custom_worker is not None:
            response_sent = self.custom_worker.respond_debloat_approval(
                plan_hash
            )
            if response_sent is None:
                self.customStatus.setText(
                    "Debloat approval was not sent; the build will stop "
                    "without package removal."
                )

    def handle_custom_build_progress(self, value, message=""):
        self.customProgress.setValue(max(0, min(100, int(value))))
        if message:
            self.customStatus.setText(message)
            self.statusBar().showMessage(message)

    def handle_custom_build_status(self, message):
        self.customStatus.setText(message)
        self.statusBar().showMessage(message)

    def handle_custom_build_success(
        self,
        output,
        recovery_username,
        recovery_password,
    ):
        self.custom_iso_success(
            output,
            recovery_username,
            recovery_password,
        )

    def handle_custom_build_error(self, message):
        self.custom_iso_error(message)

    def on_custom_workspace_ready(self, workspace):
        self.custom_workspace = workspace
        self.customStatus.setText(
            "Build workspace created. Temporary files will remain until you choose Cleanup Workspace."
        )

    def custom_iso_success(self, output, recovery_username, recovery_password):
        self.customProgress.setValue(100)

        self.customStatus.setText(
            "Custom ISO created successfully!"
        )

        self.statusBar().showMessage(
            "Custom ISO build completed."
        )

        recovery_dialog = QMessageBox(self)
        recovery_dialog.setWindowTitle("Custom ISO Created")
        recovery_dialog.setText(
            "Your custom Ubuntu ISO has been generated successfully.\n\n"
            f"{output}\n\n"
            "Save these recovery credentials securely. They are shown only "
            "once and are not saved by this application.\n\n"
            f"Recovery user: {recovery_username}\n"
            f"Recovery password: {recovery_password}\n\n"
            "Use the TruWipe diagnostic (text console) GRUB entry to sign in. "
            "This account is unprivileged and is intended for reading "
            "diagnostic logs."
        )
        recovery_dialog.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        recovery_dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
        recovery_dialog.exec()

        # Clear the form after successful completion
        QTimer.singleShot(1000, self.clear_custom_iso_form)


    def clear_custom_iso_form(self):

        self.customOsType.setCurrentIndex(0)
        self.customOsVersion.setText("24.04.4 LTS")
        self.aggressiveDebloatCheck.setChecked(False)

        self.truwipeBuildPath.clear()
        self.customIsoPath.clear()
        self.customOutputPath.clear()

        self.customProgress.setValue(0)

        self.customStatus.setText(
            "Ready to create a new Custom ISO."
        )

        self.selected_custom_iso = ""
        self.selected_truwipe_build = ""
        self.selected_os_type = "Ubuntu (Linux)"
        self.selected_os_version = "24.04.4 LTS"

        self.statusBar().showMessage(
            "Ready for a new Custom ISO build."
        )

      
       

    def custom_iso_error(self, message):
        self.customProgress.setValue(0)
        self.customStatus.setText("Custom ISO creation was cancelled." if "cancel" in message.lower() else "Custom ISO creation failed.")
        self.statusBar().showMessage(self.customStatus.text())
        if "cancel" in message.lower():
            QMessageBox.information(self, "Custom ISO Cancelled", message)
        else:
            QMessageBox.critical(self, "Custom ISO Error", message)

    def custom_worker_finished(self):

        self.custom_build_running = False

        self.customBuildButton.setEnabled(True)
        self.customBuildButton.setText("BUILD")

        self.customIsoBrowse.setEnabled(True)
        self.truwipeBuildBrowse.setEnabled(True)
        self.customOutputBrowse.setEnabled(True)

        self.customOsType.setEnabled(True)
        self.customOsVersion.setEnabled(True)
        self.aggressiveDebloatCheck.setEnabled(True)

        self.customCleanupButton.setEnabled(True)

        self.custom_worker = None

    def cleanup_custom_workspace(self):
        if self.custom_build_running:
            QMessageBox.warning(
                self, "Build Running",
                "Cancel and wait for the current build to finish before cleaning the workspace."
            )
            return
        if not self.custom_workspace:
            QMessageBox.information(
                self, "No Workspace",
                "There is no temporary Custom ISO workspace to clean."
            )
            return
        workspace = Path(self.custom_workspace)
        answer = QMessageBox.question(
            self,
            "Cleanup Workspace",
            "This will permanently delete the temporary extracted ISO and build files:\n\n"
            f"{workspace}\n\nThe generated custom ISO will not be deleted. Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            shutil.rmtree(workspace)
            self.custom_workspace = None
            self.customStatus.setText("Temporary build workspace cleaned.")
            self.statusBar().showMessage("Custom ISO workspace cleaned.")
        except Exception as exc:
            QMessageBox.critical(
                self, "Cleanup Failed",
                f"Could not remove the workspace:\n{exc}"
            )


    # -----------------------------------------------------------------
    # WINDOW PLACEMENT
    def center_on_screen(self):
        screen = self.screen() or QApplication.primaryScreen()
        geo = self.frameGeometry()
        geo.moveCenter(screen.availableGeometry().center())
        self.move(geo.topLeft())

    def showEvent(self, event):
        super().showEvent(event)
        if not self._centered:
            self._centered = True
            self.center_on_screen()
            QTimer.singleShot(0, self.center_on_screen)

    # -----------------------------------------------------------------
    # UI HELPERS
    def set_strip(self, status, text, value=None):
        bar = self.progressBar_burning
        bar.setProperty("status", status)
        bar.setFormat(text)
        if value is not None:
            bar.setValue(value)
        repolish(bar)

    def set_action_mode(self, cancel):
        b = self.pushButton_createISO
        b.setText(CANCEL_TEXT if cancel else CREATE_TEXT)
        b.setProperty("mode", "cancel" if cancel else "create")
        repolish(b)

    def on_action_clicked(self):
        if self.state == "writing":
            self.cancel_write()
        else:
            self.prepare_create()

    def on_progress(self, v):
        if self.cancelling:
            return
        if self.paused:
            self.progressBar_burning.setValue(v)
            return
        self.set_strip("active", WRITING_FORMAT, v)

    # -----------------------------------------------------------------
    # ISO / USB SELECTION
    def current_iso_size(self):
        t = self.lineEdit_isoPath.text().strip()
        if not t:
            return 0
        try:
            p = Path(t)
            return p.stat().st_size if p.is_file() else 0
        except OSError:
            return 0

    def browse_iso(self):
        if self.state == "writing":
            return

        p, _ = QFileDialog.getOpenFileName(
            self,
            "Select ISO",
            str(Path.home()),
            "ISO images (*.iso);;All files (*)"
        )

        if p:
            self.lineEdit_isoPath.setText(p)

    def on_iso_changed(self):
        if self.state == "writing":
            return
        self.refresh_usb()
        self.set_strip("idle", "Ready", 0)

    # -----------------------------------------------------------------
    # USB DETECTION
    def refresh_usb(self):
        if self.state == "writing":
            return

        combo = self.comboBox_pendrive
        previous = combo.currentData()
        iso_size = self.current_iso_size()

        items = [("Select a USB drive...", "", True)]

        try:
            for d in find_usb_disks():
                size = int(d.get("size") or 0)
                fits = size >= MIN_USB_BYTES and (
                    iso_size == 0 or iso_size <= size
                )

                label = f"{usb_name(d)} {format_size(size)}"
                if not fits:
                    label += " (too small)"

                items.append((label, d["path"], fits))

            if len(items) == 1:
                items.append(("No USB drives detected", "", False))

        except Exception:
            items = [
                ("Select a USB drive...", "", True),
                ("Could not detect USB drives", "", False)
            ]

        old = [
            (
                combo.itemText(i),
                combo.itemData(i),
                combo.model().item(i).isEnabled()
            )
            for i in range(combo.count())
        ]

        if old == items:
            return

        combo.blockSignals(True)
        combo.clear()

        for label, path, ok in items:
            combo.addItem(label, path)

        for i, (_, _, ok) in enumerate(items):
            combo.model().item(i).setEnabled(ok)

        idx = combo.findData(previous) if previous else 0

        if idx < 0 or not combo.model().item(idx).isEnabled():
            idx = 0

        combo.setCurrentIndex(idx)
        combo.blockSignals(False)

    # -----------------------------------------------------------------
    # CREATE / RETRY
    def prepare_create(self):
        if self.state == "writing":
            return

        iso_text = self.lineEdit_isoPath.text().strip()
        target = self.comboBox_pendrive.currentData()

        if not iso_text:
            self.alert("Select ISO", "Please select an ISO file.")
            return

        iso = Path(iso_text)

        if (
            not iso.is_file()
            or iso.suffix.lower() != ".iso"
            or not os.access(iso, os.R_OK)
            or iso.stat().st_size <= 0
        ):
            self.alert(
                "Invalid ISO",
                "Choose an existing, readable, non-empty .iso file."
            )
            return

        if not target:
            self.alert("Select USB", "Select a detected USB drive.")
            return

        try:
            d = find_device(target)
        except Exception as e:
            self.alert("Device Error", str(e), "error")
            return

        if (
            not d
            or d.get("type") != "disk"
            or str(d.get("tran") or "").lower() != "usb"
        ):
            self.alert(
                "Unsafe Target",
                "Target is not verified as a whole USB disk."
            )
            return

        size = iso.stat().st_size
        cap = int(d.get("size") or 0)

        if cap < MIN_USB_BYTES:
            self.alert("USB Too Small", "The USB drive must be at least 2GB.")
            return

        if cap <= 0 or size > cap:
            self.alert(
                "Not Enough Space",
                "The selected USB drive does not have enough space for this ISO."
            )
            return

        go = show_popup(
            self,
            "warning",
            "Confirm USB Erasure",
            "This will erase all data on the selected USB drive.",
            [("Cancel", "reject", False), ("Continue", "delete", True)],
            detail=(
                f"ISO: {iso}\n"
                f"Size: {format_gb(size)}\n"
                f"USB: {usb_name(d)} {format_size(cap)} ({target})"
            ),
            default=0,
            escape=False
        )

        if go:
            self.start_write(str(iso), target, identity(d))

    def start_write(self, iso, target, ident):
        self.last_operation = (iso, target, ident)
        self.state = "writing"
        self.cancelling = False
        self.paused = False

        self.set_strip("active", "Preparing…", 0)
        self.statusBar().showMessage("Preparing USB...")
        self.set_writing()
        self.timer.stop()

        self.worker = UsbWriterThread(iso, target, ident, self)
        self.worker.progress.connect(self.on_progress)
        self.worker.status.connect(self.statusBar().showMessage)
        self.worker.success.connect(self.write_success)
        self.worker.error.connect(self.write_error)
        self.worker.cancelled.connect(self.write_cancelled)
        self.worker.finished.connect(self.worker_finished)
        self.worker.start()

    def cancel_write(self):
        if self.state == "writing" and self.worker:
            self.cancelling = True
            self.pushButton_createISO.setEnabled(False)
            self.pushButton_createISO.setText("Cancelling…")
            self.set_strip("idle", "Cancelling… removing written data")
            self.statusBar().showMessage(
                "Cancelling and removing written data; please wait..."
            )
            self.worker.cancel()

    def alert(self, title, msg, kind="warning"):
        show_popup(self, kind, title, msg)

    def clear_form(self):
        self.lineEdit_isoPath.clear()
        self.comboBox_pendrive.setCurrentIndex(0)
        self.set_strip("idle", "Ready", 0)
        self.statusBar().showMessage("Ready.")

    def write_error(self, msg):
        self.state = "failed"
        self.set_idle()
        self.set_strip("fail", "Failed")
        self.statusBar().showMessage("Writing failed.")

        head, _, rest = msg.partition("\n\n")
        note = "The USB may contain incomplete data. Retry writes from byte zero."

        choice = show_popup(
            self,
            "error",
            "USB Creation Failed",
            head,
            [("Close", "reject", "close"), ("Retry", "retry", "retry")],
            detail=(rest + "\n\n" + note) if rest else note,
            default=1,
            escape="close"
        )

        if choice == "retry":
            self.retry_write()

        if self.state != "writing":
            self.clear_form()

    def write_cancelled(self, msg):
        self.state = "cancelled"
        self.set_idle()
        self.set_strip("idle", "Cancelled", 0)
        self.statusBar().showMessage("Cancelled.")
        self.alert("Writing Cancelled", msg)
        self.clear_form()

    def retry_write(self):
        if self.state == "writing" or not self.last_operation:
            return

        iso, target, expected = self.last_operation

        try:
            d = find_device(target)
        except Exception as e:
            self.alert("Retry Failed", str(e), "error")
            return

        if (
            not d
            or d.get("type") != "disk"
            or str(d.get("tran") or "").lower() != "usb"
            or identity(d) != expected
        ):
            self.alert(
                "USB Changed",
                "Original USB is missing or its identity changed. "
                "Select the correct drive and start again."
            )
            return

        if not Path(iso).is_file():
            self.alert("ISO Missing", "Original ISO is unavailable.")
            return

        go = show_popup(
            self,
            "warning",
            "Confirm Retry",
            f"Restart writing from byte zero to {target}? "
            "Existing USB data will be overwritten.",
            [("Cancel", "reject", False), ("Retry", "delete", True)],
            default=0,
            escape=False
        )

        if go:
            self.start_write(iso, target, expected)

    def write_success(self, msg):
        self.state = "success"
        op = self.last_operation
        self.last_operation = None

        self.set_strip("success", "Completed · 100%", 100)
        self.statusBar().showMessage("Bootable USB created.")

        iso, target, ident = op if op else ("", "", ("", "0", "", "", ""))

        try:
            written = Path(iso).stat().st_size
        except OSError:
            written = 0

        drive = (
            f"{usb_name({'model': ident[2]})} "
            f"{spaced_size(int(ident[1] or 0))}"
        )

        choice = show_popup(
            self,
            "success",
            "USB Drive Ready",
            "Your bootable USB was created successfully. "
            "You can now eject it and use it to boot your device.",
            [("Done", "reject", "done"), ("Eject Drive", "accept", "eject")],
            detail=(
                f"Image: {Path(iso).name}\n"
                f"Drive: {drive} ({target})\n"
                f"Written: {format_gb(written)}"
            ),
            default=1,
            escape="done"
        )

        if choice == "eject" and target:
            self.start_eject(target, drive)
        else:
            self.clear_form()

    def start_eject(self, target, label):
        self.state = "ejecting"
        self.timer.stop()
        self.set_ejecting()
        self.set_strip("active", "Ejecting…", 100)
        self.statusBar().showMessage(f"Ejecting {label}...")

        self.ejector = EjectThread(target, label, self)
        self.ejector.done.connect(self.eject_done)
        self.ejector.failed.connect(self.eject_failed)
        self.ejector.finished.connect(self.eject_finished)
        self.ejector.start()

    def eject_done(self, label):
        self.state = "idle"
        self.set_idle()
        self.clear_form()
        show_toast(self, label, "ejected successfully")

    def eject_failed(self, msg):
        self.state = "idle"
        self.set_idle()
        self.alert("Eject Failed", msg, "error")
        self.clear_form()

    def eject_finished(self):
        self.ejector = None
        self.timer.start(3000)
        self.refresh_usb()

    def worker_finished(self):
        if self.state == "writing":
            self.state = "failed"
            self.set_idle()
            self.set_strip("fail", "Failed")
            self.alert(
                "USB Creation Failed",
                "Writer stopped without reporting success.",
                "error"
            )
            self.clear_form()
        elif self.state != "ejecting":
            self.set_idle()

        if self.state != "ejecting":
            self.timer.start(3000)
            self.refresh_usb()

        self.worker = None

    # -----------------------------------------------------------------
    # WIDGET STATE
    def set_ejecting(self):
        self.pushButton_createISO.setEnabled(False)
        self.pushButton_browseISO.setEnabled(False)
        self.comboBox_pendrive.setEnabled(False)

    def set_idle(self):
        self.set_action_mode(False)
        self.pushButton_createISO.setEnabled(True)
        self.pushButton_browseISO.setEnabled(True)
        self.comboBox_pendrive.setEnabled(True)

    def set_writing(self):
        self.set_action_mode(True)
        self.pushButton_createISO.setEnabled(True)
        self.pushButton_browseISO.setEnabled(False)
        self.comboBox_pendrive.setEnabled(False)

    def changeEvent(self, event):
        if (
            event.type() == QEvent.Type.WindowStateChange
            and (
                self.windowState()
                & (
                    Qt.WindowState.WindowMaximized
                    | Qt.WindowState.WindowFullScreen
                )
            )
        ):
            QTimer.singleShot(0, self.showNormal)

        super().changeEvent(event)

    def pause_write(self):
        if self.paused or not self.worker:
            return

        self.paused = True
        self.worker.pause()
        self.set_strip("idle", "Paused")
        self.statusBar().showMessage("Writing paused.")

        choice = show_popup(
            self,
            "warning",
            "USB Write Paused",
            "Your USB drive is only partly written. Resume to pick up where it left off.",
            [
                ("Stop Erase", "delete", "cancel"),
                ("Resume Writing", "accept", "resume")
            ],
            detail=(
                "Stopping now will erase what's been written so far. "
                "You'll need to start over to use this drive."
            ),
            default=1,
            escape="resume"
        )

        self.paused = False

        if choice == "cancel":
            self.cancel_write()
        else:
            if self.worker:
                self.worker.resume()

            self.set_strip("active", WRITING_FORMAT)
            self.statusBar().showMessage("Writing ISO to USB...")

    def closeEvent(self, event):
        if popup_is_open():
            event.ignore()
            return

        if self.ejector and self.ejector.isRunning():
            self.statusBar().showMessage(
                "Ejecting the USB drive; please wait..."
            )
            event.ignore()
            return

        if not (self.worker and self.worker.isRunning()):
            event.accept()
            return

        event.ignore()

        if self.cancelling:
            self.statusBar().showMessage(
                "Cancelling in progress; please wait..."
            )
        elif self.state == "writing":
            self.pause_write()


if __name__=="__main__":
    print(f"TruWipe ISO Bootable Creator {APP_VERSION} - running {Path(__file__).resolve()}")
    prefer_x11_for_positioning()
    app=QApplication(sys.argv)
    install_app_identity(app,Path(__file__).resolve())      # one app, with the logo as icon
    print(f"[app] Qt platform: {app.platformName()}  (xcb = X11 mode, wayland = Wayland)")
    window=IsoBootableWindow()
    window.center_on_screen()          # position BEFORE showing: X11 then receives it as the initial position
    window.show(); sys.exit(app.exec())
