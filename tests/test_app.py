import io
import json
import threading
import time

import pytest

import app as app_module
import core
import paths


def _upload(client, *names):
    data = {"files": [(io.BytesIO(b"RIFFdata"), name) for name in names]}
    return client.post("/api/upload", data=data, content_type="multipart/form-data")


def test_page_and_static_assets_load(client):
    page = client.get("/")
    assert page.status_code == 200 and b"Mojidori" in page.data
    assert b"http://" not in page.data.replace(b"http://www.w3.org", b""), "no outside resources"
    for asset in ("app.js", "app.css", "favicon.svg", "fonts/JetBrainsMono-Regular.woff2"):
        assert client.get(f"/static/{asset}").status_code == 200, asset


def test_system_reports_engines_and_defaults(client):
    info = client.get("/api/system").get_json()
    assert set(info["providers"]) == {"fast", "local", "groq", "openai"}
    assert info["settings"]["language"] == "Auto-detect"
    assert info["settings"]["quality"] == "balanced"
    assert info["languages"][0] == "Auto-detect" and len(info["languages"]) > 90


def test_upload_keeps_files_inside_the_queue(client):
    r = _upload(client, "../../evil.wav", "some/folder/talk.MP3", "notes.txt", ".env", "a<b>.m4a")
    body = r.get_json()
    assert body["saved"] == ["evil.wav", "talk.MP3", "a_b_.m4a"]
    assert [x["name"] for x in body["rejected"]] == ["notes.txt", "env"]
    assert sorted(p.name for p in paths.QUEUE_DIR.iterdir()) == ["a_b_.m4a", "evil.wav", "talk.MP3"]
    assert not (paths.DATA_DIR.parent / "evil.wav").exists()
    names = [f["name"] for f in client.get("/api/queue").get_json()]
    assert names == ["a_b_.m4a", "evil.wav", "talk.MP3"]


def test_queue_delete_and_clear(client, queue_file):
    queue_file("a.wav"), queue_file("b.wav")
    assert client.delete("/api/queue/a.wav").status_code == 200
    assert client.delete("/api/queue/a.wav").status_code == 404
    assert client.delete("/api/queue/..%2Fsettings.json").status_code == 404
    assert client.post("/api/queue/clear").get_json() == {"cleared": 1}
    assert client.get("/api/queue").get_json() == []


def test_settings_keep_only_valid_values(client):
    r = client.post("/api/settings", json={
        "quality": "best", "language": "Japanese", "timestamps": False,
        "target_dbfs": -18, "bogus": 1, "provider": "nope", "watch": "yes"})
    saved = r.get_json()
    assert saved["quality"] == "best" and saved["language"] == "Japanese"
    assert saved["timestamps"] is False and saved["target_dbfs"] == -18.0
    assert saved["provider"] == core.default_provider() and saved["watch"] is False
    assert "bogus" not in saved
    assert client.post("/api/settings", json={"target_dbfs": 5}).get_json()["target_dbfs"] == -18.0
    assert client.get("/api/settings").get_json() == saved
    assert json.loads(paths.SETTINGS_FILE.read_text())["quality"] == "best"


def test_model_falls_back_to_auto_when_engine_changes(client):
    client.post("/api/settings", json={"provider": "fast", "model": "medium"})
    assert client.get("/api/settings").get_json()["model"] == "medium"
    changed = client.post("/api/settings", json={"provider": "openai"}).get_json()
    assert changed["model"] == "auto"


def test_theme_choices(client):
    assert client.get("/api/settings").get_json()["theme"] == "system"
    assert 'data-theme="system"' in client.get("/").get_data(as_text=True)
    saved = client.post("/api/settings", json={"theme": "black"}).get_json()
    assert saved["theme"] == "black"
    assert 'data-theme="black"' in client.get("/").get_data(as_text=True)
    assert client.post("/api/settings", json={"theme": "sepia"}).get_json()["theme"] == "black"


def test_corrupt_settings_file_is_ignored(client):
    paths.SETTINGS_FILE.write_text("{not json")
    assert client.get("/api/settings").get_json()["quality"] == "balanced"


def test_transcribe_flow(client, jobs, queue_file):
    assert client.post("/api/transcribe", json={}).status_code == 400
    queue_file("talk.wav")
    started = client.post("/api/transcribe", json={"settings": {"quality": "fast"}})
    assert started.status_code == 200 and started.get_json()["status"] == "started"
    jobs.wait(5)
    status = client.get("/api/status?since=0").get_json()
    assert status["running"] is False and status["files"][0]["status"] == "done"

    library = client.get("/api/transcripts").get_json()
    assert [t["name"] for t in library] == ["talk"]
    assert library[0]["language"] == "English" and library[0]["words"] == "~3"
    assert {f["type"] for f in library[0]["files"]} == {"txt", "srt"}

    doc = client.get("/api/transcripts/talk").get_json()
    assert doc["paragraphs"][0]["text"] == "Hello there, world."

    download = client.get("/api/files/talk/talk.srt")
    assert download.status_code == 200
    assert "attachment" in download.headers["Content-Disposition"]
    download.close()
    assert client.get("/api/files/talk/..%2F..%2Fsettings.json").status_code == 404

    plain = client.get("/api/pack?folder=talk&file=talk_transcript.txt&prompt=none")
    packed = client.get("/api/pack?folder=talk&file=talk_transcript.txt&prompt=notes")
    assert b"Hello there, world." in plain.data
    assert len(packed.data) > len(plain.data) and b"# TRANSCRIPT: talk_transcript.txt" in packed.data
    assert client.get("/api/pack?folder=talk&file=talk_transcript.txt&prompt=x").status_code == 400

    assert client.delete("/api/transcripts/talk").status_code == 200
    assert client.get("/api/transcripts").get_json() == []


def test_delete_of_a_file_in_use_is_reported(client, jobs, queue_file, monkeypatch):
    queue_file("talk.wav")
    client.post("/api/transcribe", json={})
    jobs.wait(5)

    def locked(path):
        raise PermissionError(32, "The process cannot access the file", str(path))
    monkeypatch.setattr(app_module.shutil, "rmtree", locked)
    r = client.delete("/api/transcripts/talk")
    assert r.status_code == 409 and "Close any program" in r.get_json()["error"]
    assert [t["name"] for t in client.get("/api/transcripts").get_json()] == ["talk"]


def test_transcribe_can_be_limited_to_named_files(client, jobs, queue_file):
    queue_file("a.wav"), queue_file("b.wav")
    client.post("/api/transcribe", json={"files": ["b.wav"]})
    jobs.wait(5)
    assert [f["name"] for f in client.get("/api/status").get_json()["files"]] == ["b.wav"]


def test_busy_job_blocks_a_second_start_and_deletes(client, jobs, queue_file):
    queue_file("slow.wav")
    assert client.post("/api/transcribe", json={}).status_code == 200
    assert client.post("/api/transcribe", json={}).status_code == 409
    assert client.delete("/api/queue/slow.wav").status_code == 409
    assert client.post("/api/queue/clear").status_code == 409
    health = client.get("/api/health").get_json()
    assert health["app"] == "mojidori" and health["running"] is True
    assert health["data_dir"] == str(paths.DATA_DIR) and health["window"] is False
    assert client.post("/api/cancel").get_json() == {"cancelling": True}
    jobs.wait(5)
    assert client.get("/api/status").get_json()["files"][0]["status"] == "cancelled"
    assert (paths.QUEUE_DIR / "slow.wav").exists()


def test_cloud_engine_without_key_is_refused(client, queue_file, monkeypatch):
    monkeypatch.setattr(core, "engine_available", lambda provider: True)
    queue_file("a.wav")
    r = client.post("/api/transcribe", json={"settings": {"provider": "groq"}})
    assert r.status_code == 400 and r.get_json()["need_key"] == "groq"


def test_key_is_saved_only_when_it_works(client, monkeypatch):
    monkeypatch.setattr(app_module, "test_api_key", lambda provider, key: (key == "good", "checked"))
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert client.post("/api/key", json={"provider": "groq", "key": "bad"}).get_json()["ok"] is False
    assert not paths.ENV_FILE.exists()
    assert client.post("/api/key", json={"provider": "groq", "key": "a b"}).status_code == 400
    assert client.post("/api/key", json={"provider": "fast", "key": "good"}).status_code == 400
    assert client.post("/api/key", json={"provider": "groq", "key": " good\n"}).get_json()["ok"] is True
    assert paths.ENV_FILE.read_text() == "GROQ_API_KEY=good\n"
    monkeypatch.delenv("GROQ_API_KEY", raising=False)


def test_requests_from_other_sites_are_refused(client):
    evil = {"Origin": "http://evil.example"}
    assert client.post("/api/queue/clear", headers=evil).status_code == 403
    assert client.post("/api/settings", json={}, headers=evil).status_code == 403
    same = {"Origin": "http://localhost"}
    assert client.post("/api/queue/clear", headers=same).status_code == 200


def test_foreign_hostnames_are_refused_on_a_local_server(client):
    assert client.get("/api/system", headers={"Host": "evil.example"}).status_code == 403
    assert client.get("/api/system", headers={"Host": "127.0.0.1:8080"}).status_code == 200
    app_module.app.config["LOCAL_ONLY"] = False
    try:
        assert client.get("/api/system", headers={"Host": "192.168.1.5:8080"}).status_code == 200
    finally:
        app_module.app.config["LOCAL_ONLY"] = True


def test_open_folder_only_for_known_places(client, monkeypatch):
    opened = []
    monkeypatch.setattr(app_module, "_reveal", opened.append)
    assert client.post("/api/open", json={"what": "transcripts"}).status_code == 200
    assert opened == [paths.PROCESSED_DIR]
    assert client.post("/api/open", json={"what": "/etc"}).status_code == 404
    assert client.post("/api/open", json={"what": "transcript", "name": ".."}).status_code == 404


def test_port_falls_back_when_taken():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        taken = s.getsockname()[1]
        assert app_module.pick_port("127.0.0.1", taken) != taken
        assert app_module._running_copy(f"http://127.0.0.1:{taken}") is False


@pytest.fixture
def live_server():
    """The real app answering on a real port, as a second launch would find it."""
    from werkzeug.serving import make_server
    server = make_server("127.0.0.1", 0, app_module.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def _answering(health):
    """A stand-in server whose /api/health says `health`."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(health).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_second_launch_finds_the_running_copy(client, live_server, tmp_path):
    assert app_module._running_copy(live_server) is True
    for health, same in [
        ({"app": "mojidori", "data_dir": str(tmp_path)}, False),  # keeps its data elsewhere
        ({"app": "mojidori"}, True),                              # a version before data_dir
        ({"app": "something else"}, False),
        (["not", "a", "dict"], False),
    ]:
        server = _answering(health)
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            assert app_module._running_copy(url) is same, health
        finally:
            server.shutdown()
            server.server_close()


def test_second_launch_brings_the_window_forward(client, live_server, monkeypatch):
    opened, focused = [], []
    monkeypatch.setattr(app_module.webbrowser, "open", opened.append)
    monkeypatch.setattr(app_module.desktop, "focus", lambda: focused.append(1) or True)
    app_module._bring_forward(live_server)
    assert focused == [1] and opened == []
    # No window to focus (the copy runs in a browser): open a tab instead.
    monkeypatch.setattr(app_module.desktop, "focus", lambda: False)
    app_module._bring_forward(live_server)
    assert opened == [live_server]


def test_serve_hands_over_instead_of_starting_twice(client, live_server, monkeypatch, capsys):
    brought = []
    monkeypatch.setattr(app_module, "_bring_forward", brought.append)
    port = int(live_server.rsplit(":", 1)[1])
    app_module.serve("127.0.0.1", port, ui="window")  # returns instead of blocking
    assert brought == [live_server]
    assert "already running" in capsys.readouterr().out


def test_serve_without_a_window_falls_back_to_the_browser(client, monkeypatch, capsys):
    opened = []

    def no_window(url, busy, icon=None, theme="system"):
        raise app_module.desktop.WindowUnavailable("there is no display")

    monkeypatch.setattr(app_module.desktop, "open_window", no_window)
    monkeypatch.setattr(app_module.webbrowser, "open", opened.append)
    monkeypatch.setattr(app_module, "_wait_until_quit", lambda leave_when_idle: time.sleep(0.6))
    monkeypatch.setattr(app_module.desktop.Instance, "running_url", lambda self: None)
    port = app_module.pick_port("127.0.0.1", 18080)
    app_module.serve("127.0.0.1", port, ui="window")
    assert opened == [f"http://127.0.0.1:{port}"]
    assert "instead of a window (there is no display)" in capsys.readouterr().out
    assert not app_module.desktop.Instance().path.exists(), "the running note is cleared on exit"


def test_idle_exit_only_when_asked(monkeypatch):
    monkeypatch.setattr(app_module, "_last_request", time.time() - app_module.IDLE_EXIT_SEC - 5)
    monkeypatch.setattr(app_module.time, "sleep", lambda s: None)
    app_module._wait_until_quit(leave_when_idle=True)  # returns: nobody is there

    ticks = []

    def sleep(seconds):
        ticks.append(seconds)
        if len(ticks) > 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(app_module.time, "sleep", sleep)
    app_module._wait_until_quit(leave_when_idle=False)  # only Ctrl+C ends it
    assert len(ticks) == 4


def test_focus_is_refused_from_other_computers(client):
    assert client.post("/api/focus").get_json() == {"focused": False}
    assert client.post("/api/focus", environ_base={"REMOTE_ADDR": "192.168.1.9"}).status_code == 403


def test_gpu_endpoints_without_a_card(client, monkeypatch):
    monkeypatch.setattr(app_module.gpu, "device_count", lambda: 0)
    info = client.get("/api/gpu").get_json()
    assert info["present"] is False and info["ready"] is False and info["state"] == "idle"
    assert client.get("/api/system").get_json()["gpu"]["present"] is False
    assert client.post("/api/gpu/install").status_code == 400
    assert client.post("/api/gpu/cancel").status_code == 200


def test_gpu_hint_can_be_dismissed(client):
    assert client.get("/api/settings").get_json()["gpu_hint"] is True
    assert client.post("/api/settings", json={"gpu_hint": False}).get_json()["gpu_hint"] is False
    assert client.post("/api/settings", json={"gpu_hint": "no"}).get_json()["gpu_hint"] is False


def test_mixed_languages_needs_the_built_in_engine(client, queue_file, monkeypatch):
    queue_file("a.wav")
    monkeypatch.setattr(core, "engine_available", lambda provider: True)
    r = client.post("/api/transcribe",
                    json={"settings": {"provider": "local", "language": "Mixed languages"}})
    assert r.status_code == 400 and "built-in engine" in r.get_json()["error"]
