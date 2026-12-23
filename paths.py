"""
Mojidori — where things live.

RESOURCE_DIR  read-only files shipped with the app (templates, static, prompts)
DATA_DIR      everything the user owns (queue/, processed/, archive/, .env, settings)
SUPPORT_DIR   things the app fetches or writes for itself and can fetch again
              (speech models, graphics card libraries, the log)

Running from source, the data folder is the project folder. The installed
app keeps it in ~/Mojidori, where it survives updates and uninstalling. The
portable build (a folder with portable.txt in it) keeps it next to the
program so the whole thing can live on a USB stick.

Set MOJIDORI_HOME or MOJIDORI_SUPPORT to put either folder somewhere else.
"""

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
PORTABLE_MARKER = "portable.txt"


def _resource_dir() -> Path:
    if FROZEN:
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)).resolve()
    return Path(__file__).parent.resolve()


def _writable(folder: Path) -> bool:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".mojidori_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _made(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def pick_data_dir(env, frozen: bool, source_dir: Path, exe_dir: Path, home: Path) -> Path:
    override = (env.get("MOJIDORI_HOME") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if not frozen:
        return source_dir
    if (exe_dir / PORTABLE_MARKER).is_file() and _writable(exe_dir):
        return exe_dir
    return home / "Mojidori"


def pick_support_dir(env, platform: str, home: Path) -> Path:
    override = (env.get("MOJIDORI_SUPPORT") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if platform == "win32":
        base = (env.get("LOCALAPPDATA") or "").strip()
        return (Path(base) if base else home / "AppData" / "Local") / "Mojidori"
    if platform == "darwin":
        return home / "Library" / "Application Support" / "Mojidori"
    base = (env.get("XDG_DATA_HOME") or "").strip()
    return (Path(base) if base else home / ".local" / "share") / "mojidori"


def _version() -> str:
    try:
        return (RESOURCE_DIR / "VERSION").read_text(encoding="utf-8").strip() or "dev"
    except OSError:
        return "dev"


RESOURCE_DIR = _resource_dir()
APP_VERSION = _version()
EXE_DIR = Path(sys.executable).parent.resolve()
DATA_DIR = _made(pick_data_dir(os.environ, FROZEN, Path(__file__).parent.resolve(),
                               EXE_DIR, Path.home()))
PORTABLE = FROZEN and DATA_DIR == EXE_DIR
# A portable copy keeps its downloads with it as well.
SUPPORT_DIR = _made(DATA_DIR / "support" if PORTABLE and not os.environ.get("MOJIDORI_SUPPORT")
                    else pick_support_dir(os.environ, sys.platform, Path.home()))

QUEUE_DIR = DATA_DIR / "queue"
PROCESSED_DIR = DATA_DIR / "processed"
ARCHIVE_DIR = DATA_DIR / "archive"
ENV_FILE = DATA_DIR / ".env"
SETTINGS_FILE = DATA_DIR / "settings.json"

MODELS_DIR = SUPPORT_DIR / "models"
GPU_DIR = SUPPORT_DIR / "gpu"
LOG_FILE = SUPPORT_DIR / "mojidori.log"
INSTANCE_FILE = SUPPORT_DIR / "running.json"


def ensure_dirs() -> None:
    for folder in (QUEUE_DIR, PROCESSED_DIR, ARCHIVE_DIR):
        folder.mkdir(parents=True, exist_ok=True)


def safe_child(parent: Path, name: str):
    """Resolve `name` as a direct child of `parent`. None if it would escape."""
    if not name or name in (".", ".."):
        return None
    try:
        target = (parent / name).resolve()
    except (OSError, ValueError):
        return None
    if target.parent != parent.resolve():
        return None
    return target
