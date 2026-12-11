# =====================================================================================
# FRONTEND  -  iso_bootable_frontend_updated.py   (window, styles, logo, footer version)
# Keep this file in the SAME folder as iso_bootable_backend_updated.py. Run the BACKEND file.
# =====================================================================================
# UI for ISO Bootable Creator (PyQt6).
# Same widget names / structure as the original generated file; styling follows DESIGN.md.
#
# Logo: put "truwipe_logo.png" (or .svg) beside this file and it is shown in front of the
# "TruWipe" name. Without a logo file only the name is shown (no placeholder badge).

import base64
import html as _html
import re
import tempfile
from pathlib import Path

from PyQt6 import QtCore, QtGui, QtWidgets

APP_VERSION = "1.0.0"
# Set True if your desktop still shows a working Maximize button. The window is then created as a
# dialog-type window, which GNOME/KDE show without Maximize (Minimize may disappear on GNOME).
HARD_NO_MAXIMIZE = False

BASE_DIR = Path(__file__).resolve().parent
LOGO_CANDIDATES = ("truwipe_logo.png", "truwipe_logo.svg", "truwipe_logo.html", "logo.png", "logo.svg", "logo.html")
LOGO_HEIGHT = 56
# Your logo file. Leave None to auto-detect: truwipe_logo.* / logo.* / any *.html beside this script.
# Or set it yourself, e.g. LOGO_FILE = "/home/mladdha/Desktop/iso/truwipe.html"
LOGO_FILE = None
# The TruWipe name is drawn as text only when no logo is found. Set True to show it next to the logo too.
SHOW_NAME_WITH_LOGO = False

# NOTE: labels get colour/size from their own #id rules only. A generic "QFrame#x QLabel" rule
# would out-rank them in Qt's specificity and silently override the fonts.
STYLESHEET = """
/* ===== shell ===== */
QWidget#centralwidget { background-color: #F9FAFB; }
QFrame#headerFrame, QFrame#mainFrame {
    background-color: #FFFFFF; border: 1.5px solid #D1D5DB; border-radius: 14px;
}
QFrame#headerFrame QLabel, QFrame#mainFrame QLabel { background: transparent; border: none; }

/* ===== header ===== */
QLabel#label_brand { font-size: 34px; font-weight: 800; }
QLabel#label_title { font-size: 24px; font-weight: 700; color: #111827; }

/* ===== text ===== */
QLabel#label_pageTitle, QLabel#label_customTitle { font-size: 24px; font-weight: 700; color: #111827; }
QLabel#label_description, QLabel#label_customDescription { font-size: 15px; color: #4B5563; }
QLabel#label_usbCaption, QLabel#label_isoCaption, QLabel#label_progressCaption {
    font-size: 14px; font-weight: 600; color: #374151;
}

QStatusBar#statusbar { background-color: #979797; color: #FFFFFF; border-top: 1px solid #E5E7EB; font-size: 13px; }
QStatusBar#statusbar::item { border: none; }
QStatusBar#statusbar QLabel { background: transparent; color: #FFFFFF; font-size: 13px; }

/* ===== page buttons (pills); checked = current page ===== */
QPushButton#pushButton_customISO, QPushButton#pushButton_iso {
    background: transparent; color: #6B7280; border: 1px solid #E5E7EB;
    border-radius: 19px; padding: 0px 18px; font-size: 15px; font-weight: 500;
}
QPushButton#pushButton_customISO:hover, QPushButton#pushButton_iso:hover { background-color: #F3F4F6; color: #374151; }
QPushButton#pushButton_customISO:checked, QPushButton#pushButton_iso:checked {
    background-color: #2563EB; color: #FFFFFF; border-color: #2563EB; font-weight: 600;
}

/* ===== buttons ===== */
QPushButton#pushButton_createISO {
    background-color: #3B82F6; color: #FFFFFF; border: none;
    border-radius: 8px; padding: 0px 20px; font-size: 15px; font-weight: 600;
}
QPushButton#pushButton_createISO:hover    { background-color: #2563EB; }
QPushButton#pushButton_createISO:pressed  { background-color: #1D4ED8; }
QPushButton#pushButton_createISO:disabled { background-color: #D1D5DB; color: #9CA3AF; }
QPushButton#pushButton_createISO[mode="cancel"] {
    background-color: #FEE2E2; color: #991B1B; border: 1px solid #FECACA;
}
QPushButton#pushButton_createISO[mode="cancel"]:hover    { background-color: #FECACA; border-color: #FCA5A5; }
QPushButton#pushButton_createISO[mode="cancel"]:pressed  { background-color: #FCA5A5; }
QPushButton#pushButton_createISO[mode="cancel"]:disabled { background-color: #F3F4F6; color: #9CA3AF; border: 1px solid #E5E7EB; }

QPushButton#pushButton_browseISO {
    background-color: #FFFFFF; color: #374151; border: 1.5px solid #D1D5DB;
    border-radius: 8px; padding: 0px 18px; font-size: 15px; font-weight: 600;
}
QPushButton#pushButton_browseISO:hover    { background-color: #F9FAFB; border-color: #9CA3AF; }
QPushButton#pushButton_browseISO:pressed  { background-color: #F3F4F6; }
QPushButton#pushButton_browseISO:disabled { background-color: #F3F4F6; color: #9CA3AF; }

/* ===== inputs ===== */
QLineEdit#lineEdit_isoPath {
    background: #F9FAFB; border: 1px solid #E5E7EB; border-radius: 8px;
    padding: 0px 12px; font-size: 15px; color: #111827;
}
QLineEdit#lineEdit_isoPath:focus    { border-color: #2563EB; background: #FFFFFF; }
QLineEdit#lineEdit_isoPath:disabled { background: #F3F4F6; color: #9CA3AF; }

QComboBox#comboBox_pendrive {
    background: #F9FAFB; border: 1px solid #E5E7EB; border-radius: 8px;
    padding: 0px 30px 0px 12px; font-size: 15px; color: #111827;
}
QComboBox#comboBox_pendrive:hover    { border-color: #9CA3AF; }
QComboBox#comboBox_pendrive:focus    { border-color: #2563EB; background: #FFFFFF; }
QComboBox#comboBox_pendrive:on       { border-color: #2563EB; background: #FFFFFF; }
QComboBox#comboBox_pendrive:disabled { background: #F3F4F6; color: #9CA3AF; }
QComboBox#comboBox_pendrive { combobox-popup: 0; }          /* list opens below the box; maxVisibleItems applies */
QComboBox#comboBox_pendrive::drop-down { border: none; width: 30px; }
QComboBox#comboBox_pendrive::down-arrow { image: url(@CHEVRON@); width: 12px; height: 8px; }
QComboBox#comboBox_pendrive QAbstractItemView {
    background: #FFFFFF; border: 1px solid #E5E7EB; border-radius: 8px; padding: 4px;
    color: #111827; font-size: 15px; outline: 0px;
    selection-background-color: #EFF6FF; selection-color: #111827;
}
QComboBox#comboBox_pendrive QAbstractItemView::item { min-height: 34px; padding: 0px 8px; border-radius: 6px; }
QComboBox#comboBox_pendrive QAbstractItemView::item:hover    { background-color: #F3F4F6; }
QComboBox#comboBox_pendrive QAbstractItemView::item:selected { background-color: #EFF6FF; color: #111827; }
QComboBox#comboBox_pendrive QAbstractItemView::item:disabled { color: #9CA3AF; background: transparent; }

QComboBox#comboBox_pendrive QAbstractItemView QScrollBar:vertical { background: transparent; width: 8px; margin: 2px 0px 2px 0px; }
QComboBox#comboBox_pendrive QAbstractItemView QScrollBar::handle:vertical { background: #D1D5DB; border-radius: 4px; min-height: 24px; }
QComboBox#comboBox_pendrive QAbstractItemView QScrollBar::handle:vertical:hover { background: #9CA3AF; }
QComboBox#comboBox_pendrive QAbstractItemView QScrollBar::add-line:vertical,
QComboBox#comboBox_pendrive QAbstractItemView QScrollBar::sub-line:vertical { height: 0px; }
QComboBox#comboBox_pendrive QAbstractItemView QScrollBar::add-page:vertical,
QComboBox#comboBox_pendrive QAbstractItemView QScrollBar::sub-page:vertical { background: none; }

/* ===== progress (design "status strip") ===== */
QProgressBar#progressBar_burning { border: none; border-radius: 8px; font-size: 13px; font-weight: 600; text-align: center; }
QProgressBar#progressBar_burning::chunk { border-radius: 8px; }
QProgressBar#progressBar_burning[status="idle"]           { background: #FEF3C7; color: #92400E; }
QProgressBar#progressBar_burning[status="idle"]::chunk    { background: #F59E0B; }
QProgressBar#progressBar_burning[status="active"]         { background: #DBEAFE; color: #274ABE; }
QProgressBar#progressBar_burning[status="active"]::chunk  { background: #D5D9E6; }
QProgressBar#progressBar_burning[status="success"]        { background: #16A34A; color: #FFFFFF; }
QProgressBar#progressBar_burning[status="success"]::chunk { background: #16A34A; }
QProgressBar#progressBar_burning[status="fail"]           { background: #DC2626; color: #FFFFFF; }
QProgressBar#progressBar_burning[status="fail"]::chunk    { background: #DC2626; }

/* ===== popup (DESIGN.md "Standard popup") ===== */
QWidget#PopupRoot { background: transparent; }
QWidget#PopupRoot QFrame#PopupContainer { background-color: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 16px; }
QWidget#PopupRoot QLabel#PopupTitle   { color: #111827; font-size: 20px; font-weight: 700; background: transparent; }
QWidget#PopupRoot QLabel#PopupMessage { color: #4B5563; font-size: 15px; background: transparent; }
QWidget#PopupRoot QLabel#PopupDetail {
    color: #374151; font-size: 13px; background-color: #F9FAFB; border: 1px solid #E5E7EB;
    border-radius: 8px; padding: 10px 12px;
}
QWidget#PopupRoot QFrame#PopupDivider { background-color: #E5E7EB; border: none; }
QWidget#PopupRoot QPushButton { border-radius: 8px; padding: 0px 20px; min-width: 120px; font-size: 16px; font-weight: 600; outline: none; }
QWidget#PopupRoot QPushButton[role="accept"], QWidget#PopupRoot QPushButton[role="retry"] { background-color: #2563EB; color: #FFFFFF; border: none; }
QWidget#PopupRoot QPushButton[role="accept"]:hover, QWidget#PopupRoot QPushButton[role="retry"]:hover { background-color: #1D4ED8; }
QWidget#PopupRoot QPushButton[role="accept"]:pressed, QWidget#PopupRoot QPushButton[role="retry"]:pressed { background-color: #1E40AF; }
QWidget#PopupRoot QPushButton[role="reject"] { background-color: #FFFFFF; color: #374151; border: 1.5px solid #D1D5DB; }
QWidget#PopupRoot QPushButton[role="reject"]:hover   { background-color: #F9FAFB; border-color: #9CA3AF; }
QWidget#PopupRoot QPushButton[role="reject"]:pressed { background-color: #F3F4F6; }
QWidget#PopupRoot QPushButton[role="delete"] { background-color: #DC2626; color: #FFFFFF; border: none; }
QWidget#PopupRoot QPushButton[role="delete"]:hover   { background-color: #B91C1C; }
QWidget#PopupRoot QPushButton[role="delete"]:pressed { background-color: #991B1B; }
QWidget#PopupRoot QPushButton[role="outline"] { background-color: #FFFFFF; color: #2563EB; border: 1.5px solid #2563EB; }
QWidget#PopupRoot QPushButton[role="outline"]:hover { background-color: #EFF6FF; }

/* ===== toast (green success alert) ===== */
QFrame#Toast { background-color: #16A34A; border: none; border-radius: 12px; }
QFrame#Toast QLabel { background: transparent; color: #FFFFFF; }
QFrame#Toast QLabel#ToastTitle { font-size: 15px; font-weight: 700; }
QFrame#Toast QLabel#ToastMessage { font-size: 14px; font-weight: 500; }
QFrame#Toast QPushButton#ToastClose {
    background: transparent; color: #FFFFFF; border: none; border-radius: 14px;
    min-width: 28px; max-width: 28px; min-height: 28px; max-height: 28px; font-size: 15px; font-weight: 700;
}
QFrame#Toast QPushButton#ToastClose:hover { background-color: rgba(255,255,255,0.22); }
QFrame#Toast QPushButton#ToastClose:pressed { background-color: rgba(255,255,255,0.36); }

/* ===== dialogs / tooltip ===== */
QMessageBox { background-color: #FFFFFF; }
QMessageBox QLabel { color: #374151; background: transparent; font-size: 14px; }
QMessageBox QPushButton {
    background-color: #FFFFFF; color: #374151; border: 1.5px solid #D1D5DB; border-radius: 8px;
    padding: 0px 18px; min-width: 90px; min-height: 34px; font-size: 14px; font-weight: 600;
}
QMessageBox QPushButton:hover   { background-color: #F9FAFB; border-color: #9CA3AF; }
QMessageBox QPushButton:pressed { background-color: #F3F4F6; }
QMessageBox QPushButton:default { background-color: #2563EB; color: #FFFFFF; border: none; }
QMessageBox QPushButton:default:hover { background-color: #1D4ED8; }
QToolTip {
    background-color: #FFFFFF; color: #111827; border: 1px solid #E5E7EB;
    border-radius: 6px; padding: 5px 10px; font-size: 13px; font-weight: 500;
}


/* ===== Custom ISO page controls ===== */

QWidget#customIsoPanel {
    background: transparent;
    border: none;
}

/* Labels */
QLabel#customFieldLabel {
    background: transparent;
    color: #374151;
    font-size: 14px;
    font-weight: 600;
}

QLabel#customOsLabel {
    background: transparent;
    color: #111827;
    font-size: 15px;
    font-weight: 500;
}

QLabel#customStatus {
    background: transparent;
    color: #4B5563;
    font-size: 14px;
}

/* Input fields */
QLineEdit#customIsoPath,
QLineEdit#truwipeBuildPath,
QLineEdit#customOutputPath {
    background: #F9FAFB;
    border: 1px solid #E5E7EB;
    border-radius: 8px;
    padding: 0px 12px;
    font-size: 15px;
    color: #111827;
}

QLineEdit#customIsoPath:focus,
QLineEdit#truwipeBuildPath:focus,
QLineEdit#customOutputPath:focus {
    border-color: #2563EB;
    background: #FFFFFF;
}

/* Browse buttons */
QPushButton#customIsoBrowse,
QPushButton#truwipeBuildBrowse,
QPushButton#customOutputBrowse {
    background-color: #FFFFFF;
    color: #374151;
    border: 1.5px solid #D1D5DB;
    border-radius: 8px;
    padding: 0px 18px;
    font-size: 15px;
    font-weight: 600;
}

QPushButton#customIsoBrowse:hover,
QPushButton#truwipeBuildBrowse:hover,
QPushButton#customOutputBrowse:hover {
    background-color: #F9FAFB;
    border-color: #9CA3AF;
}

QPushButton#customIsoBrowse:pressed,
QPushButton#truwipeBuildBrowse:pressed,
QPushButton#customOutputBrowse:pressed {
    background-color: #F3F4F6;
}

/* Progress bar */
QProgressBar#customProgress {
    background-color: #DBEAFE;
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    font-size: 13px;
    font-weight: 600;
    text-align: center;
}

QProgressBar#customProgress::chunk {
    background-color: #2563EB;
    border-radius: 8px;
}

/* Build button */
QPushButton#customBuildButton {
    background-color: #3B82F6;
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    padding: 0px 20px;
    font-size: 15px;
    font-weight: 600;
}

QPushButton#customBuildButton:hover {
    background-color: #2563EB;
}

QPushButton#customBuildButton:pressed {
    background-color: #1D4ED8;
}

QPushButton#customBuildButton:disabled {
    background-color: #D1D5DB;
    color: #9CA3AF;
}


/* ===== Custom ISO Form ===== */

QWidget#customIsoPanel {
    background: transparent;
    border: none;
}

QLabel#customFieldLabel {
    background: transparent;
    color: #374151;
    font-size: 15px;
    font-weight: 600;
}

/* Type dropdown */

QComboBox#customOsType {
    background: #F9FAFB;
    border: 1px solid #E5E7EB;
    border-radius: 8px;
    padding: 0px 12px;
    color: #111827;
    font-size: 15px;
}

QComboBox#customOsType:focus {
    border-color: #2563EB;
    background: #FFFFFF;
}

/* Version and path fields */

QLineEdit#customOsVersion,
QLineEdit#truwipeBuildPath,
QLineEdit#customIsoPath {
    background: #F9FAFB;
    border: 1px solid #E5E7EB;
    border-radius: 8px;
    padding: 0px 12px;
    color: #111827;
    font-size: 15px;
}

QLineEdit#customOsVersion:focus {
    border-color: #2563EB;
    background: #FFFFFF;
}

/* Browse buttons */

QPushButton#truwipeBuildBrowse,
QPushButton#customIsoBrowse {
    background: #FFFFFF;
    color: #374151;
    border: 1.5px solid #D1D5DB;
    border-radius: 8px;
    padding: 0px 18px;
    font-size: 15px;
    font-weight: 600;
}

QPushButton#truwipeBuildBrowse:hover,
QPushButton#customIsoBrowse:hover {
    background: #F9FAFB;
    border-color: #9CA3AF;
}

/* Unmount and Cleanup */

QPushButton#customUnmountButton,
QPushButton#customCleanupButton {
    background: #FFFFFF;
    color: #2563EB;
    border: 1.5px solid #2563EB;
    border-radius: 10px;
    padding: 8px 18px;
    font-size: 15px;
    font-weight: 600;
}

QPushButton#customUnmountButton:hover,
QPushButton#customCleanupButton:hover {
    background: #EFF6FF;
}

/* Progress */

QProgressBar#customProgress {
    background: #DBEAFE;
    color: #274ABE;
    border: none;
    border-radius: 8px;
    min-height: 22px;
    font-size: 13px;
    font-weight: 600;
    text-align: center;
}

QProgressBar#customProgress::chunk {
    background: #2563EB;
    border-radius: 8px;
}

/* Build button */

QPushButton#customBuildButton {
    background: #2563EB;
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    min-height: 38px;
    font-size: 16px;
    font-weight: 700;
}

QPushButton#customBuildButton:hover {
    background: #1D4ED8;
}

QPushButton#customBuildButton:pressed {
    background: #1E40AF;
}


# new 
/* Save Custom ISO Location */
QLabel#customOutputLabel {
    background: transparent;
    color: #374151;
    font-size: 15px;
    font-weight: 600;
}

QLineEdit#customOutputPath {
    background: #F9FAFB;
    border: 1px solid #E5E7EB;
    border-radius: 8px;
    padding: 0px 12px;
    color: #111827;
    font-size: 15px;
}

QLineEdit#customOutputPath:focus {
    border-color: #2563EB;
    background: #FFFFFF;
}

QPushButton#customOutputBrowse {
    background: #FFFFFF;
    color: #374151;
    border: 1.5px solid #D1D5DB;
    border-radius: 8px;
    padding: 0px 18px;
    font-size: 15px;
    font-weight: 600;
}

QPushButton#customOutputBrowse:hover {
    background: #F9FAFB;
    border-color: #9CA3AF;
}

QPushButton#customOutputBrowse:pressed {
    background: #F3F4F6;
}

"""


def _chevron_url() -> str:
    """Draw the combo chevron once; return a QSS-safe path."""
    path = Path(tempfile.gettempdir()) / "truwipe_chevron_down.png"
    pm = QtGui.QPixmap(12, 8)
    pm.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    pen = QtGui.QPen(QtGui.QColor("#6B7280"), 1.8)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.drawPolyline([QtCore.QPointF(1.5, 1.8), QtCore.QPointF(6, 6.2), QtCore.QPointF(10.5, 1.8)])
    p.end()
    pm.save(str(path), "PNG")
    return path.as_posix()


_IMG_REF = re.compile(r"""(?:\b(?:src|data|href)\s*=\s*|url\(\s*)["']?([^"'\s)>]+\.(?:png|jpe?g|gif|webp|svg))["']?""", re.I)


def _resolve_css_vars(text, css):
    """Replace var(--name) with the value defined in the page CSS (QtSvg does not understand CSS variables).
    The FIRST (light) definition wins; @media blocks (dark mode) are ignored, so a dark-mode override
    can no longer turn the logo white / invisible on the white header."""
    plain = re.sub(r"@media[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css, flags=re.S)
    values = {}
    for name, val in re.findall(r"(--[\w-]+)\s*:\s*([^;}{]+?)\s*(?=[;}])", plain + " " + text):
        values.setdefault(name, val)
    def sub(m): return values.get(m.group(1), (m.group(2) or "").strip())
    for _ in range(3):
        text = re.sub(r"var\(\s*(--[\w-]+)\s*(?:,\s*([^)]*))?\)", sub, text)
    return text


def _logo_from_html(path):
    """Find the logo inside an .html file. Understands an inline <svg> (largest one, with the page's <style> rules
    and CSS variables applied), base64 images, image files next to the html (<img>, <object>, CSS url()), and, as
    a last resort, styled HTML text. Returns (kind, data) or None."""
    try: text = Path(path).read_text(encoding="utf-8", errors="ignore")
    except OSError: return None
    css = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", text, re.S | re.I))
    svgs = re.findall(r"<svg\b.*?</svg>", text, re.S | re.I)
    if svgs:
        svg = max(svgs, key=len)                                    # the logo, not a tiny icon
        if "xmlns" not in svg[:400]: svg = svg.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"', 1)
        css = _resolve_css_vars(css, css)
        if css.strip():                                             # keep class-based colours working
            svg = re.sub(r"(<svg\b[^>]*>)", lambda m: m.group(1) + "<style>" + css + "</style>", svg, count=1)
        svg = _resolve_css_vars(svg, css)
        return ("svg", svg.encode("utf-8"))
    m = re.search(r"data:image/([a-z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)", text, re.I)
    if m:
        try: raw = base64.b64decode(re.sub(r"\s+", "", m.group(2)))
        except ValueError: raw = None
        if raw: return ("svg" if m.group(1).lower().startswith("svg") else "raster", raw)
    for ref in _IMG_REF.findall(text):
        if ref.lower().startswith(("http:", "https:", "data:", "//")): continue
        f = (Path(path).parent / ref).resolve()
        if f.is_file(): return _logo_from_file(f)
    if "<" in text:
        return ("richtext", text)           # styled HTML text (no image inside): rendered with Qt rich text
    return None


def _logo_from_file(path):
    path = Path(path)
    if path.suffix.lower() in (".html", ".htm"): return _logo_from_html(path)
    if path.suffix.lower() == ".svg": return ("svg", path.read_bytes())
    return ("raster", path.read_bytes())


_LOGO_SOURCE = None
_LOGO_NOTE = ""


def _note(text):
    global _LOGO_NOTE
    _LOGO_NOTE = text




def _find_logo():
    global _LOGO_SOURCE, _LOGO_NOTE
    if LOGO_FILE:
        found = _logo_from_file(LOGO_FILE) if Path(LOGO_FILE).is_file() else None
        if found: _LOGO_SOURCE = (Path(LOGO_FILE).name, found[0])
        return found
    names = [BASE_DIR / n for n in LOGO_CANDIDATES]
    htmls = sorted(BASE_DIR.glob("*.html")) + sorted(BASE_DIR.glob("*.htm"))
    htmls.sort(key=lambda p: ("logo" not in p.name.lower() and "truwipe" not in p.name.lower(), p.name))
    for f in names + htmls:
        if f.is_file():
            try: found = _logo_from_file(f)
            except OSError: found = None
            looks_like_logo = any(k in f.name.lower() for k in ("logo", "truwipe"))
            if found and found[0] == "richtext" and not looks_like_logo:
                found = None                # plain-text html not named like a logo: ignore it (stray html files)
            if found:
                _LOGO_SOURCE = (f.name, found[0])
                return found
            _LOGO_NOTE = f"{f.name} was found but no logo (svg / image / styled text) could be extracted from it"
    if not _LOGO_NOTE: _LOGO_NOTE = f"no truwipe_logo.* / logo.* / *.html file in {BASE_DIR}"
    return None


_QTSVG_HINT = "PyQt6.QtSvg is not installed. Install it with:  sudo apt install python3-pyqt6.qtsvg   (then start the app again)"


def _svg_via_image_plugin(data, height):
    """QtSvg python module missing: try Qt's built-in SVG image plugin instead."""
    buf = QtCore.QBuffer(QtCore.QByteArray(data))
    buf.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
    reader = QtGui.QImageReader(buf, b"svg")
    if not reader.canRead():
        _note(_QTSVG_HINT)
        return None
    size = reader.size()
    aspect = size.width() / size.height() if size.isValid() and size.height() > 0 else 1.0
    reader.setScaledSize(QtCore.QSize(max(1, int(height * 2 * aspect)), height * 2))
    img = reader.read()
    if img.isNull():
        _note(_QTSVG_HINT)
        return None
    return QtGui.QPixmap.fromImage(img).scaled(int(height * aspect), height, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                                               QtCore.Qt.TransformationMode.SmoothTransformation)


def _logo_pixmap(height):
    """Logo scaled to `height`, or None when no logo is found."""
    found = _find_logo()
    if not found: return None
    kind, data = found
    if kind == "svg":
        try: from PyQt6.QtSvg import QSvgRenderer
        except ImportError: return _svg_via_image_plugin(data, height)
        r = QSvgRenderer(QtCore.QByteArray(data))
        if not r.isValid():
            _note("the svg inside the file is not valid for Qt")
            return None
        sz = r.defaultSize()
        if sz.isEmpty():                                    # no width/height on the svg: use its viewBox proportions
            vb = r.viewBoxF()
            sz = (QtCore.QSize(int(vb.width()), int(vb.height()))
                  if vb.width() > 0 and vb.height() > 0 else QtCore.QSize(height, height))
        w = max(1, int(height * sz.width() / sz.height()))
        pm = QtGui.QPixmap(w * 2, height * 2)           # drawn at 2x, then scaled down: sharp on HiDPI
        pm.fill(QtCore.Qt.GlobalColor.transparent)
        p = QtGui.QPainter(pm); p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing); r.render(p); p.end()
        # max 260 px wide (same cap as raster logos) so a wide logo can never push the header buttons out
        return pm.scaled(260, height, QtCore.Qt.AspectRatioMode.KeepAspectRatio, QtCore.Qt.TransformationMode.SmoothTransformation)
    if kind == "richtext":
        doc = QtGui.QTextDocument()
        doc.setDocumentMargin(0)
        doc.setHtml(data)
        doc.setTextWidth(1000)
        w = doc.idealWidth(); doc.setTextWidth(w)
        h = doc.size().height()
        if w < 8 or h < 8 or h > 1500:                      # empty, or a whole web page rather than a logo
            _note(f"the html has no svg/image and rendered as text it is {int(w)}x{int(h)} px (not logo-like)")
            return None
        k = 3                                               # drawn 3x, then scaled down: sharp edges
        big = QtGui.QPixmap(int(w * k) + 1, int(h * k) + 1)
        big.fill(QtCore.Qt.GlobalColor.transparent)
        pp = QtGui.QPainter(big); pp.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing); pp.scale(k, k)
        doc.drawContents(pp); pp.end()
        return big.scaled(260, height, QtCore.Qt.AspectRatioMode.KeepAspectRatio, QtCore.Qt.TransformationMode.SmoothTransformation)
    pm = QtGui.QPixmap()
    if not pm.loadFromData(data) or pm.isNull():
        _note("the image inside the file could not be decoded by Qt")
        return None
    return pm.scaled(260, height, QtCore.Qt.AspectRatioMode.KeepAspectRatio, QtCore.Qt.TransformationMode.SmoothTransformation)


# Safety net: any unexpected error while reading/rendering the logo must never stop the app from starting.
_logo_pixmap_raw = _logo_pixmap

# The page background is white, so any white / near-white part of the logo (e.g. the "Tru" text, which is
# white in the original logo file) is drawn black instead. Set to False to keep the logo colours untouched.
DARKEN_WHITE_LOGO_PARTS = True
LOGO_DARK_RGB = (0, 0, 0)


def _darken_white_parts(pm):
    """Turn white / near-white logo pixels black (alpha kept, so edges stay smooth).
    Skipped when the logo has its own opaque white background, otherwise that would become a black box."""
    img = pm.toImage().convertToFormat(QtGui.QImage.Format.Format_ARGB32)
    w, h = img.width(), img.height()
    if w == 0 or h == 0:
        return pm
    c = img.pixelColor(0, 0)
    if c.alpha() > 200 and min(c.red(), c.green(), c.blue()) >= 225:
        return pm
    ptr = img.bits()
    ptr.setsize(img.sizeInBytes())
    buf = memoryview(ptr).cast("B")
    stride = img.bytesPerLine()
    dr, dg, db = LOGO_DARK_RGB[0], LOGO_DARK_RGB[1], LOGO_DARK_RGB[2]
    for y in range(h):
        row = y * stride
        for x in range(row, row + w * 4, 4):          # little-endian ARGB32 bytes: B, G, R, A
            if buf[x + 3] and buf[x] >= 225 and buf[x + 1] >= 225 and buf[x + 2] >= 225:
                buf[x] = db; buf[x + 1] = dg; buf[x + 2] = dr
    return QtGui.QPixmap.fromImage(img)


def _logo_pixmap(height):
    try:
        pm = _logo_pixmap_raw(height)
        if pm is not None and DARKEN_WHITE_LOGO_PARTS:
            pm = _darken_white_parts(pm)
        return pm
    except Exception as e:
        _note(f"logo rendering failed: {e!r}")
        return None


_KEY_LINE = re.compile(r"^([A-Z][\w ]{0,19}?):\s+(.*)$")      # "Image: value", "Drive: value" ...


def _detail_html(text):
    """Detail box text as rich text: in 'Key: value' lines the key is bold and dark, the value stays normal."""
    zw = "\u200b"                                            # zero-width space after '/' lets long paths wrap
    rows = []
    for line in text.split("\n"):
        m = _KEY_LINE.match(line)
        if m and len(m.group(1).split()) <= 2:
            rows.append('<span style="color:#111827; font-weight:700;">' + _html.escape(m.group(1)) + ":</span> "
                        + _html.escape(m.group(2)).replace("/", "/" + zw))
        else:
            rows.append(_html.escape(line).replace("/", "/" + zw))
    return "<br>".join(rows)


POPUP_WIDTH = 420          # DESIGN.md: standard popup card width 420
_POPUP_COLORS = {"success": "#16A34A", "warning": "#F59E0B", "error": "#DC2626", "confirm": "#2563EB"}


def _popup_icon(kind, size=60):
    """Round status icon: success (check), warning (!), error (x), confirm (?)."""
    pm = QtGui.QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.setBrush(QtGui.QColor(_POPUP_COLORS.get(kind, "#2563EB")))
    p.drawEllipse(0, 0, size, size)
    pen = QtGui.QPen(QtGui.QColor("#FFFFFF"), size * 0.08)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    P = QtCore.QPointF
    if kind == "success":
        p.drawPolyline([P(size*.29, size*.52), P(size*.44, size*.67), P(size*.72, size*.36)])
    elif kind == "error":
        p.drawLine(P(size*.35, size*.35), P(size*.65, size*.65)); p.drawLine(P(size*.65, size*.35), P(size*.35, size*.65))
    elif kind == "warning":
        p.drawLine(P(size*.5, size*.26), P(size*.5, size*.56))
        p.setPen(QtCore.Qt.PenStyle.NoPen); p.setBrush(QtGui.QColor("#FFFFFF")); p.drawEllipse(P(size*.5, size*.72), size*.05, size*.05)
    else:
        f = p.font(); f.setBold(True); f.setPixelSize(int(size * .56)); p.setFont(f)
        p.drawText(QtCore.QRectF(0, 0, size, size), QtCore.Qt.AlignmentFlag.AlignCenter, "?")
    p.end()
    return pm


class PopupOverlay(QtWidgets.QWidget):
    """Modal popup drawn INSIDE the main window (DESIGN.md "Standard popup" + modal scrim rgba(0,0,0,.45)).
    It is not a second window, so the desktop sees one app, and everything behind it is blocked:
    mouse and keyboard input aimed at any other widget is swallowed while it is open."""
    open_count = 0

    def __init__(self, parent, kind, title, message, buttons, detail=None, default=0, escape=None):
        super().__init__(parent)
        self.setObjectName("PopupRoot")
        self.setGeometry(parent.rect())                       # covers the whole window, footer included
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.result_value = escape
        self._escape = escape
        self._default = default
        self._buttons = []
        self._loop = QtCore.QEventLoop(self)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QtWidgets.QFrame(self)
        card.setObjectName("PopupContainer")
        card.setFixedWidth(POPUP_WIDTH)
        shadow = QtWidgets.QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(38); shadow.setOffset(0, 8); shadow.setColor(QtGui.QColor(15, 23, 42, 110))
        card.setGraphicsEffect(shadow)
        outer.addStretch(1)
        outer.addWidget(card, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(1)

        lay = QtWidgets.QVBoxLayout(card)
        lay.setContentsMargins(28, 28, 28, 24)
        lay.setSpacing(10)
        icon = QtWidgets.QLabel(card)
        icon.setObjectName("PopupIcon")
        icon.setPixmap(_popup_icon(kind))
        icon.setFixedHeight(64)
        icon.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(icon, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)

        inner_w = POPUP_WIDTH - 56                                          # card width minus its 28 px side margins

        def label(name, text, align, pad_w=0, pad_h=0, rich=False):
            lb = QtWidgets.QLabel(card)
            lb.setObjectName(name); lb.setWordWrap(True); lb.setAlignment(align)
            lb.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.NoTextInteraction)
            lb.setFixedWidth(inner_w)
            if rich:
                body = _detail_html(text)
                lb.setTextFormat(QtCore.Qt.TextFormat.RichText); lb.setText(body)
                lb.ensurePolished()                                         # apply the stylesheet font before measuring
                doc = QtGui.QTextDocument()
                doc.setDefaultFont(lb.font()); doc.setDocumentMargin(0)
                doc.setHtml(body); doc.setTextWidth(inner_w - pad_w)
                height = int(doc.size().height()) + 1
            else:
                text = text.replace("/", "/\u200b")                         # lets long paths wrap
                lb.setText(text)
                lb.ensurePolished()
                height = lb.fontMetrics().boundingRect(QtCore.QRect(0, 0, inner_w - pad_w, 0),
                                                       QtCore.Qt.TextFlag.TextWordWrap.value, text).height()
            lb.setFixedHeight(height + pad_h + 6)                          # fixed height: text can never be clipped
            return lb
        mid = QtCore.Qt.AlignmentFlag.AlignCenter
        lay.addWidget(label("PopupTitle", title, mid))
        lay.addWidget(label("PopupMessage", message, mid))
        if detail:
            lay.addSpacing(4)
            lay.addWidget(label("PopupDetail", detail, QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter, 26, 22, rich=True))
        lay.addSpacing(10)
        divider = QtWidgets.QFrame(card)
        divider.setObjectName("PopupDivider")
        divider.setFixedHeight(1)
        lay.addWidget(divider)
        lay.addSpacing(6)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(12)
        row.addStretch(1)
        for text, role, value in buttons:
            b = QtWidgets.QPushButton(text, card)
            b.setProperty("role", role)
            b.setFixedHeight(44)
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
            b.clicked.connect(lambda _=False, v=value: self._finish(v))
            self._buttons.append(b)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)

    # ---- drawing / input
    def paintEvent(self, event):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), QtGui.QColor(0, 0, 0, 115))          # modal scrim
        p.end()

    def mousePressEvent(self, event): event.accept()
    def mouseReleaseEvent(self, event): event.accept()
    def wheelEvent(self, event): event.accept()

    def keyPressEvent(self, event):
        K = QtCore.Qt.Key
        if event.key() == K.Key_Escape:
            self._finish(self._escape)
        elif event.key() in (K.Key_Return, K.Key_Enter):
            fw = QtWidgets.QApplication.focusWidget()
            (fw if fw in self._buttons else self._buttons[self._current_default()]).click()
        else:
            event.accept()

    def _current_default(self):
        return self._default if 0 <= self._default < len(self._buttons) else 0

    def _move_focus(self, step):
        fw = QtWidgets.QApplication.focusWidget()
        i = self._buttons.index(fw) if fw in self._buttons else self._current_default()
        self._buttons[(i + step) % len(self._buttons)].setFocus(QtCore.Qt.FocusReason.TabFocusReason)

    def eventFilter(self, obj, ev):
        T = QtCore.QEvent.Type
        if ev.type() not in (T.KeyPress, T.KeyRelease, T.MouseButtonPress, T.MouseButtonRelease, T.MouseButtonDblClick, T.Wheel):
            return False
        if not isinstance(obj, QtWidgets.QWidget):
            return False
        if obj is not self and not self.isAncestorOf(obj):
            return True                                              # anything behind the popup: blocked
        K = QtCore.Qt.Key
        if ev.type() == T.KeyPress and ev.key() in (K.Key_Tab, K.Key_Backtab, K.Key_Left, K.Key_Right):
            self._move_focus(1 if ev.key() in (K.Key_Tab, K.Key_Right) else -1)   # keep focus inside the popup
            return True
        return False

    # ---- run modally
    def _finish(self, value):
        self.result_value = value
        self._loop.quit()

    def run(self):
        PopupOverlay.open_count += 1
        self.show(); self.raise_()
        QtWidgets.QApplication.instance().installEventFilter(self)
        if self._buttons:
            self._buttons[self._current_default()].setFocus(QtCore.Qt.FocusReason.PopupFocusReason)
        self._loop.exec()
        QtWidgets.QApplication.instance().removeEventFilter(self)
        PopupOverlay.open_count -= 1
        self.hide(); self.deleteLater()
        return self.result_value


def popup_is_open():
    return PopupOverlay.open_count > 0


def show_popup(parent, kind, title, message, buttons=None, detail=None, default=0, escape=None):
    """kind: success | warning | error | confirm.  buttons: [(text, role, value)] left to right.
    Blocks until the user answers; returns the clicked button's value, or `escape` for Esc."""
    buttons = buttons or [("OK", "accept", True)]
    return PopupOverlay(parent, kind, title, message, buttons, detail, default, escape).run()


class Toast(QtWidgets.QFrame):
    """Green alert at the top of the window: bold title + message + close button.
    Disappears by itself after `msec` ms, or at once when the user clicks the close button."""
    current = None

    def __init__(self, parent, title, message, msec=3000):
        super().__init__(parent)
        self.setObjectName("Toast")
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(16, 12, 10, 12)
        lay.setSpacing(12)
        icon = QtWidgets.QLabel(self)
        icon.setPixmap(_popup_icon("success", 30))           # green disc on green card: a white check mark
        icon.setFixedSize(30, 30)
        lay.addWidget(icon)
        texts = QtWidgets.QVBoxLayout()
        texts.setSpacing(0)
        t = QtWidgets.QLabel(title, self); t.setObjectName("ToastTitle")
        m = QtWidgets.QLabel(message, self); m.setObjectName("ToastMessage")
        texts.addWidget(t); texts.addWidget(m)
        lay.addLayout(texts)
        lay.addSpacing(6)
        close = QtWidgets.QPushButton("\u2715", self)
        close.setObjectName("ToastClose")
        close.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.dismiss)
        lay.addWidget(close, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        shadow = QtWidgets.QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24); shadow.setOffset(0, 6); shadow.setColor(QtGui.QColor(15, 23, 42, 90))
        self.setGraphicsEffect(shadow)
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.dismiss)
        self._msec = msec

    def popup(self):
        self.adjustSize()
        parent = self.parentWidget()
        self.move((parent.width() - self.width()) // 2, 18)   # top centre of the window
        self.show(); self.raise_()
        self._timer.start(self._msec)

    def dismiss(self):
        self._timer.stop()
        if Toast.current is self:
            Toast.current = None
        self.hide(); self.deleteLater()


def show_toast(parent, title, message, msec=3000):
    """Non-blocking green alert. A new toast replaces the one still showing."""
    if Toast.current is not None:
        try: Toast.current.dismiss()
        except RuntimeError: pass
    toast = Toast(parent, title, message, msec)
    Toast.current = toast
    toast.popup()
    return toast


# ---------------------------------------------------------------- app identity (one app, with logo)
APP_ID = "truwipe-iso-creator"
# Writes ~/.local/share/applications/truwipe-iso-creator.desktop (+ an icon PNG) so the desktop shows ONE app
# with your logo instead of a generic gear. Set False to disable.
INSTALL_DESKTOP_ENTRY = True


ICON_CANDIDATES = ("truwipe_icon.png", "truwipe_icon.svg", "icon.png")


def _app_icon(size=256):
    """Dock / window icon. If truwipe_icon.png (the eraser) is beside this file it is used as is.
    Otherwise: your logo on a white rounded square (readable on dark docks), or None when no logo is available."""
    for name in ICON_CANDIDATES:
        f = BASE_DIR / name
        if f.is_file():
            pm = QtGui.QPixmap(str(f))
            if not pm.isNull():
                return pm.scaled(size, size, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                                 QtCore.Qt.TransformationMode.SmoothTransformation)
    logo = _logo_pixmap(size - 56)
    if logo is None:
        return None
    pm = QtGui.QPixmap(size, size)
    pm.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.setPen(QtCore.Qt.PenStyle.NoPen); p.setBrush(QtGui.QColor("#FFFFFF"))
    p.drawRoundedRect(0, 0, size, size, size * 0.22, size * 0.22)
    fit = logo.scaled(size - 56, size - 56, QtCore.Qt.AspectRatioMode.KeepAspectRatio, QtCore.Qt.TransformationMode.SmoothTransformation)
    p.drawPixmap((size - fit.width()) // 2, (size - fit.height()) // 2, fit)
    p.end()
    return pm


def write_desktop_entry(script_path, python_exe, icon_path=None, home=None):
    """Create/refresh the .desktop file that tells the desktop which windows belong to this app."""
    home = Path(home) if home else Path.home()
    folder = home / ".local" / "share" / "applications"
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["[Desktop Entry]", "Type=Application", "Name=TruWipe ISO Bootable Creator",
             "Comment=Create bootable USB drives from ISO images",
             f'Exec="{python_exe}" "{script_path}"', "Terminal=false", "Categories=Utility;",
             f"StartupWMClass={APP_ID}"]
    if icon_path:
        lines.append(f"Icon={icon_path}")
    text = "\n".join(lines) + "\n"
    target = folder / f"{APP_ID}.desktop"
    changed = not target.exists() or target.read_text() != text
    if changed:
        target.write_text(text)
    return target, changed


def install_app_identity(app, script_path):
    """Name the app, give every window the logo as icon, and register the desktop entry."""
    import sys
    app.setApplicationName(APP_ID)
    app.setApplicationDisplayName("TruWipe ISO Bootable Creator")
    app.setDesktopFileName(APP_ID)
    pm = _app_icon()
    if pm is not None:
        app.setWindowIcon(QtGui.QIcon(pm))
    else:
        print("[icon] no logo could be read, so no custom icon is set (see the [logo] line above)")
    if INSTALL_DESKTOP_ENTRY:
        try:
            icon_path = None
            if pm is not None:
                icon_dir = Path.home() / ".local" / "share" / "icons" / "hicolor" / "256x256" / "apps"
                icon_dir.mkdir(parents=True, exist_ok=True)
                icon_path = icon_dir / f"{APP_ID}.png"
                if not pm.save(str(icon_path), "PNG"): icon_path = None
            entry, changed = write_desktop_entry(script_path, sys.executable, icon_path)
            print(f"[icon] desktop entry {'created/updated' if changed else 'already up to date'}: {entry}"
                  f"{'  (with logo icon)' if icon_path else ''}")
            if changed:
                import time
                time.sleep(1.0)        # give the desktop a moment to notice the new entry before the window opens
        except OSError as e:
            print(f"[icon] could not write the desktop entry: {e}")


class Ui_MainWindow(object):
    def setupUi(self, MainWindow):
        MainWindow.setObjectName("MainWindow")
        # CustomizeWindowHint is required for the window manager to honour the hints below.
        MainWindow.setWindowFlags(
            QtCore.Qt.WindowType.Window
            | QtCore.Qt.WindowType.CustomizeWindowHint
            | QtCore.Qt.WindowType.WindowTitleHint
            | QtCore.Qt.WindowType.WindowSystemMenuHint
            | QtCore.Qt.WindowType.WindowMinimizeButtonHint     # no maximize hint
            | QtCore.Qt.WindowType.WindowCloseButtonHint
        )
        if HARD_NO_MAXIMIZE:
            MainWindow.setWindowFlag(QtCore.Qt.WindowType.Dialog, True)
        MainWindow.setFixedSize(960, 720)
        font = QtGui.QFont()
        font.setFamilies(["Inter", "Ubuntu", "DejaVu Sans", "Noto Sans"])
        font.setPixelSize(15)
        MainWindow.setFont(font)
        MainWindow.setStyleSheet(STYLESHEET.replace("@CHEVRON@", _chevron_url()))

        self.centralwidget = QtWidgets.QWidget(parent=MainWindow)
        self.centralwidget.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.centralwidget.setObjectName("centralwidget")
        self.verticalLayout = QtWidgets.QVBoxLayout(self.centralwidget)
        self.verticalLayout.setContentsMargins(16, 16, 16, 16)
        self.verticalLayout.setSpacing(16)
        self.verticalLayout.setObjectName("verticalLayout")

        # ---------- header: [logo + name]   [title centred]   [page buttons] ----------
        self.headerFrame = QtWidgets.QFrame(parent=self.centralwidget)
        self.headerFrame.setMinimumSize(QtCore.QSize(0, 84))
        self.headerFrame.setObjectName("headerFrame")
        self.headerLayout = QtWidgets.QGridLayout(self.headerFrame)
        self.headerLayout.setContentsMargins(20, 0, 20, 0)
        self.headerLayout.setObjectName("headerLayout")

        brandBox = QtWidgets.QWidget(parent=self.headerFrame)
        brandLayout = QtWidgets.QHBoxLayout(brandBox)
        brandLayout.setContentsMargins(0, 0, 0, 0)
        brandLayout.setSpacing(10)
        self.label_logo = QtWidgets.QLabel(parent=brandBox)
        self.label_logo.setObjectName("label_logo")
        logo = _logo_pixmap(LOGO_HEIGHT)
        print("[logo] " + (f"loaded from {_LOGO_SOURCE[0]} as {_LOGO_SOURCE[1]}" if logo is not None and _LOGO_SOURCE
                           else "loaded" if logo is not None
                           else "NOT shown: " + (f"{_LOGO_SOURCE[0]} ({_LOGO_SOURCE[1]} logo) was found but " if _LOGO_SOURCE else "")
                                + (_LOGO_NOTE or "it could not be rendered") + f"  (folder: {BASE_DIR})"))
        if logo is not None:
            self.label_logo.setPixmap(logo)
            self.label_logo.setFixedSize(logo.size())
        else:
            self.label_logo.hide()                     # no placeholder badge
        brandLayout.addWidget(self.label_logo)
        self.label_brand = QtWidgets.QLabel(parent=brandBox)
        self.label_brand.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self.label_brand.setObjectName("label_brand")
        brandLayout.addWidget(self.label_brand)
        if logo is not None and not SHOW_NAME_WITH_LOGO:
            self.label_brand.hide()                    # the logo already carries the name

        self.label_title = QtWidgets.QLabel(parent=self.headerFrame)
        self.label_title.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.label_title.setObjectName("label_title")

        navBox = QtWidgets.QWidget(parent=self.headerFrame)
        navLayout = QtWidgets.QHBoxLayout(navBox)
        navLayout.setContentsMargins(0, 0, 0, 0)
        navLayout.setSpacing(8)
        self.pushButton_customISO = QtWidgets.QPushButton(parent=navBox)
        self.pushButton_customISO.setObjectName("pushButton_customISO")
        navLayout.addWidget(self.pushButton_customISO)
        self.pushButton_iso = QtWidgets.QPushButton(parent=navBox)
        self.pushButton_iso.setObjectName("pushButton_iso")
        navLayout.addWidget(self.pushButton_iso)
        for b in (self.pushButton_customISO, self.pushButton_iso):
            b.setCheckable(True)
            b.setFixedHeight(38)
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

        self.headerLayout.addWidget(brandBox, 0, 0, QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.headerLayout.addWidget(self.label_title, 0, 1, QtCore.Qt.AlignmentFlag.AlignCenter)
        self.headerLayout.addWidget(navBox, 0, 2, QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        # equal side columns => the title sits exactly in the middle
        self.headerLayout.setColumnStretch(0, 1)
        self.headerLayout.setColumnStretch(1, 0)
        self.headerLayout.setColumnStretch(2, 1)
        self.headerLayout.setColumnMinimumWidth(0, 260)
        self.headerLayout.setColumnMinimumWidth(2, 260)

        # exclusive group: the button of the current page stays highlighted
        self.navGroup = QtWidgets.QButtonGroup(MainWindow)
        self.navGroup.setExclusive(True)
        self.navGroup.addButton(self.pushButton_iso, 0)
        self.navGroup.addButton(self.pushButton_customISO, 1)
        self.pushButton_iso.setChecked(True)
        self.verticalLayout.addWidget(self.headerFrame)

        # ---------- main frame ----------
        self.mainFrame = QtWidgets.QFrame(parent=self.centralwidget)
        self.mainFrame.setObjectName("mainFrame")
        self.mainLayout = QtWidgets.QVBoxLayout(self.mainFrame)
        self.mainLayout.setContentsMargins(30, 24, 30, 24)
        self.mainLayout.setSpacing(10)
        self.mainLayout.setObjectName("mainLayout")
        self.stackedWidget_pages = QtWidgets.QStackedWidget(parent=self.mainFrame)
        self.stackedWidget_pages.setObjectName("stackedWidget_pages")

        # ---------- page: ISO ----------
        self.page_iso = QtWidgets.QWidget()
        self.page_iso.setObjectName("page_iso")
        self.isoPageLayout = QtWidgets.QVBoxLayout(self.page_iso)
        self.isoPageLayout.setContentsMargins(0, 0, 0, 0)
        self.isoPageLayout.setSpacing(10)
        self.isoPageLayout.setObjectName("isoPageLayout")
        self.label_pageTitle = QtWidgets.QLabel(parent=self.page_iso)
        self.label_pageTitle.setObjectName("label_pageTitle")
        self.isoPageLayout.addWidget(self.label_pageTitle)
        self.label_description = QtWidgets.QLabel(parent=self.page_iso)
        self.label_description.setWordWrap(True)
        self.label_description.setObjectName("label_description")
        self.isoPageLayout.addWidget(self.label_description)
        self.label_usbCaption = QtWidgets.QLabel(parent=self.page_iso)
        self.label_usbCaption.setObjectName("label_usbCaption")
        self.isoPageLayout.addWidget(self.label_usbCaption)
        self.comboBox_pendrive = QtWidgets.QComboBox(parent=self.page_iso)
        self.comboBox_pendrive.setMinimumSize(QtCore.QSize(0, 46))
        self.comboBox_pendrive.setObjectName("comboBox_pendrive")
        view = QtWidgets.QListView()                  # 3 rows visible, scrolls when more drives are connected
        view.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        view.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.comboBox_pendrive.setView(view)
        self.comboBox_pendrive.setMaxVisibleItems(3)
        self.isoPageLayout.addWidget(self.comboBox_pendrive)
        self.label_isoCaption = QtWidgets.QLabel(parent=self.page_iso)
        self.label_isoCaption.setObjectName("label_isoCaption")
        self.isoPageLayout.addWidget(self.label_isoCaption)
        self.isoPathLayout = QtWidgets.QHBoxLayout()
        self.isoPathLayout.setObjectName("isoPathLayout")
        self.lineEdit_isoPath = QtWidgets.QLineEdit(parent=self.page_iso)
        self.lineEdit_isoPath.setMinimumHeight(46)
        self.lineEdit_isoPath.setReadOnly(True)         # cannot type; use Browse
        self.lineEdit_isoPath.setObjectName("lineEdit_isoPath")
        self.isoPathLayout.addWidget(self.lineEdit_isoPath)
        self.pushButton_browseISO = QtWidgets.QPushButton(parent=self.page_iso)
        self.pushButton_browseISO.setMinimumSize(QtCore.QSize(120, 46))
        self.pushButton_browseISO.setObjectName("pushButton_browseISO")
        self.isoPathLayout.addWidget(self.pushButton_browseISO)
        self.isoPageLayout.addLayout(self.isoPathLayout)
        self.label_progressCaption = QtWidgets.QLabel(parent=self.page_iso)
        self.label_progressCaption.setObjectName("label_progressCaption")
        self.isoPageLayout.addWidget(self.label_progressCaption)
        self.progressBar_burning = QtWidgets.QProgressBar(parent=self.page_iso)
        self.progressBar_burning.setProperty("value", 0)
        self.progressBar_burning.setMinimumHeight(32)
        self.progressBar_burning.setProperty("status", "idle")
        self.progressBar_burning.setObjectName("progressBar_burning")
        self.isoPageLayout.addWidget(self.progressBar_burning)
        # one button: "Create Bootable USB" <-> "Cancel"
        self.createButtonLayout = QtWidgets.QHBoxLayout()
        self.createButtonLayout.setObjectName("createButtonLayout")
        spacerItem1 = QtWidgets.QSpacerItem(40, 20, QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum)
        self.createButtonLayout.addItem(spacerItem1)
        self.pushButton_createISO = QtWidgets.QPushButton(parent=self.page_iso)
        self.pushButton_createISO.setMinimumSize(QtCore.QSize(220, 50))
        self.pushButton_createISO.setProperty("mode", "create")
        self.pushButton_createISO.setObjectName("pushButton_createISO")
        self.createButtonLayout.addWidget(self.pushButton_createISO)
        self.isoPageLayout.addLayout(self.createButtonLayout)
        self.stackedWidget_pages.addWidget(self.page_iso)

                # ---------- page: Custom ISO ----------
        self.page_customISO = QtWidgets.QWidget()
        self.page_customISO.setObjectName("page_customISO")

        self.customLayout = QtWidgets.QVBoxLayout(self.page_customISO)
        self.customLayout.setContentsMargins(0, 0, 0, 0)
        self.customLayout.setSpacing(8)
        self.customLayout.setObjectName("customLayout")

        self.label_customTitle = QtWidgets.QLabel(parent=self.page_customISO)
        self.label_customTitle.setObjectName("label_customTitle")
        self.customLayout.addWidget(self.label_customTitle)

        self.label_customDescription = QtWidgets.QLabel(parent=self.page_customISO)
        self.label_customDescription.setWordWrap(True)
        self.label_customDescription.setObjectName("label_customDescription")
        self.customLayout.addWidget(self.label_customDescription)

        # The backend will insert the Custom ISO controls here.
                # ---------- Save Custom ISO Location ----------

        self.label_customOutput = QtWidgets.QLabel(
            parent=self.page_customISO
        )
        self.label_customOutput.setObjectName("customOutputLabel")
        self.customLayout.addWidget(self.label_customOutput)

        self.outputPathLayout = QtWidgets.QHBoxLayout()
        self.outputPathLayout.setSpacing(10)

        self.customOutputPath = QtWidgets.QLineEdit(
            parent=self.page_customISO
        )
        self.customOutputPath.setMinimumHeight(46)
        self.customOutputPath.setReadOnly(True)
        self.customOutputPath.setObjectName("customOutputPath")
        self.customOutputPath.setPlaceholderText(
            "Choose where to save the optimized ISO"
        )

        self.outputPathLayout.addWidget(self.customOutputPath)

        self.customOutputBrowse = QtWidgets.QPushButton(
            parent=self.page_customISO
        )
        self.customOutputBrowse.setMinimumSize(
            QtCore.QSize(120, 46)
        )
        self.customOutputBrowse.setObjectName("customOutputBrowse")
        self.customOutputBrowse.setCursor(
            QtCore.Qt.CursorShape.PointingHandCursor
        )
        self.customOutputBrowse.setText("Browse...")

        self.outputPathLayout.addWidget(self.customOutputBrowse)

        self.customLayout.addLayout(self.outputPathLayout)


        self.stackedWidget_pages.addWidget(self.page_customISO)
        self.mainLayout.addWidget(self.stackedWidget_pages)
        self.verticalLayout.addWidget(self.mainFrame)
        MainWindow.setCentralWidget(self.centralwidget)

        # ---------- footer: messages on the left, version on the right ----------
        self.statusbar = QtWidgets.QStatusBar(parent=MainWindow)
        self.statusbar.setSizeGripEnabled(False)
        self.statusbar.setObjectName("statusbar")
        self.label_version = QtWidgets.QLabel(parent=self.statusbar)
        self.label_version.setObjectName("label_version")
        self.statusbar.addPermanentWidget(self.label_version)
        MainWindow.setStatusBar(self.statusbar)

        self.retranslateUi(MainWindow)
        self.stackedWidget_pages.setCurrentIndex(0)
        QtCore.QMetaObject.connectSlotsByName(MainWindow)

        # Compact and align the Custom ISO form after the backend inserts it.
        # This only changes frontend layout geometry; widget names and styles remain unchanged.
        def align_custom_layout():
            panel = MainWindow.findChild(QtWidgets.QWidget, "customIsoPanel")
            if panel is None:
                return

            main_layout = panel.layout()
            if main_layout is None:
                return
            main_layout.setContentsMargins(0, 0, 0, 0)
            main_layout.setSpacing(6)

            for line_edit in panel.findChildren(QtWidgets.QLineEdit):
                line_edit.setMinimumHeight(38)
                line_edit.setMaximumHeight(38)
            for combo in panel.findChildren(QtWidgets.QComboBox):
                combo.setMinimumHeight(38)
                combo.setMaximumHeight(38)
            for button in panel.findChildren(QtWidgets.QPushButton):
                if button.objectName() in (
                    "truwipeBuildBrowse", "customIsoBrowse", "customOutputBrowse"
                ):
                    button.setMinimumSize(QtCore.QSize(120, 38))
                    button.setMaximumHeight(38)
                elif button.objectName() in (
                    "customUnmountButton", "customCleanupButton"
                ):
                    button.setMinimumHeight(38)
                elif button.objectName() == "customBuildButton":
                    button.setMinimumHeight(46)
                    button.setMaximumHeight(46)

            progress = panel.findChild(QtWidgets.QProgressBar, "customProgress")
            if progress is not None:
                progress.setMinimumHeight(28)
                progress.setMaximumHeight(28)

            labels = panel.findChildren(QtWidgets.QLabel, "customFieldLabel")
            label_by_text = {label.text(): label for label in labels}
            os_label = label_by_text.get("Operating System:")
            version_label = label_by_text.get("Ubuntu Version:")
            os_type = panel.findChild(QtWidgets.QComboBox, "customOsType")
            os_version = panel.findChild(QtWidgets.QLineEdit, "customOsVersion")

            if os_label is not None and os_type is not None and version_label is not None and os_version is not None:
                for widget in (os_label, os_type, version_label, os_version):
                    index = main_layout.indexOf(widget)
                    if index >= 0:
                        main_layout.takeAt(index)

                os_grid = QtWidgets.QGridLayout()
                os_grid.setContentsMargins(0, 0, 0, 0)
                os_grid.setHorizontalSpacing(12)
                os_grid.setVerticalSpacing(4)
                os_grid.addWidget(os_label, 0, 0)
                os_grid.addWidget(os_type, 1, 0)
                os_grid.addWidget(version_label, 0, 1)
                os_grid.addWidget(os_version, 1, 1)
                os_grid.setColumnStretch(0, 1)
                os_grid.setColumnStretch(1, 1)
                main_layout.insertLayout(0, os_grid)

        QtCore.QTimer.singleShot(0, align_custom_layout)

    def retranslateUi(self, MainWindow):
        _translate = QtCore.QCoreApplication.translate

        MainWindow.setWindowTitle(
            _translate("MainWindow", "TruWipe ISO Bootable Creator")
        )

        self.label_brand.setText(
            '<span style="color:#0B063D;">Tru</span>'
            '<span style="color:#F97316;">Wipe</span>'
        )

        self.label_title.setText(
            _translate("MainWindow", "ISO Bootable Creator")
        )

        self.pushButton_customISO.setText(
            _translate("MainWindow", "Custom ISO")
        )

        self.pushButton_iso.setText(
            _translate("MainWindow", "ISO")
        )

        # ---------- ISO Page ----------
        self.label_pageTitle.setText(
            _translate("MainWindow", "Create a Bootable USB")
        )

        self.label_description.setText(
            _translate(
                "MainWindow",
                "Select a USB drive and ISO image. Creating a bootable USB overwrites data on the selected drive."
            )
        )

        self.label_usbCaption.setText(
            _translate("MainWindow", "Select USB drive")
        )

        self.label_isoCaption.setText(
            _translate("MainWindow", "ISO file")
        )

        self.lineEdit_isoPath.setPlaceholderText(
            _translate("MainWindow", "Choose an .iso file from your computer")
        )

        self.pushButton_browseISO.setText(
            _translate("MainWindow", "Browse...")
        )

        self.label_progressCaption.setText(
            _translate("MainWindow", "Writing progress")
        )

        self.progressBar_burning.setFormat(
            _translate("MainWindow", "%p%")
        )

        self.pushButton_createISO.setText(
            _translate("MainWindow", "Create Bootable USB")
        )

        # ---------- Custom ISO Page ----------
        self.label_customTitle.setText(
            _translate("MainWindow", "Create a Custom ISO")
        )

        self.label_customDescription.setText(
            _translate(
                "MainWindow",
                "Select an original operating system ISO and your TruWipe build. "
                "The application will integrate the TruWipe files and generate a new custom ISO."
            )
        )

        self.label_customOutput.setText(
            _translate("MainWindow", "Save Optimized ISO As")
        )


        # ---------- Version ----------
        self.label_version.setText(
            _translate("MainWindow", "Version " + APP_VERSION)
        )
