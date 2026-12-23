"""
Mojidori — transcribes recordings that land in a folder, when the GPU is free.
"""

import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import core
import gpu

TICK_SEC = 5
SETTLED_SEC = 30      # a recording unchanged for this long has finished copying
CALM_SEC = 120        # how long the GPU must stay free
BUSY_PERCENT = 40     # an ordinary desktop idles at 10-36%


def in_hours(clock: str, start: str, end: str) -> bool:
    """Whether HH:MM `clock` is in the span, which may run past midnight."""
    if start <= end:
        return start <= clock < end or start == end
    return clock >= start or clock < end


class AutoFolder:
    """`start(file, out_dir)` returns (job id, None) or (None, why not)."""

    def __init__(self, settings: Callable, jobs: Callable, start: Callable):
        self._settings, self._jobs, self._start = settings, jobs, start
        self.job: Optional[str] = None
        self._reset()

    def _reset(self) -> None:
        self._seen: Dict[Path, tuple] = {}    # file -> (signature, when first seen so)
        self._tried: Dict[Path, tuple] = {}   # file -> signature it was started with
        self._loads: List[int] = []
        self._calm_since = self._last_look = float("-inf")
        self.status: Dict[str, Any] = {"message": "", "waiting": 0, "failed": {}}

    def run(self) -> None:
        while True:
            try:
                self.tick(time.monotonic())
            except Exception as e:  # keep watching whatever happens to one look
                self._say(f"Something went wrong: {e}")
            time.sleep(TICK_SEC)

    def start_thread(self) -> None:
        threading.Thread(target=self.run, daemon=True, name="auto-folder").start()

    def _say(self, message: str, waiting: int = 0) -> None:
        self.status = {**self.status, "message": message, "waiting": waiting}

    def tick(self, now: float) -> None:
        s = self._settings()
        if not s["auto"]:
            self._reset()
            return
        self._note_failure()
        if not s["auto_in"] or not s["auto_out"]:
            return self._say("Choose both folders to begin.")
        folder, out = Path(s["auto_in"]), Path(s["auto_out"])
        for f in (folder, out):
            if not f.is_absolute() or not f.is_dir():
                return self._say(f"Can't find the folder {f}")
        try:
            pending = self._pending(folder, out)
            ready = [f for f in pending if self._settled(f, now)]
        except OSError as e:
            return self._say(f"Can't read the folder: {e}")
        count = len(pending)
        if self._jobs().running:
            return self._say("Transcribing now.", count)
        if not pending:
            return self._say("Up to date. New recordings start on their own.")
        if not ready:
            return self._say("Checking that new recordings have finished copying.", count)
        if s["auto_hours"] and not in_hours(time.strftime("%H:%M"), s["auto_from"], s["auto_to"]):
            return self._say(f"Waiting until {s['auto_from']}.", count)
        if s["auto_gpu_wait"]:
            wait = self._gpu_wait(s, now)
            if wait:
                return self._say(wait, count)
        f = ready[0]
        job, problem = self._start(f, out)
        if job is None:
            return self._say(problem, count)
        self.job = job
        self._tried[f] = self._seen[f][0]
        self._loads, self._calm_since = [], float("-inf")
        self._say("Transcribing now.", count - 1)

    def _pending(self, folder: Path, out: Path) -> List[Path]:
        files = []
        for f in core.get_audio_files(folder):
            try:
                st = f.stat()
            except OSError:  # gone again
                continue
            signature = (st.st_size, st.st_mtime_ns)
            if (out / f.stem / f"{f.stem}_transcript.txt").exists() \
                    or self._tried.get(f) == signature:
                continue
            if f not in self._seen or self._seen[f][0] != signature:
                self._seen[f] = (signature, None)
            files.append(f)
        return files

    def _settled(self, f: Path, now: float) -> bool:
        signature, since = self._seen[f]
        if since is None:
            self._seen[f] = (signature, now)
            return False
        if not signature[0] or now - since < SETTLED_SEC:
            return False
        try:
            with open(f, "rb"):  # Windows refuses while another program is still copying it
                return True
        except OSError:
            return False

    def _gpu_wait(self, s: Dict[str, Any], now: float) -> Optional[str]:
        """Why to keep waiting, or None to go ahead."""
        if not gpu.describe()["name"]:
            return None  # no NVIDIA card: nothing to wait for
        load = gpu.load()
        if load is None:
            self._calm_since = float("-inf")
            return "Waiting: can't read how busy the GPU is."
        if now - self._last_look > 6 * TICK_SEC:  # stopped looking, or the computer slept
            self._loads, self._calm_since = [], float("-inf")
        self._last_look = now
        # Averaging three looks lets a lone spike from the desktop pass.
        self._loads = (self._loads + [load["percent"]])[-3:]
        average = sum(self._loads) / len(self._loads)
        need = 0
        if core.gpu_usable(s["provider"]):
            model = core.resolve_model(s["provider"], s["model"], s["quality"])
            need = core.GPU_MODEL_MB.get(model, 2000)
        if average >= BUSY_PERCENT or load["free_mb"] < need:
            self._calm_since = float("-inf")
            return (f"Waiting: GPU at {average:.0f}%." if average >= BUSY_PERCENT
                    else "Waiting: not enough free GPU memory.")
        if self._calm_since == float("-inf"):
            self._calm_since = now
        left = CALM_SEC - (now - self._calm_since)
        return f"GPU is free. Starting in {left:.0f} seconds if it stays that way." if left > 0 else None

    def _note_failure(self) -> None:
        if self.job is None:
            return
        snap = self._jobs().snapshot()
        if snap["id"] == self.job and snap["running"]:
            return
        if snap["id"] == self.job:
            for f in snap["files"]:
                if f["error"]:
                    self.status["failed"][f["name"]] = f["error"]
                else:
                    self.status["failed"].pop(f["name"], None)
        self.job = None
