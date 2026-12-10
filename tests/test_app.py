import io
import json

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
    assert client.get("/api/health").get_json() == {"app": "mojidori", "running": True}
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
        assert app_module._is_mojidori("127.0.0.1", taken) is False
