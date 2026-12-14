"""Check a built copy of Mojidori as a desktop app. Used by CI; not collected by pytest.

Starts the app the way a double-click does and checks that

  * its window opens and loads the page (or, with --headless, that it serves),
  * it keeps its data where that kind of build should (--data-dir),
  * starting it a second time does not start a second copy,
  * closing the window ends the program.

    python tests/window_check.py --screenshot window.png -- dist/Mojidori/Mojidori.exe
    python tests/window_check.py --headless --data-dir dist/portable -- dist/portable/Mojidori.exe
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def health(base: str) -> dict:
    with urllib.request.urlopen(base + "/api/health", timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def wait_for(what: str, test, timeout: float, proc: subprocess.Popen = None):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            raise SystemExit(f"Mojidori exited (code {proc.returncode}) while waiting for {what}")
        try:
            value = test()
        except OSError:
            value = None
        if value:
            return value
        time.sleep(0.5)
    raise SystemExit(f"Timed out waiting for {what}")


def take_screenshot(path: Path) -> None:
    try:
        from PIL import ImageGrab
        ImageGrab.grab().save(path)
        print(f"Screenshot saved to {path}")
    except Exception as e:  # a picture is nice to have, not the test
        print(f"No screenshot: {type(e).__name__}: {e}")


def close_window() -> bool:
    """Ask the window to close, as clicking its X would."""
    if sys.platform == "win32":
        import ctypes
        hwnd = ctypes.windll.user32.FindWindowW(None, "Mojidori")
        if not hwnd:
            return False
        ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        return True
    if sys.platform == "darwin":
        script = 'tell application "System Events" to tell process "Mojidori" ' \
                 'to click (first button of window 1 whose subrole is "AXCloseButton")'
        return subprocess.run(["osascript", "-e", script], capture_output=True).returncode == 0
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--headless", action="store_true", help="start with --no-browser")
    parser.add_argument("--data-dir", type=Path, help="where the app must keep its data")
    parser.add_argument("--screenshot", type=Path)
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("command", nargs="+", help="how to start Mojidori")
    args = parser.parse_args()

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    command = args.command + ["--port", str(port)] + (["--no-browser"] if args.headless else [])
    proc = subprocess.Popen(command)
    polite = False
    try:
        state = wait_for("the app to answer", lambda: health(base), args.timeout, proc)
        assert state["app"] == "mojidori", state
        print(f"Running: version {state['version']}, data in {state['data_dir']}")
        if args.data_dir:
            assert Path(state["data_dir"]).samefile(args.data_dir), \
                f"data is in {state['data_dir']}, expected {args.data_dir}"

        if not args.headless:
            wait_for("the window to open", lambda: health(base)["window"], args.timeout, proc)
            wait_for("the page to load in the window",
                     lambda: health(base)["page_loads"] > 0, args.timeout, proc)
            print("The window is open and has loaded the page.")
            time.sleep(4)  # let it paint
            if args.screenshot:
                take_screenshot(args.screenshot)

        second = subprocess.run(command, timeout=120)
        assert second.returncode == 0, f"second launch exited with {second.returncode}"
        assert proc.poll() is None, "the first copy quit when a second one was started"
        print("A second launch handed over to the running copy.")

        if not args.headless and close_window():
            try:
                proc.wait(30)
            except subprocess.TimeoutExpired:
                raise SystemExit("Mojidori kept running after its window was closed")
            assert proc.returncode == 0, f"exit code {proc.returncode} after closing the window"
            polite = True
            print("Closing the window ended the program.")
        print("\nWindow check passed.")
        return 0
    finally:
        if not polite and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    sys.exit(main())
