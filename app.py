#!/usr/bin/env python3
"""
Mojidori — Flask web UI.
Cross-platform: works identically on Windows, macOS, and Linux.
"""

import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, Response, abort, jsonify, render_template, request, send_file

import core
import desktop
import gpu
from core import (
    AUDIO_VIDEO_EXTENSIONS, LANGUAGES, MODEL_SIZES_GB, PROVIDERS, QUALITIES,
    get_audio_files, resolve_api_key, test_api_key,
)
from auto import AutoFolder
from jobs import JobManager
from paths import (
    APP_VERSION, ARCHIVE_DIR, DATA_DIR, ENV_FILE, FROZEN, PROCESSED_DIR, QUEUE_DIR,
    RESOURCE_DIR, SETTINGS_FILE, ensure_dirs, safe_child,
)

app = Flask(__name__,
            template_folder=str(RESOURCE_DIR / "templates"),
            static_folder=str(RESOURCE_DIR / "static"))
app.secret_key = os.urandom(24)
app.config["LOCAL_ONLY"] = True

ensure_dirs()

# Copy-with-prompt packs: id -> prompt file (allowlist, never user paths)
PROMPTS = {
    "cheat": "prompt_cheat_sheet.md",
    "notes": "prompt_condensed_notes.md",
    "summary": "prompt_descriptive_summary.md",
}

OPENAI_USD_PER_MIN = 0.006
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
VIEWABLE = {".txt", ".srt", ".vtt", ".md"}
DOWNLOADABLE = VIEWABLE | {".json"}
# Windows refuses to delete a file that another program has open.
IN_USE = "Could not delete {name}. Close any program that has it open and try again."
# With no window and no console there is nothing to close, so the app leaves
# on its own once no page has asked it anything for this long.
IDLE_EXIT_SEC = 30 * 60
_last_request = time.time()
_page_loads = 0


def _ping_when_done(done: int, failed: int, total: int, cancelled: bool) -> None:
    if total and not cancelled:
        core.maybe_ping_ntfy("Transcription done", f"{done}/{total} files transcribed")


jobs = JobManager(PROCESSED_DIR, ARCHIVE_DIR, on_finish=_ping_when_done)


# ── request guard ───────────────────────────────────────────────────────
# The server only listens on this machine, but any web page the user visits
# can still aim requests at 127.0.0.1. Refuse writes that come from another
# site, and refuse hostnames that merely resolve to this machine.

@app.before_request
def _guard():
    global _last_request
    _last_request = time.time()
    if app.config["LOCAL_ONLY"]:
        if urlparse(f"//{request.host}").hostname not in LOOPBACK_HOSTS:
            abort(403)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("Origin")
        if origin and urlparse(origin).netloc != request.host:
            abort(403)


# ── settings (saved next to the transcripts, shared by every browser) ───

def _default_settings() -> dict:
    return {
        "provider": core.default_provider(),
        "quality": "balanced",
        "model": "auto",
        "language": "Auto-detect",
        "timestamps": True,
        "segments": True,
        "normalize": True,
        "highpass": True,
        "target_dbfs": None,
        "watch": False,
        "auto": False,
        "auto_in": "",
        "auto_out": "",
        "auto_gpu_wait": True,
        "auto_hours": False,
        "auto_from": "23:00",
        "auto_to": "07:00",
        "prompt": "none",
        "gpu_hint": True,
        "theme": "system",
    }


def _clean_settings(raw: dict, base: dict) -> dict:
    """Merge `raw` into `base`, keeping only known keys with valid values."""
    out = dict(base)
    if not isinstance(raw, dict):
        return out
    if raw.get("provider") in PROVIDERS:
        out["provider"] = raw["provider"]
    if raw.get("quality") in QUALITIES:
        out["quality"] = raw["quality"]
    if raw.get("language") in LANGUAGES:
        out["language"] = raw["language"]
    if raw.get("prompt") in PROMPTS or raw.get("prompt") == "none":
        out["prompt"] = raw["prompt"]
    for key in ("timestamps", "segments", "normalize", "highpass", "watch", "gpu_hint",
                "auto", "auto_gpu_wait", "auto_hours"):
        if isinstance(raw.get(key), bool):
            out[key] = raw[key]
    for key in ("auto_in", "auto_out"):
        if isinstance(raw.get(key), str):
            # Explorer's "Copy as path" wraps the path in quotes.
            out[key] = raw[key].strip().strip('"')
    for key in ("auto_from", "auto_to"):
        if re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", str(raw.get(key))):
            out[key] = raw[key]
    if raw.get("theme") in ("system", "light", "dark", "black"):
        out["theme"] = raw["theme"]
    if "target_dbfs" in raw:
        value = raw["target_dbfs"]
        if value is None:
            out["target_dbfs"] = None
        elif isinstance(value, (int, float)) and not isinstance(value, bool) and -30 <= value <= -10:
            out["target_dbfs"] = float(value)
    if "model" in raw:
        model = raw["model"]
        out["model"] = model if model in PROVIDERS[out["provider"]]["models"] else "auto"
    elif out["model"] not in PROVIDERS[out["provider"]]["models"]:
        out["model"] = "auto"
    return out


def load_settings() -> dict:
    defaults = _default_settings()
    try:
        raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaults
    settings = _clean_settings(raw, defaults)
    if not core.engine_available(settings["provider"]):
        settings["provider"] = defaults["provider"]
        settings["model"] = "auto"
    return settings


def save_settings(changes: dict) -> dict:
    settings = _clean_settings(changes, load_settings())
    tmp = SETTINGS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    os.replace(tmp, SETTINGS_FILE)
    return settings


def _save_posted(changes: dict) -> dict:
    """Save settings sent by a page. Only this computer may choose its folders."""
    if not _is_local_request() and isinstance(changes, dict):
        changes = {k: v for k, v in changes.items() if not k.startswith("auto")}
    return save_settings(changes)


# ── what this machine can do ────────────────────────────────────────────

def _prompt_choices() -> list:
    out = [{"id": "none", "title": "Transcript only"}]
    for pid, fname in PROMPTS.items():
        title = pid
        try:
            first = (RESOURCE_DIR / fname).read_text(encoding="utf-8").splitlines()[0]
            title = first.lstrip("# ").strip() or pid
        except (OSError, IndexError):
            pass
        out.append({"id": pid, "title": title})
    return out


def _providers_info() -> dict:
    out = {}
    for pid, p in PROVIDERS.items():
        available = core.engine_available(pid)
        on_device = not p["needs_key"]
        out[pid] = {
            "label": p["label"],
            "blurb": p["blurb"],
            "needs_key": p["needs_key"],
            "available": available,
            "models": p["models"],
            "model_sizes": {m: MODEL_SIZES_GB.get(m) for m in p["models"]},
            "recommended": {q: core.recommend_model(pid, q) for q in QUALITIES},
            "key_url": p.get("key_url"),
            "key_configured": bool(resolve_api_key(pid)) if p["needs_key"] else True,
            "gpu": core.gpu_usable(pid) if (on_device and available) else False,
            "cached": [m for m in p["models"] if core.model_cached(pid, m)]
                      if (on_device and available) else p["models"],
        }
    return out


@app.route("/")
def index():
    global _page_loads
    _page_loads += 1
    return render_template("index.html", theme=load_settings()["theme"])


@app.route("/api/health")
def api_health():
    return jsonify(app="mojidori", running=jobs.running, version=APP_VERSION,
                   data_dir=str(DATA_DIR), window=desktop.window_open(),
                   page_loads=_page_loads)


@app.route("/api/focus", methods=["POST"])
def api_focus():
    """A second launch asks the copy that is already running to come forward."""
    if not _is_local_request():
        return jsonify(error="not allowed"), 403
    return jsonify(focused=desktop.focus())


@app.route("/api/system")
def api_system():
    return jsonify({
        "providers": _providers_info(),
        "languages": list(LANGUAGES.keys()),
        "qualities": list(QUALITIES),
        "prompts": _prompt_choices(),
        "settings": load_settings(),
        "ffmpeg": bool(core.find_ffmpeg()),
        "version": APP_VERSION,
        "gpu": gpu.status(),
        "data_dir": str(DATA_DIR),
        "processed_dir": str(PROCESSED_DIR),
        "openai_usd_per_min": OPENAI_USD_PER_MIN,
        "can_open_folders": _is_local_request(),
    })


@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    if request.method == "POST":
        return jsonify(_save_posted(request.get_json(silent=True) or {}))
    return jsonify(load_settings())


# ── queue ───────────────────────────────────────────────────────────────

def _upload_name(raw: str) -> str:
    """A browser-supplied filename reduced to a safe name inside queue/."""
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "_", name).strip().strip(".")
    return name


@app.route("/api/queue")
def api_queue():
    out = []
    for f in get_audio_files(QUEUE_DIR):
        done = (PROCESSED_DIR / f.stem / f"{f.stem}_transcript.txt").exists()
        _duration, recorded = core.probe_media(f)
        out.append({"name": f.name, "size": f.stat().st_size,
                    "duration_sec": _duration, "recorded": recorded, "done": done})
    return jsonify(out)


@app.route("/api/upload", methods=["POST"])
def api_upload():
    saved, rejected = [], []
    for f in request.files.getlist("files"):
        name = _upload_name(f.filename)
        if not name:
            continue
        dest = safe_child(QUEUE_DIR, name)
        if dest is None or dest.suffix.lower() not in AUDIO_VIDEO_EXTENSIONS:
            rejected.append({"name": name, "reason": "not an audio or video file"})
            continue
        partial = dest.with_name(f".{dest.name}.part")
        try:
            f.save(str(partial))
            os.replace(partial, dest)
        except OSError as e:
            partial.unlink(missing_ok=True)
            rejected.append({"name": name, "reason": str(e)})
            continue
        saved.append(name)
    return jsonify(saved=saved, rejected=rejected)


@app.route("/api/queue/<filename>", methods=["DELETE"])
def api_queue_delete(filename):
    target = safe_child(QUEUE_DIR, filename)
    if target is None or not target.is_file():
        return jsonify(error="not found"), 404
    if jobs.running:
        return jsonify(error="A transcription is running. Stop it first."), 409
    try:
        target.unlink()
    except OSError:
        return jsonify(error=IN_USE.format(name=filename)), 409
    return jsonify(deleted=filename)


@app.route("/api/queue/clear", methods=["POST"])
def api_queue_clear():
    if jobs.running:
        return jsonify(error="A transcription is running. Stop it first."), 409
    removed = 0
    for f in get_audio_files(QUEUE_DIR):
        try:
            f.unlink()
            removed += 1
        except OSError:
            pass
    return jsonify(cleared=removed)


# ── the job ─────────────────────────────────────────────────────────────

def _engine_problem(settings: dict):
    """Why these settings can't transcribe, as an error for the page, or None."""
    provider = settings["provider"]
    if not core.engine_available(provider):
        return {"error": f"{PROVIDERS[provider]['label']} is not installed."}
    if PROVIDERS[provider]["needs_key"] and not resolve_api_key(provider):
        return {"error": f"{PROVIDERS[provider]['label']} needs an API key. "
                         "Add one in Settings.", "need_key": provider}
    if LANGUAGES[settings["language"]] == core.MIXED and provider != "fast":
        return {"error": "Mixed languages only works with the built-in engine. "
                         "Switch engine in Settings, or pick one language."}
    return None


def _job_options(settings: dict) -> dict:
    provider = settings["provider"]
    return {
        "model_name": core.resolve_model(provider, settings["model"], settings["quality"]),
        "language": LANGUAGES.get(settings["language"]),
        "normalize": settings["normalize"],
        "include_timestamps": settings["timestamps"],
        "include_segments": settings["segments"],
        "provider": provider,
        "target_dbfs": settings["target_dbfs"],
        "highpass": settings["highpass"],
    }


def _start_auto(file: Path, out_dir: Path):
    settings = load_settings()
    problem = _engine_problem(settings)
    if problem:
        return None, problem["error"]
    job = jobs.start([file], _job_options(settings), processed_dir=out_dir)
    return job, None if job else "Transcribing now."


auto = AutoFolder(load_settings, lambda: jobs, _start_auto)


@app.route("/api/pick-folder", methods=["POST"])
def api_pick_folder():
    if not _is_local_request():
        abort(403)
    try:
        return jsonify(folder=desktop.pick_folder())
    except desktop.WindowUnavailable:
        return jsonify(error="Paste the folder's path into the box instead."), 409


@app.route("/api/transcribe", methods=["POST"])
def api_transcribe():
    """Start transcribing the queue. Body (all optional):
    {settings: {...changes to save first...}, files: [names to limit to]}"""
    body = request.get_json(silent=True) or {}
    settings = _save_posted(body["settings"]) if isinstance(body.get("settings"), dict) \
        else load_settings()

    problem = _engine_problem(settings)
    if problem:
        return jsonify(problem), 400

    files = get_audio_files(QUEUE_DIR)
    wanted = body.get("files")
    if isinstance(wanted, list):
        files = [f for f in files if f.name in set(wanted)]
    if not files:
        return jsonify(error="Add an audio or video file first."), 400

    options = _job_options(settings)
    job_id = jobs.start(files, options, durations=[core.probe_duration(f) for f in files])
    if job_id is None:
        return jsonify(error="A transcription is already running."), 409
    return jsonify(status="started", job=job_id, model=options["model_name"])


@app.route("/api/cancel", methods=["POST"])
def api_cancel():
    # Otherwise the recording that was just stopped would start again by itself.
    if auto.job and jobs.running and jobs.snapshot()["id"] == auto.job:
        save_settings({"auto": False})
    return jsonify(cancelling=jobs.cancel())


@app.route("/api/status")
def api_status():
    try:
        since = max(0, int(request.args.get("since", 0)))
    except ValueError:
        since = 0
    return jsonify({**jobs.snapshot(since),
                    "auto": {**auto.status, "on": load_settings()["auto"]}})


# ── transcripts ─────────────────────────────────────────────────────────

def _transcript_file(folder: Path):
    main = folder / f"{folder.name}_transcript.txt"
    if main.is_file():
        return main
    return next(iter(sorted(folder.glob("*_transcript.txt"))), None)


def _transcript_files(folder: Path) -> list:
    files = [f for f in folder.iterdir() if f.is_file() and f.suffix.lower() in VIEWABLE]
    files.sort(key=lambda f: (0 if f.name.endswith("_transcript.txt") else 1, f.name.lower()))
    return [{"name": f.name, "type": f.suffix.lower().lstrip("."), "size": f.stat().st_size}
            for f in files]


@app.route("/api/transcripts")
def api_transcripts():
    out = []
    for folder in PROCESSED_DIR.iterdir():
        if not folder.is_dir():
            continue
        txt = _transcript_file(folder)
        if txt is None:
            continue
        meta = core.read_transcript_meta(txt)
        modified = txt.stat().st_mtime
        out.append({
            "name": folder.name,
            "file": txt.name,
            "modified": modified,
            "recorded": core.recorded_epoch(meta, modified),
            "duration": meta.get("duration"),
            "words": meta.get("words"),
            "language": meta.get("language"),
            "verify": meta.get("verify"),
            "files": _transcript_files(folder),
        })
    out.sort(key=lambda t: t["recorded"], reverse=True)
    return jsonify(out)


@app.route("/api/transcripts/<name>", methods=["GET", "DELETE"])
def api_transcript(name):
    folder = safe_child(PROCESSED_DIR, name)
    if folder is None or not folder.is_dir():
        return jsonify(error="not found"), 404
    if request.method == "DELETE":
        if jobs.running:
            return jsonify(error="A transcription is running. Stop it first."), 409
        try:
            shutil.rmtree(folder)
        except OSError:
            return jsonify(error=IN_USE.format(name=name)), 409
        return jsonify(deleted=name)
    txt = _transcript_file(folder)
    if txt is None:
        return jsonify(error="not found"), 404
    text = txt.read_text(encoding="utf-8", errors="replace")
    parsed = core.parse_transcript(text)
    modified = txt.stat().st_mtime
    parsed.update(name=folder.name, file=txt.name, modified=modified,
                  recorded=core.recorded_epoch(parsed.get("meta") or {}, modified),
                  files=_transcript_files(folder))
    return jsonify(parsed)


@app.route("/api/files/<name>/<filename>")
def api_transcript_download(name, filename):
    folder = safe_child(PROCESSED_DIR, name)
    target = safe_child(folder, filename) if folder is not None else None
    if target is None or not target.is_file() or target.suffix.lower() not in DOWNLOADABLE:
        return jsonify(error="not found"), 404
    return send_file(target, as_attachment=True, download_name=target.name)


@app.route("/api/pack")
def api_pack():
    """Combined copy pack: prompt template + transcript, ready to paste into AI."""
    folder = safe_child(PROCESSED_DIR, request.args.get("folder", ""))
    target = safe_child(folder, request.args.get("file", "")) if folder is not None else None
    prompt = request.args.get("prompt", "none")
    if target is None or target.suffix != ".txt" or not target.is_file():
        return jsonify(error="not found"), 404
    text = target.read_text(encoding="utf-8", errors="replace")

    if prompt != "none":
        fname = PROMPTS.get(prompt)
        if not fname:
            return jsonify(error="unknown prompt"), 400
        pfile = RESOURCE_DIR / fname
        if not pfile.is_file():
            return jsonify(error="prompt missing"), 404
        text = (pfile.read_text(encoding="utf-8").rstrip()
                + f"\n\n---\n\n# TRANSCRIPT: {target.name}\n\n" + text)
    return Response(text, mimetype="text/plain")


# ── folders ─────────────────────────────────────────────────────────────

def _is_local_request() -> bool:
    return (request.remote_addr or "") in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def _reveal(folder: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(folder))  # noqa: S606 — a folder we own
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(folder)])
    else:
        subprocess.Popen(["xdg-open", str(folder)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@app.route("/api/open", methods=["POST"])
def api_open():
    """Show one of the app's own folders in the file manager."""
    if not _is_local_request():
        return jsonify(error="Folders can only be opened on the computer running Mojidori."), 403
    body = request.get_json(silent=True) or {}
    what = body.get("what")
    if what == "transcript":
        folder = safe_child(PROCESSED_DIR, body.get("name", ""))
    else:
        folder = {"transcripts": PROCESSED_DIR, "queue": QUEUE_DIR,
                  "archive": ARCHIVE_DIR}.get(what)
    if folder is None or not folder.is_dir():
        return jsonify(error="not found"), 404
    try:
        _reveal(folder)
    except OSError as e:
        return jsonify(error=f"Could not open the folder: {e}", path=str(folder)), 500
    return jsonify(opened=str(folder))


# ── API keys ────────────────────────────────────────────────────────────

@app.route("/api/key", methods=["POST"])
def api_key_save():
    """Check a cloud API key and, if it works, save it to .env (chmod 600).
    Body: {provider, key}."""
    body = request.get_json(silent=True) or {}
    provider = body.get("provider")
    key = (body.get("key") or "").strip()
    if provider not in PROVIDERS or not PROVIDERS[provider]["needs_key"]:
        return jsonify(ok=False, message="Unknown provider."), 400
    if not key or re.search(r"\s", key):
        return jsonify(ok=False, message="Paste the key first (no spaces or line breaks)."), 400
    ok, message = test_api_key(provider, key)
    if not ok:
        return jsonify(ok=False, message=message)

    env_var = PROVIDERS[provider]["env_var"]
    lines = []
    if ENV_FILE.exists():
        lines = [l for l in ENV_FILE.read_text(encoding="utf-8").splitlines()
                 if not l.startswith(env_var + "=")]
    lines.append(f"{env_var}={key}")
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(ENV_FILE, 0o600)
    except OSError:
        pass
    os.environ[env_var] = key  # live for this process too
    return jsonify(ok=True, message=message)


@app.route("/api/key/test", methods=["POST"])
def api_key_test():
    """Check the saved key (or one passed in). Body: {provider, key?}."""
    body = request.get_json(silent=True) or {}
    provider = body.get("provider")
    if provider not in PROVIDERS:
        return jsonify(ok=False, message="Unknown provider."), 400
    key = (body.get("key") or "").strip() or resolve_api_key(provider)
    if not key:
        return jsonify(ok=False, message="No key saved yet.")
    ok, message = test_api_key(provider, key)
    return jsonify(ok=ok, message=message)


# ── graphics card ───────────────────────────────────────────────────────

@app.route("/api/gpu")
def api_gpu():
    return jsonify(gpu.status())


@app.route("/api/gpu/install", methods=["POST"])
def api_gpu_install():
    """Fetch the NVIDIA library the built-in engine needs to use the card."""
    if not gpu.package():
        return jsonify(error="There is no graphics card download for this kind of computer."), 400
    if gpu.device_count() < 1:
        return jsonify(error="No NVIDIA graphics card was found on this computer."), 400
    gpu.installer.start()
    return jsonify(gpu.status())


@app.route("/api/gpu/retry", methods=["POST"])
def api_gpu_retry():
    """Give a card that failed during a transcription another chance."""
    gpu.forget()
    return jsonify(gpu.status())


@app.route("/api/gpu/cancel", methods=["POST"])
def api_gpu_cancel():
    gpu.installer.cancel()
    return jsonify(gpu.status())


@app.route("/api/gpu/remove", methods=["POST"])
def api_gpu_remove():
    if jobs.running:
        return jsonify(error="A transcription is running. Stop it first."), 409
    if not gpu.installer.remove():
        return jsonify(error="The download is still running. Cancel it first."), 409
    return jsonify(gpu.status())


# ── server ──────────────────────────────────────────────────────────────

def _running_copy(url: str) -> bool:
    """Is a copy of this app, using the same data folder, answering at `url`?"""
    try:
        with urllib.request.urlopen(f"{url}/api/health", timeout=1.5) as r:
            health = json.loads(r.read().decode("utf-8"))
    except Exception:
        return False
    if not isinstance(health, dict) or health.get("app") != "mojidori":
        return False
    theirs = health.get("data_dir")
    return theirs is None or Path(theirs) == DATA_DIR


def _bring_forward(url: str) -> None:
    """Show the copy that is already running: its window, else a browser tab."""
    try:
        ask = urllib.request.Request(f"{url}/api/focus", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(ask, timeout=5) as r:
            if json.loads(r.read().decode("utf-8")).get("focused"):
                return
    except Exception:
        pass
    webbrowser.open(url)


def _port_free(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        if sys.platform != "win32":
            # Match the server: a port we just stopped using is free again.
            # (On Windows this option would let us bind a port that is in use.)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def pick_port(host: str, wanted: int) -> int:
    """`wanted` if it is free, else the next free port after it."""
    for port in range(wanted, wanted + 50):
        if _port_free(host, port):
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def _quit_on_sigterm() -> None:
    """Being told to stop (logout, `kill`) is a normal way to quit: tidy up."""
    def handler(signum, frame):
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, handler)
    except (ValueError, OSError, AttributeError):  # not the main thread, or no such signal
        pass


def _wait_until_quit(leave_when_idle: bool) -> None:
    """Block until Ctrl+C, or (with nothing to close) until nobody is using the app."""
    _quit_on_sigterm()
    try:
        while True:
            time.sleep(1)
            if leave_when_idle and not jobs.running and not gpu.installer.busy \
                    and time.time() - _last_request > IDLE_EXIT_SEC:
                print("  Nobody has used Mojidori for a while; closing.")
                return
    except KeyboardInterrupt:
        print("\n  Bye.")


def serve(host: str = "127.0.0.1", port: int = 8080, ui: str = "window") -> None:
    """Run the app until the user quits.

    ui="window"   the app in its own window; closing it quits. Falls back to
                  the browser on a computer with no web view.
    ui="browser"  a tab in the default browser; Ctrl+C in the console quits.
    ui="none"     just the server.

    If Mojidori is already running with the same data folder, that copy is
    brought to the front instead of starting a second one."""
    from werkzeug.serving import make_server

    browser_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    instance = desktop.Instance()
    for url in dict.fromkeys(filter(None, [instance.running_url(),
                                           f"http://{browser_host}:{port}"])):
        if _running_copy(url):
            print(f"  Mojidori is already running at {url}")
            if ui != "none":
                _bring_forward(url)
            return

    chosen = pick_port(host, port)
    if chosen != port:
        print(f"  Port {port} is in use by another program — using {chosen} instead.")
    app.config["LOCAL_ONLY"] = host in LOOPBACK_HOSTS
    gpu.tidy()
    auto.start_thread()
    # Looking for a GPU can take seconds; do it now rather than on the first
    # page load.
    threading.Thread(target=_providers_info, daemon=True).start()
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server = make_server(host, chosen, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True, name="web-server").start()

    url = f"http://{browser_host}:{chosen}"
    instance.claim(url)
    print(f"  Mojidori is running at {url}")
    print(f"  Transcripts are saved in {PROCESSED_DIR}")
    print()
    try:
        if ui == "window":
            try:
                desktop.open_window(url, busy=lambda: jobs.running,
                                    icon=RESOURCE_DIR / "static" / "icon.png",
                                    theme=load_settings()["theme"])
                return
            except desktop.WindowUnavailable as e:
                print(f"  Opening in the web browser instead of a window ({e}).")
                ui = "browser"
        if ui == "browser":
            threading.Timer(0.3, lambda: webbrowser.open(url)).start()
        console = desktop.has_console() and sys.stdout.isatty()
        if console:
            print("  Keep this window open while you use the app. Close it to quit.")
            print()
        _wait_until_quit(leave_when_idle=FROZEN and ui == "browser" and not console)
    finally:
        instance.release()
        gpu.installer.cancel()
        if jobs.running:
            # Give the job a moment to stop and tidy up its half-written files.
            jobs.cancel()
            jobs.wait(8)
        server.shutdown()
        server.server_close()
        if jobs.running:
            # The engine is deep in a calculation it cannot be called back
            # from; leave without waiting for it.
            for stream in (sys.stdout, sys.stderr):
                try:
                    stream.flush()
                except Exception:
                    pass
            os._exit(0)


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Mojidori Web UI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    print("\n  Mojidori\n  ────────────────────────────────")
    serve(args.host, args.port, ui="none" if args.no_browser else "browser")


if __name__ == "__main__":
    main()
