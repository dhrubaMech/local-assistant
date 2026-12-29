"""Glass Command Center dashboard (PySide6 + QML).

    python -m src.ui.qml_dashboard.main

Environment:
    DASHBOARD_GLASS   blur (default) | acrylic | clear | off
                      blur/acrylic blur the desktop behind the window (Windows),
                      clear keeps it translucent without blur, off makes it opaque.
    DASHBOARD_FONT    preferred UI font family (falls back to Ubuntu Sans, Poppins, Segoe UI).
    DASHBOARD_START   "bubble" starts collapsed as the floating bubble (same as the --bubble argument).

Without a console (pythonw, a startup shortcut) output and errors go to dashboard.log.
"""
import ctypes
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
os.chdir(ROOT)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# pythonw (and a startup shortcut) has no console, so stdin/stdout/stderr are None. Keep everything in
# dashboard.log (not dash_error.log, which `make` truncates and may still hold open), and give the process
# a valid stdin so child processes (subprocess.run, the meeting recorder, PowerShell probes) can start.
def _setup_stdio() -> None:
    import datetime
    import threading
    import traceback

    if sys.stdin is None:
        sys.stdin = open(os.devnull, "r")
    if sys.stderr is None or sys.stdout is None:
        try:
            log = open(ROOT / "dashboard.log", "a", encoding="utf-8", buffering=1)
        except OSError:
            log = open(os.devnull, "w")
        log.write(f"\n=== {datetime.datetime.now():%Y-%m-%d %H:%M:%S} dashboard start ===\n")
        if sys.stdout is None:
            sys.stdout = log
        if sys.stderr is None:
            sys.stderr = log

    def _hook(kind, value, tb):
        traceback.print_exception(kind, value, tb, file=sys.stderr)
        sys.stderr.flush()

    sys.excepthook = _hook
    threading.excepthook = lambda a: _hook(a.exc_type, a.exc_value, a.exc_traceback)


_setup_stdio()

os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")

from PySide6.QtCore import QLockFile, QUrl, qInstallMessageHandler
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtWidgets import QApplication

from src.ui.qml_dashboard.backend import Backend

QML_DIR = Path(__file__).resolve().parent / "qml"
UI_FONTS = ("Ubuntu Sans", "Poppins", "Segoe UI Variable Text", "Segoe UI")


def _qt_message(_mode, _context, message: str) -> None:
    print(f"[Qt] {message}", file=sys.stderr, flush=True)


class _AccentPolicy(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint),
        ("AnimationId", ctypes.c_int),
    ]


class _CompositionData(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.c_void_p),
        ("SizeOfData", ctypes.c_size_t),
    ]


def enable_blur_behind(hwnd: int, acrylic: bool) -> bool:
    """Ask DWM to blur the desktop behind the window. Returns False where unsupported."""
    if sys.platform != "win32":
        return False
    try:
        # ACCENT_ENABLE_BLURBEHIND = 3, ACCENT_ENABLE_ACRYLICBLURBEHIND = 4; acrylic needs a non-zero tint alpha.
        accent = _AccentPolicy(4 if acrylic else 3, 0, 0x10000000, 0)
        data = _CompositionData(19, ctypes.cast(ctypes.pointer(accent), ctypes.c_void_p), ctypes.sizeof(accent))
        setter = ctypes.windll.user32.SetWindowCompositionAttribute
        setter.argtypes = (ctypes.c_void_p, ctypes.POINTER(_CompositionData))
        setter.restype = ctypes.c_bool
        ok = bool(setter(ctypes.c_void_p(hwnd), ctypes.byref(data)))
        # Windows 11 rounds the corners so the blurred area matches the panel shape; ignored elsewhere.
        corner = ctypes.c_int(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 33, ctypes.byref(corner), ctypes.sizeof(corner))
        return ok
    except (AttributeError, OSError):
        return False


def main() -> int:
    qInstallMessageHandler(_qt_message)

    mode = os.getenv("DASHBOARD_GLASS", "blur").strip().lower()
    glass = mode not in ("off", "0", "false", "no", "solid")
    # Always: the collapsed bubble is a transparent round window even when the dashboard itself is opaque.
    QQuickWindow.setDefaultAlphaBuffer(True)

    app = QApplication(sys.argv)
    app.setApplicationName("Local Assistant")

    # Single instance (shortcut + make, double-click...): a second copy would fight over .env and the to-dos.
    # QLockFile detects stale locks from crashed/killed processes, so `make` killing the old one is safe.
    lock = QLockFile(os.path.join(tempfile.gettempdir(), "local_assistant_dashboard.lock"))
    # `make` kills the previous copy and starts this one immediately, so give the old process time to exit
    # (a 200 ms wait made the new copy quit silently under pythonw).
    if not lock.tryLock(8000):
        lock.removeStaleLockFile()
    if not lock.isLocked() and not lock.tryLock(500):
        print("Dashboard already running; exiting.", file=sys.stderr, flush=True)
        return 0

    families = set(QFontDatabase.families())
    preferred = os.getenv("DASHBOARD_FONT", "").strip()
    for name in ((preferred,) if preferred else ()) + UI_FONTS:
        if name in families:
            app.setFont(QFont(name))
            break

    # Start as the floating bubble: `--bubble` on the command line or DASHBOARD_START=bubble.
    collapsed = "--bubble" in sys.argv or os.getenv("DASHBOARD_START", "").strip().lower() == "bubble"
    backend = Backend(glass_enabled=glass, start_collapsed=collapsed)
    app.aboutToQuit.connect(backend.shutdown)

    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("backend", backend)
    engine.rootContext().setContextProperty("codeChat", backend.codeChat)
    engine.load(QUrl.fromLocalFile(str(QML_DIR / "main.qml")))
    if not engine.rootObjects():
        print("QML failed to load; see the [Qt] messages above.", file=sys.stderr, flush=True)
        return 1

    if glass and mode in ("blur", "acrylic"):
        window = engine.rootObjects()[0]
        backend.setBlurActive(enable_blur_behind(int(window.winId()), mode == "acrylic"))

    code = app.exec()

    # Destroy the QML engine while `backend` is still alive; otherwise bindings
    # re-evaluate against a null context property and spam TypeErrors on exit.
    del engine
    del backend
    lock.unlock()
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException:
        import traceback

        traceback.print_exc()
        sys.stderr.flush()
        sys.exit(1)
