#!/usr/bin/env python3
"""
Mojidori — Universal Launcher
Works on Windows, macOS, and Linux. Needs nothing but Python 3.9+.

The first run sets up a private environment in .venv/ next to this file and
installs the packages there, so nothing touches your system Python. Every
later run starts straight away.

Usage:
    python start.py              # Launch web UI
    python start.py --port 9000  # Custom port
    python start.py --no-browser # Don't auto-open the browser
    python start.py --classic    # Also install the classic Whisper engine (PyTorch, large)
    python start.py --cli        # Launch CLI mode (legacy)
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
FROZEN = bool(getattr(sys, "frozen", False))
VENV_DIR = BASE_DIR / ".venv"
REQUIREMENTS = BASE_DIR / "requirements.txt"
CLASSIC_REQUIREMENTS = BASE_DIR / "requirements-classic.txt"
BOOTSTRAPPED = "MOJIDORI_BOOTSTRAPPED"

os.environ['KMP_DUPLICATE_LIB_OK'] = 'TRUE'

MIN_PYTHON = (3, 9)
# Import names the web UI cannot start without, and the classic engine's.
WEB_MODULES = ['flask', 'dotenv', 'faster_whisper', 'pydub', 'audioop', 'imageio_ffmpeg']
CLASSIC_MODULES = ['whisper', 'torch']
# Present together only where an earlier version of Mojidori was installed.
EXISTING_INSTALL_MODULES = ['flask', 'pydub', 'whisper']

BANNER = r"""
  ┌──────────────────────────────────────┐
  │               MOJIDORI               │
  │      文字取り — catch every word       │
  └──────────────────────────────────────┘
"""


PLAIN_BANNER = "\n  MOJIDORI - catch every word\n"


def banner() -> str:
    """The boxed banner, or a plain one where the console cannot show it."""
    try:
        BANNER.encode(sys.stdout.encoding or "utf-8")
        return BANNER
    except (UnicodeError, LookupError):
        return PLAIN_BANNER


def check_python():
    v = sys.version_info
    if v < MIN_PYTHON:
        print(f"  ✗ Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ required (found {v.major}.{v.minor})")
        print(f"    Install: https://www.python.org/downloads/")
        sys.exit(1)


def venv_python() -> Path:
    if sys.platform == "win32":
        return VENV_DIR / "Scripts" / "python.exe"
    return VENV_DIR / "bin" / "python"


def in_managed_env() -> bool:
    """Already inside a virtualenv or conda env the user chose?"""
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix) \
        or bool(os.environ.get("CONDA_PREFIX"))


def missing_modules(python: str, modules) -> list:
    code = ("import importlib.util, sys\n"
            "print(','.join(m for m in sys.argv[1:] "
            "if importlib.util.find_spec(m) is None))")
    try:
        r = subprocess.run([python, "-c", code, *modules],
                           capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return list(modules)
    if r.returncode != 0:
        return list(modules)
    return [m for m in r.stdout.strip().split(",") if m]


def create_venv() -> bool:
    print("  Setting up a private Python environment (first run only)…")
    try:
        r = subprocess.run([sys.executable, "-m", "venv", str(VENV_DIR)],
                           capture_output=True, text=True)
        ok = r.returncode == 0 and venv_python().exists() \
            and not missing_modules(str(venv_python()), ["pip"])
    except OSError:
        ok = False
    if not ok:
        shutil.rmtree(VENV_DIR, ignore_errors=True)
    return ok


def pick_python() -> str:
    """The interpreter the app should run in.

    An environment the user is already in wins, then our own .venv, then a
    Python that Mojidori was installed into before there was a .venv (it may
    hold the classic engine, which is a large download). Otherwise make .venv."""
    if in_managed_env() or os.environ.get(BOOTSTRAPPED):
        return sys.executable
    if venv_python().exists():
        return str(venv_python())
    if not missing_modules(sys.executable, EXISTING_INSTALL_MODULES):
        return sys.executable
    if create_venv():
        return str(venv_python())
    return sys.executable


def install(python: str, requirement_files) -> bool:
    cmd = [python, "-m", "pip", "install", "--disable-pip-version-check"]
    for req in requirement_files:
        cmd += ["-r", str(req)]
    try:
        return subprocess.run(cmd).returncode == 0
    except OSError:
        return False


def ensure_deps(want_classic: bool) -> str:
    """Make sure the packages are installed; return the interpreter to use."""
    modules = WEB_MODULES + (CLASSIC_MODULES if want_classic else [])
    python = pick_python()
    missing = missing_modules(python, modules)
    if not missing:
        return python

    files = [REQUIREMENTS]
    if want_classic:
        files.append(CLASSIC_REQUIREMENTS)
    print("  Installing Mojidori's packages (first run only, a minute or two)…")
    print()
    ok = install(python, files)
    if not ok and python == sys.executable and not in_managed_env() \
            and not os.environ.get(BOOTSTRAPPED) and create_venv():
        # This Python refuses new packages (many Linux system Pythons do).
        python = str(venv_python())
        ok = install(python, files)
    print()
    missing = missing_modules(python, modules) if ok else missing
    if not ok or missing:
        print("  ✗ Could not install everything Mojidori needs"
              + (f" (missing: {', '.join(missing)})" if missing else "") + ".")
        if sys.platform.startswith("linux") and python == sys.executable:
            print("    On Debian/Ubuntu, run this once and start again:")
            print(f"      sudo apt install python3-venv")
        print("    Or install by hand:")
        print(f"      {python} -m pip install " + " ".join(f"-r {f.name}" for f in files))
        sys.exit(1)
    print("  ✓ Packages installed")
    return python


def rerun_in(python: str) -> int:
    """Run this launcher again inside the app's environment and wait for it."""
    env = dict(os.environ, **{BOOTSTRAPPED: "1"})
    try:
        return subprocess.call([python, str(BASE_DIR / "start.py"), *sys.argv[1:]], env=env)
    except KeyboardInterrupt:
        return 0


def launch_web(host: str, port: int, no_browser: bool):
    import core
    from app import serve

    if not core.find_ffmpeg():
        print("  ⚠ FFmpeg could not be found, so only WAV files will work.")
        print("    Fix: pip install imageio-ffmpeg   (or install FFmpeg)")
        print()
    serve(host, port, open_browser=not no_browser)


def launch_cli(python: str):
    """Legacy CLI mode — runs transcribe_lecture.py"""
    cli_script = BASE_DIR / "transcribe_lecture.py"
    if not cli_script.exists():
        print("  ✗ transcribe_lecture.py not found")
        sys.exit(1)
    sys.exit(subprocess.call([python, str(cli_script)], cwd=str(BASE_DIR)))


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace", line_buffering=True)
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(description="Mojidori Launcher")
    parser.add_argument("--cli", action="store_true", help="Launch CLI mode instead of web UI")
    parser.add_argument("--host", default="127.0.0.1",
                        help="Address to listen on (default: this computer only)")
    parser.add_argument("--port", type=int, default=8080, help="Web UI port (default: 8080)")
    parser.add_argument("--no-browser", action="store_true", help="Don't auto-open browser")
    parser.add_argument("--classic", action="store_true",
                        help="Also install the classic Whisper engine (PyTorch, a large download)")
    args = parser.parse_args()

    bootstrapped = bool(os.environ.get(BOOTSTRAPPED))
    if not bootstrapped:
        print(banner())
    check_python()

    python = sys.executable
    if not FROZEN:
        want_classic = args.cli or args.classic
        if want_classic and not CLASSIC_REQUIREMENTS.exists():
            print("  ✗ requirements-classic.txt not found")
            sys.exit(1)
        python = ensure_deps(want_classic)
        # Compare the paths as given: a venv's python is a symlink to this one.
        if python != sys.executable:
            sys.exit(rerun_in(python))

    if args.cli:
        launch_cli(python)
    else:
        launch_web(args.host, args.port, args.no_browser)


if __name__ == "__main__":
    try:
        from multiprocessing import freeze_support
        freeze_support()  # no-op unless frozen on Windows
    except ImportError:
        pass
    main()
