"""End-to-end check of a real copy of Mojidori, built or from source.

Starts the app the way a user would, uploads one recording, transcribes it
with the smallest model and checks the words that come back. Used by CI on
every platform the app is built for; not collected by pytest.

    python tests/smoke_app.py --audio jfk.flac --expect country -- dist/Mojidori/Mojidori
    python tests/smoke_app.py --audio jfk.flac --expect country -- python start.py
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(base: str, path: str, payload=None, raw: bytes = None, content_type: str = None):
    headers = {}
    data = raw
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        content_type = "application/json"
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(base + path, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{path} answered {e.code}: {e.read().decode('utf-8', 'replace')}")


def upload(base: str, audio: Path):
    boundary = uuid.uuid4().hex
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="files"; '
            f'filename="{audio.name}"\r\nContent-Type: application/octet-stream\r\n\r\n'
            ).encode("utf-8") + audio.read_bytes() + f"\r\n--{boundary}--\r\n".encode("utf-8")
    return call(base, "/api/upload", raw=body,
                content_type=f"multipart/form-data; boundary={boundary}")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):  # the log is UTF-8; a Windows pipe is not
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio", required=True, type=Path)
    parser.add_argument("--expect", required=True, help="a word the transcript must contain")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("command", nargs="+", help="how to start Mojidori")
    args = parser.parse_args()

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    home = tempfile.mkdtemp(prefix="mojidori-smoke-")
    support = tempfile.mkdtemp(prefix="mojidori-smoke-support-")
    env = dict(os.environ, MOJIDORI_HOME=home, MOJIDORI_SUPPORT=support,
               PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen(args.command + ["--no-browser", "--port", str(port)], env=env)
    try:
        deadline = time.time() + args.timeout
        while True:
            if proc.poll() is not None:
                raise SystemExit(f"Mojidori exited early with code {proc.returncode}")
            try:
                if call(base, "/api/health").get("app") == "mojidori":
                    break
            except (OSError, SystemExit):
                pass
            if time.time() > deadline:
                raise SystemExit("Mojidori did not start in time")
            time.sleep(1)

        system = call(base, "/api/system")
        assert system["ffmpeg"], "FFmpeg was not found"
        assert system["providers"]["fast"]["available"], "the built-in engine is missing"
        assert Path(system["data_dir"]).samefile(home), system["data_dir"]
        for asset in ("/", "/static/app.js", "/static/app.css"):
            with urllib.request.urlopen(base + asset, timeout=30) as r:
                assert r.status == 200 and r.read(), asset

        saved = upload(base, args.audio)
        assert saved["saved"] == [args.audio.name], saved
        started = call(base, "/api/transcribe", {"settings": {"provider": "fast", "model": "tiny"}})
        assert started["model"] == "tiny", started

        status = {}
        while time.time() < deadline:
            status = call(base, "/api/status")
            if not status["running"]:
                break
            time.sleep(2)
        print("\n".join(status.get("log", [])))
        assert status and not status["running"], "transcription did not finish in time"
        result = status["files"][0]
        assert result["status"] == "done", result

        doc = call(base, f"/api/transcripts/{result['transcript']}")
        text = " ".join(p["text"] for p in doc["paragraphs"])
        print(f"\nTranscript: {text}")
        assert args.expect.lower() in text.lower(), f"'{args.expect}' not in the transcript"
        names = {f["name"] for f in doc["files"]}
        stem = result["transcript"]
        assert {f"{stem}_transcript.txt", f"{stem}.srt", f"{stem}.vtt"} <= names, names
        print("\nSmoke test passed.")
        return 0
    except BaseException:
        # The windowed build has no console; what it printed is in its log.
        log = Path(support) / "mojidori.log"
        if log.is_file():
            print(f"\n--- {log} ---\n{log.read_text(encoding='utf-8', errors='replace')}")
        raise
    finally:
        proc.terminate()
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
