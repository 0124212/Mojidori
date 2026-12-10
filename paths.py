"""
Mojidori — where things live.

RESOURCE_DIR  read-only files shipped with the app (templates, static, prompts)
DATA_DIR      everything the user owns (queue/, processed/, archive/, .env, settings)

Running from source, both are the project folder. In the packaged app the
resources sit inside the bundle, and the data folder sits next to the
executable so transcripts are easy to find. If that spot is read-only
(Program Files, a mounted disk image) the data folder moves to ~/Mojidori.
Set MOJIDORI_HOME to put it anywhere else.
"""

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))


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


def _data_dir() -> Path:
    override = os.environ.get("MOJIDORI_HOME", "").strip()
    if override:
        folder = Path(override).expanduser().resolve()
        folder.mkdir(parents=True, exist_ok=True)
        return folder
    if not FROZEN:
        return Path(__file__).parent.resolve()
    beside_exe = Path(sys.executable).parent.resolve()
    if _writable(beside_exe):
        return beside_exe
    home = Path.home() / "Mojidori"
    home.mkdir(parents=True, exist_ok=True)
    return home


RESOURCE_DIR = _resource_dir()
DATA_DIR = _data_dir()

QUEUE_DIR = DATA_DIR / "queue"
PROCESSED_DIR = DATA_DIR / "processed"
ARCHIVE_DIR = DATA_DIR / "archive"
ENV_FILE = DATA_DIR / ".env"
SETTINGS_FILE = DATA_DIR / "settings.json"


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
