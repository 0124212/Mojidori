"""
Mojidori — the parts that make it a desktop app rather than a web page.

    setup_output()   a log file when there is no console to print to
    open_window()    the app in its own window (the system's web view)
    Instance         "is Mojidori already running?" across launches
    alert()          a native message box for errors before any window exists

The window is drawn by the web view that ships with the operating system:
WebView2 on Windows 10/11, WebKit on macOS, and GTK or Qt WebKit on Linux
when the Python bindings are installed. Where there is none, the caller
falls back to the default browser.
"""

import ctypes
import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

from paths import DATA_DIR, INSTANCE_FILE, LOG_FILE, SUPPORT_DIR

APP_NAME = "Mojidori"
WINDOW_SIZE = (1180, 860)
MIN_SIZE = (560, 520)
MAX_LOG_BYTES = 1_000_000
QUIT_QUESTION = "A transcription is still running. Quit Mojidori and stop it?"
# The Windows installer looks for this name to know the app must be closed first.
MUTEX_NAME = "MojidoriAppIsRunning"


# ── output ──────────────────────────────────────────────────────────────

def has_console() -> bool:
    """False in the windowed build, where print() has nowhere to go."""
    return sys.stdout is not None and sys.stderr is not None


def setup_output() -> bool:
    """Send print() and tracebacks to the log file when there is no console.
    Returns True if a console is there."""
    if has_console():
        return True
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > MAX_LOG_BYTES:
            os.replace(LOG_FILE, LOG_FILE.with_suffix(".old.log"))
        log = open(LOG_FILE, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        log = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = log
    if sys.stderr is None:
        sys.stderr = log
    return False


def alert(message: str, title: str = APP_NAME) -> None:
    """Tell the user something went wrong, console or not."""
    print(f"  {message}", file=sys.stderr)
    if sys.stderr is not None and sys.stderr.isatty():
        return
    try:
        if sys.platform == "win32":
            ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)  # MB_ICONERROR
        elif sys.platform == "darwin":
            script = 'display alert (item 1 of argv) message (item 2 of argv) as critical'
            subprocess.run(["osascript", "-e", f"on run argv\n{script}\nend run", title, message],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    except Exception:
        pass


# ── one copy at a time ──────────────────────────────────────────────────

class Instance:
    """A note on disk saying where the running copy listens."""

    def __init__(self, path: Path = None):
        self.path = path or INSTANCE_FILE
        self._mutex = None

    def running_url(self) -> Optional[str]:
        """Address of a copy that is using the same data folder, if any."""
        try:
            note = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(note, dict) or note.get("data_dir") != str(DATA_DIR):
            return None
        url = note.get("url")
        return url if isinstance(url, str) and url.startswith("http://") else None

    def claim(self, url: str) -> None:
        try:
            self.path.write_text(json.dumps(
                {"url": url, "pid": os.getpid(), "data_dir": str(DATA_DIR)}), encoding="utf-8")
        except OSError:
            pass
        if sys.platform == "win32" and self._mutex is None:
            try:
                self._mutex = ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX_NAME)
            except Exception:
                self._mutex = None

    def release(self) -> None:
        try:
            note = json.loads(self.path.read_text(encoding="utf-8"))
            if note.get("pid") == os.getpid():
                self.path.unlink()
        except (OSError, ValueError, AttributeError):
            pass


# ── the window ──────────────────────────────────────────────────────────

class WindowUnavailable(Exception):
    """This computer has no web view the app can draw its window with."""


_window = None
_shown = threading.Event()


def _webview2_version() -> Optional[str]:
    """Version of the Edge WebView2 runtime, or None if it is not installed."""
    import winreg
    client = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    places = [(winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\{client}"),
              (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\{client}"),
              (winreg.HKEY_CURRENT_USER, rf"SOFTWARE\{client}")]
    for root, key in places:
        try:
            with winreg.OpenKey(root, key) as handle:
                version = str(winreg.QueryValueEx(handle, "pv")[0])
        except OSError:
            continue
        if version and version != "0.0.0.0":
            return version
    return None


def window_problem() -> Optional[str]:
    """Why a window cannot be opened here, or None if it should work."""
    try:
        import webview  # noqa: F401
    except Exception as e:
        return f"the window component is not installed ({e})"
    if sys.platform == "win32" and not _webview2_version():
        return "the Microsoft Edge WebView2 runtime is missing"
    if sys.platform.startswith("linux") and not (
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return "there is no display"
    return None


def system_is_dark() -> bool:
    try:
        if sys.platform == "win32":
            import winreg
            key = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
                return winreg.QueryValueEx(handle, "AppsUseLightTheme")[0] == 0
        if sys.platform == "darwin":
            r = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"],
                               capture_output=True, text=True, timeout=5,
                               stdin=subprocess.DEVNULL)
            return r.stdout.strip().lower() == "dark"
    except Exception:
        pass
    return False


def _dark_title_bar(window) -> None:
    """Windows draws a white title bar unless asked otherwise."""
    try:
        hwnd = window.native.Handle.ToInt64()
        value = ctypes.c_int(1)
        for attribute in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE, and its older number
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    ctypes.c_void_p(hwnd), attribute, ctypes.byref(value),
                    ctypes.sizeof(value)) == 0:
                break
    except Exception:
        pass


def window_background(theme: str = "system"):
    """Color behind the page, and whether the title bar should be dark.

    `system` follows the computer. Light, dark and black are the Appearance
    choices; black is pure black for an OLED screen."""
    if theme == "light":
        return "#f5f5f2", False
    if theme == "dark":
        return "#202020", True
    if theme == "black":
        return "#000000", True
    dark = system_is_dark()
    return ("#202020" if dark else "#f5f5f2"), dark


def open_window(url: str, busy: Callable[[], bool], icon: Path = None,
                theme: str = "system") -> None:
    """Show the app in its own window and return when the user closes it.

    `busy()` says whether a transcription is running; if it is, closing the
    window asks first. Raises WindowUnavailable if no window could be opened,
    in which case nothing was shown."""
    global _window
    problem = window_problem()
    if problem:
        raise WindowUnavailable(problem)
    import webview

    if not os.environ.get("PYWEBVIEW_LOG"):
        # It logs a traceback for every toolkit it tries; ours is the summary.
        logging.getLogger("pywebview").setLevel(logging.CRITICAL)
    background, dark = window_background(theme)
    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    window = webview.create_window(
        APP_NAME, url, width=WINDOW_SIZE[0], height=WINDOW_SIZE[1], min_size=MIN_SIZE,
        background_color=background, text_select=True)

    def on_closing():
        # Read by the window toolkit right after this handler returns.
        window.confirm_close = bool(busy())

    def on_shown():
        if dark and sys.platform == "win32":
            _dark_title_bar(window)
        _shown.set()

    window.events.closing += on_closing
    window.events.shown += on_shown
    _window = window
    options = dict(
        localization={"global.quitConfirmation": QUIT_QUESTION},
        private_mode=False, storage_path=str(SUPPORT_DIR / "webview"))
    if icon and icon.is_file() and sys.platform.startswith("linux"):
        options["icon"] = str(icon)
    try:
        webview.start(**options)
    except Exception as e:
        if _shown.is_set():
            raise
        if type(e).__name__ == "WebViewException":
            raise WindowUnavailable("this computer has no web view to draw it with") from e
        raise WindowUnavailable(f"{type(e).__name__}: {e}") from e
    finally:
        _window = None
    if not _shown.is_set():
        raise WindowUnavailable("the window did not open")


def window_open() -> bool:
    return _window is not None and _shown.is_set()


def pick_folder() -> Optional[str]:
    """Ask for a folder. None if the user backs out; needs the app's window."""
    if not window_open():
        raise WindowUnavailable("no window to ask from")
    import webview
    # pywebview 5 has only the older name.
    kind = webview.FileDialog.FOLDER if hasattr(webview, "FileDialog") else webview.FOLDER_DIALOG
    chosen = _window.create_file_dialog(kind)
    return chosen[0] if chosen else None


def focus() -> bool:
    """Bring the window to the front (a second launch asks for this)."""
    window = _window
    if window is None:
        return False
    try:
        window.restore()
        window.show()
        window.on_top = True
        window.on_top = False
    except Exception:
        return False
    return True
