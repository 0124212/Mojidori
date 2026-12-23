import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Must be set before `paths` is imported: every test run gets its own data folder.
os.environ["MOJIDORI_HOME"] = tempfile.mkdtemp(prefix="mojidori-tests-")
os.environ["MOJIDORI_SUPPORT"] = tempfile.mkdtemp(prefix="mojidori-tests-support-")
for var in ("GROQ_API_KEY", "OPENAI_API_KEY", "NTFY_TOPIC"):
    os.environ.pop(var, None)

import pytest  # noqa: E402

import app as app_module  # noqa: E402
import core  # noqa: E402
import paths  # noqa: E402
from jobs import JobManager  # noqa: E402


def fake_transcribe(src, processed_dir, progress_cb=None, status_cb=None, cancel=None, **options):
    """Stands in for the speech engine: writes a real transcript file, fast."""
    if "broken" in src.name:
        raise RuntimeError(f"Could not read {src.name}: it has no audio track.")
    status_cb("transcribing", 0.5, "00:00:05 of 00:00:10", "Hello there, world.")
    if "slow" in src.name:
        cancel.wait(10)
    core._check_cancel(cancel)
    folder = processed_dir / src.stem
    folder.mkdir(parents=True, exist_ok=True)
    result = {"language": "en", "duration": 10.0,
              "segments": [{"start": 0.0, "end": 10.0, "text": " Hello there, world."}]}
    text = core.format_transcript(result, title=src.stem, meta={"engine": "fast small"})
    (folder / f"{src.stem}_transcript.txt").write_text(text, encoding="utf-8")
    (folder / f"{src.stem}.srt").write_text("1\n", encoding="utf-8")
    progress_cb("[OK] Saved")
    return {"stats": {"name": src.stem, "duration_min": 0.2, "elapsed_min": 0.0, "uncertain": 0}}


@pytest.fixture
def data_dirs():
    for folder in (paths.QUEUE_DIR, paths.PROCESSED_DIR, paths.ARCHIVE_DIR):
        shutil.rmtree(folder, ignore_errors=True)
    for f in (paths.SETTINGS_FILE, paths.ENV_FILE):
        f.unlink(missing_ok=True)
    paths.ensure_dirs()
    return paths


@pytest.fixture
def jobs(data_dirs, monkeypatch):
    manager = JobManager(paths.PROCESSED_DIR, paths.ARCHIVE_DIR, transcribe=fake_transcribe)
    monkeypatch.setattr(app_module, "jobs", manager)
    yield manager
    manager.cancel()
    manager.wait(5)


@pytest.fixture
def client(jobs):
    app_module.app.config.update(TESTING=True, LOCAL_ONLY=True)
    return app_module.app.test_client()


@pytest.fixture
def queue_file(data_dirs):
    def make(name, content=b"RIFF"):
        path = paths.QUEUE_DIR / name
        path.write_bytes(content)
        return path
    return make
