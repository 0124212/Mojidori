import pytest

import app as app_module
import core
import gpu
import paths
from auto import AutoFolder, in_hours


@pytest.fixture
def setup(client, jobs, tmp_path, monkeypatch):
    src, out = tmp_path / "in", tmp_path / "out"
    src.mkdir(), out.mkdir()
    load = {"percent": 10, "free_mb": 12000}
    monkeypatch.setattr(gpu, "describe", lambda: {"name": "RTX", "vram_mb": 12288})
    monkeypatch.setattr(gpu, "load", lambda: dict(load) if load else None)
    monkeypatch.setattr(core, "gpu_usable", lambda provider="fast": True)
    monkeypatch.setattr(core, "engine_available", lambda provider: provider == "fast")
    auto = AutoFolder(app_module.load_settings, lambda: jobs, app_module._start_auto)
    monkeypatch.setattr(app_module, "auto", auto)
    client.post("/api/settings", json={"auto": True, "auto_in": f'"{src}"', "auto_out": str(out)})
    clock = [1000.0]

    def run(seconds):
        for _ in range(int(seconds / 5)):
            auto.tick(clock[0])
            jobs.wait(0.05)
            clock[0] += 5
    return src, out, load, auto, run


def done(out, name):
    return (out / name / f"{name}_transcript.txt").exists()


def test_transcribes_once_settled_and_calm_and_keeps_the_original(setup, jobs):
    src, out, _, auto, run = setup
    (src / "a.wav").write_bytes(b"RIFF")
    run(120)
    assert not done(out, "a") and "GPU is free" in auto.status["message"]
    run(60)
    assert done(out, "a") and (src / "a.wav").exists()
    assert not list(paths.PROCESSED_DIR.iterdir())
    first = jobs.snapshot()["id"]
    run(400)
    assert jobs.snapshot()["id"] == first, "a finished recording is not done again"


def test_waits_while_the_gpu_is_busy_or_full(setup):
    src, out, load, auto, run = setup
    (src / "a.wav").write_bytes(b"RIFF")
    load["percent"] = 90
    run(400)
    assert not done(out, "a") and "GPU at 90%" in auto.status["message"]
    assert auto.status["waiting"] == 1
    load.update(percent=5, free_mb=500)
    run(400)
    assert not done(out, "a") and "memory" in auto.status["message"]
    load["free_mb"] = 12000
    run(60)
    load["percent"] = 90  # a game starts during the calm spell
    run(20)
    load["percent"] = 5
    run(100)
    assert not done(out, "a")
    run(60)
    assert done(out, "a")


def test_waits_when_the_driver_will_not_answer(setup):
    src, out, load, auto, run = setup
    (src / "a.wav").write_bytes(b"RIFF")
    load.clear()
    run(400)
    assert not done(out, "a")


def test_gpu_wait_can_be_switched_off(setup, client):
    src, out, load, _, run = setup
    load["percent"] = 100
    client.post("/api/settings", json={"auto_gpu_wait": False})
    (src / "a.wav").write_bytes(b"RIFF")
    run(50)
    assert done(out, "a")


def test_a_recording_still_being_written_is_left_alone(setup):
    src, out, _, _, run = setup
    for i in range(1, 30):
        (src / "a.wav").write_bytes(b"x" * i)
        run(10)
    assert not done(out, "a")


def test_a_failure_is_shown_and_not_retried_until_the_file_changes(setup, jobs):
    src, out, _, auto, run = setup
    (src / "broken.wav").write_bytes(b"RIFF")
    (src / "c.wav").write_bytes(b"RIFF")
    run(400)
    assert done(out, "c"), "the next recording still gets its turn"
    assert "no audio track" in auto.status["failed"]["broken.wav"]
    last = jobs.snapshot()["id"]
    run(400)
    assert jobs.snapshot()["id"] == last
    (src / "broken.wav").write_bytes(b"RIFF again")
    run(400)
    assert jobs.snapshot()["id"] != last


def test_stop_switches_it_off_and_on_again_retries(setup, client, jobs):
    src, _, _, auto, run = setup
    (src / "slow.wav").write_bytes(b"RIFF")
    run(170)
    assert jobs.running
    client.post("/api/cancel")
    jobs.wait(5)
    status = client.get("/api/status").get_json()
    assert status["auto"]["on"] is False
    first = status["id"]
    run(400)
    assert jobs.snapshot()["id"] == first
    client.post("/api/settings", json={"auto": True})
    run(200)
    assert jobs.snapshot()["id"] != first


def test_missing_folders_are_reported(setup, client, tmp_path):
    _, _, _, auto, run = setup
    client.post("/api/settings", json={"auto_in": str(tmp_path / "gone")})
    run(5)
    assert "Can't find the folder" in auto.status["message"]
    client.post("/api/settings", json={"auto_in": ""})
    run(5)
    assert "Choose both folders" in auto.status["message"]


def test_only_this_computer_can_choose_folders(client):
    changed = client.post("/api/settings", json={"auto": True, "auto_in": "C:/x", "quality": "best"},
                          environ_base={"REMOTE_ADDR": "192.168.1.9"}).get_json()
    assert changed["auto"] is False and changed["auto_in"] == "" and changed["quality"] == "best"
    assert client.post("/api/pick-folder").status_code == 409


def test_gpu_load_reads_the_driver(monkeypatch):
    class Result:
        stdout = "37, 9000\n"
    monkeypatch.setattr(gpu.subprocess, "run", lambda *a, **k: Result)
    assert gpu.load() == {"percent": 37, "free_mb": 9000}
    Result.stdout = "[N/A], 9000\n"
    assert gpu.load() is None


def test_hours_may_run_past_midnight():
    assert in_hours("23:00", "23:00", "07:00") and in_hours("06:59", "23:00", "07:00")
    assert not in_hours("07:00", "23:00", "07:00") and not in_hours("12:00", "23:00", "07:00")
    assert in_hours("10:00", "09:00", "17:00") and not in_hours("17:00", "09:00", "17:00")
    assert in_hours("12:00", "08:00", "08:00"), "the same time twice means all day"


def test_recordings_queue_until_the_chosen_hours(setup, client, monkeypatch):
    src, out, _, auto, run = setup
    clock = ["12:00"]
    monkeypatch.setattr("auto.time.strftime", lambda *a: clock[0])
    saved = client.post("/api/settings", json={"auto_hours": True, "auto_from": "22:30", "auto_to": "25:00"}).get_json()
    assert saved["auto_from"] == "22:30" and saved["auto_to"] == "07:00"
    (src / "a.wav").write_bytes(b"RIFF")
    (src / "b.wav").write_bytes(b"RIFF")
    run(400)
    assert auto.status["message"] == "Waiting until 22:30." and auto.status["waiting"] == 2
    clock[0] = "22:30"
    run(400)
    assert done(out, "a") and done(out, "b")
