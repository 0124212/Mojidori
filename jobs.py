"""
Mojidori — the one background job the app runs at a time.

The job lives on the server, not in a browser tab: reloading the page,
closing it, or opening a second one all show the same progress, and a second
"start" while one is running is refused instead of loading a second model.
"""

import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import core

MAX_LOG_LINES = 2000


class JobManager:
    def __init__(self, processed_dir: Path, archive_dir: Optional[Path] = None,
                 transcribe: Callable = None, on_finish: Callable = None):
        self.processed_dir = processed_dir
        self.archive_dir = archive_dir
        self._transcribe = transcribe or core.transcribe_file
        self._on_finish = on_finish
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._log: List[str] = []
        self._log_base = 0
        self._weights: List[float] = []
        self._state: Dict[str, Any] = self._idle_state()

    @staticmethod
    def _idle_state() -> Dict[str, Any]:
        return {
            "id": None, "running": False, "cancelling": False,
            "started_at": None, "finished_at": None,
            "files": [], "current": None,
            "stage": None, "progress": None, "detail": "", "eta_sec": None,
            "live": "", "engine": None, "model": None,
        }

    # ── public API ──────────────────────────────────────────────────────

    @property
    def running(self) -> bool:
        with self._lock:
            return self._state["running"]

    def start(self, files: List[Path], options: Dict[str, Any],
              durations: List[Optional[float]] = None,
              processed_dir: Path = None) -> Optional[str]:
        """Start transcribing `files`. Returns the job id, or None if a job
        is already running. `durations` (seconds, None where unknown) lets the
        overall progress count a two-hour file for more than a two-minute one.
        With `processed_dir` the transcripts go there instead, and the
        originals stay where they are."""
        with self._lock:
            if self._state["running"]:
                return None
            self._cancel.clear()
            known = [d for d in (durations or []) if d and d > 0]
            typical = sum(known) / len(known) if known else 1.0
            self._weights = [(durations[i] if durations and i < len(durations)
                              and durations[i] and durations[i] > 0 else typical)
                             for i in range(len(files))]
            job_id = uuid.uuid4().hex[:12]
            self._log, self._log_base = [], 0
            self._state = self._idle_state()
            self._state.update(
                id=job_id, running=True, started_at=time.time(),
                engine=options.get("provider"), model=options.get("model_name"),
                files=[{"name": f.name, "status": "queued", "error": None,
                        "transcript": None} for f in files])
            self._thread = threading.Thread(
                target=self._run, args=(list(files), dict(options), processed_dir),
                daemon=True, name="transcribe-job")
            self._thread.start()
            return job_id

    def cancel(self) -> bool:
        with self._lock:
            if not self._state["running"]:
                return False
            self._state["cancelling"] = True
        self._cancel.set()
        self.log("[WARN] Stop requested — finishing the current step…")
        return True

    def wait(self, timeout: float = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def snapshot(self, since: int = 0) -> Dict[str, Any]:
        """Job state plus the log lines numbered `since` and later."""
        with self._lock:
            state = {k: v for k, v in self._state.items() if not k.startswith("_")}
            state["files"] = [dict(f) for f in self._state["files"]]
            start = max(since, self._log_base)
            state["log"] = self._log[start - self._log_base:]
            state["log_from"] = start
            state["log_next"] = self._log_base + len(self._log)
            weights = list(self._weights)
        state["total"] = len(state["files"])
        state["overall"] = self._overall(state, weights)
        return state

    def log(self, message: str) -> None:
        with self._lock:
            self._log.append(str(message))
            overflow = len(self._log) - MAX_LOG_LINES
            if overflow > 0:
                del self._log[:overflow]
                self._log_base += overflow

    # ── internals ───────────────────────────────────────────────────────

    # Share of one file's bar given to each stage; transcription dominates.
    _STAGE_SPAN = {"audio": (0.0, 0.05), "download": (0.05, 0.05),
                   "loading": (0.05, 0.08), "transcribing": (0.08, 0.98),
                   "saving": (0.98, 1.0)}

    def _overall(self, state: Dict[str, Any], weights: List[float]) -> float:
        files = state["files"]
        if not files:
            return 0.0
        if not state["running"]:
            return 1.0
        done = sum(w for f, w in zip(files, weights)
                   if f["status"] in ("done", "failed", "cancelled"))
        current = state["current"]
        if current is not None and files[current]["status"] == "running":
            lo, hi = self._STAGE_SPAN.get(state["stage"], (0.0, 0.0))
            done += weights[current] * (lo + (hi - lo) * (state["progress"] or 0.0))
        return min(1.0, done / sum(weights))

    def _set_status(self, stage: str, progress: Optional[float] = None,
                    detail: str = "", text: str = None) -> None:
        now = time.time()
        with self._lock:
            st = self._state
            if st["stage"] != stage:
                st["_stage_started"] = now
                st["_stage_p0"] = progress or 0.0
            st.update(stage=stage, progress=progress, detail=detail or "")
            if text:
                piece = " ".join(str(text).split())
                if piece:
                    live = st.get("live") or ""
                    st["live"] = f"{live} {piece}".strip() if live else piece
            eta = None
            if stage == "transcribing" and progress:
                elapsed = now - st.get("_stage_started", now)
                gained = progress - st.get("_stage_p0", 0.0)
                if elapsed >= 8 and gained >= 0.02:
                    eta = max(0.0, elapsed * (1.0 - progress) / gained)
            st["eta_sec"] = eta

    def _update_file(self, index: int, **fields) -> None:
        with self._lock:
            self._state["files"][index].update(fields)

    def _run(self, files: List[Path], options: Dict[str, Any],
             processed_dir: Optional[Path]) -> None:
        total = len(files)
        done = failed = 0
        try:
            self.log(f"[STEP 0/4] {total} file(s) · engine={options.get('provider')} "
                     f"· model={options.get('model_name')}")
            for i, src in enumerate(files):
                if self._cancel.is_set():
                    break
                with self._lock:
                    self._state.update(current=i, stage="audio", progress=None,
                                       detail="", eta_sec=None, live="")
                    self._state["files"][i]["status"] = "running"

                def _log(msg, _i=i, _name=src.name):
                    self.log(f"[{_i + 1}/{total} {_name}] {msg}" if total > 1 else msg)

                try:
                    result = self._transcribe(
                        src, processed_dir or self.processed_dir, progress_cb=_log,
                        status_cb=self._set_status, cancel=self._cancel, **options)
                except core.Cancelled:
                    _log("[WARN] Cancelled")
                    self._update_file(i, status="cancelled")
                    break
                except Exception as e:
                    message = core.friendly_error(e)
                    _log(f"[ERR] {e}")
                    self._update_file(i, status="failed", error=message)
                    failed += 1
                    continue

                if self.archive_dir is not None and processed_dir is None:
                    try:
                        dest = core.archive_original(src, self.archive_dir)
                        _log(f"[OK] Original archived → archive/{dest.parent.name}/{dest.name}")
                    except Exception as e:
                        _log(f"[WARN] Could not archive original: {e}")
                stats = result.get("stats", {})
                self._update_file(i, status="done",
                                  # Only transcripts in the app's own folder can be opened in it.
                                  transcript=None if processed_dir else stats.get("name", src.stem),
                                  duration_min=stats.get("duration_min"),
                                  elapsed_min=stats.get("elapsed_min"),
                                  uncertain=stats.get("uncertain", 0))
                done += 1
        finally:
            with self._lock:
                for f in self._state["files"]:
                    if f["status"] in ("queued", "running"):
                        f["status"] = "cancelled"
                cancelled = self._state["cancelling"]
                self._state.update(running=False, cancelling=False,
                                   finished_at=time.time(), current=None,
                                   stage=None, progress=None, detail="", eta_sec=None)
            if cancelled:
                self.log(f"[WARN] Stopped — {done} of {total} transcribed")
            else:
                self.log(f"[{'WARN' if failed else 'OK'}] Finished — {done} of {total} "
                         f"transcribed" + (f", {failed} failed" if failed else ""))
            if self._on_finish:
                try:
                    self._on_finish(done, failed, total, cancelled)
                except Exception:
                    pass
