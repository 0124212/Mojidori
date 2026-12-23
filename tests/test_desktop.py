import json
import os
import sys

import pytest

import desktop
import paths


def test_instance_note_names_the_running_copy(tmp_path):
    note = desktop.Instance(tmp_path / "running.json")
    assert note.running_url() is None
    note.claim("http://127.0.0.1:8080")
    assert note.running_url() == "http://127.0.0.1:8080"
    note.release()
    assert not note.path.exists() and note.running_url() is None


def test_instance_note_from_another_data_folder_is_ignored(tmp_path):
    path = tmp_path / "running.json"
    path.write_text(json.dumps({"url": "http://127.0.0.1:8080", "pid": 1,
                                "data_dir": str(tmp_path / "other")}), encoding="utf-8")
    note = desktop.Instance(path)
    assert note.running_url() is None
    note.release()
    assert path.exists(), "a note left by another copy is not ours to remove"


@pytest.mark.parametrize("content", ["", "not json", "[]", '{"url": "file:///etc/passwd"}'])
def test_instance_note_survives_garbage(tmp_path, content):
    path = tmp_path / "running.json"
    path.write_text(content, encoding="utf-8")
    assert desktop.Instance(path).running_url() is None


def test_output_goes_to_the_log_when_there_is_no_console(monkeypatch):
    paths.LOG_FILE.unlink(missing_ok=True)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert desktop.has_console() is False
    assert desktop.setup_output() is False
    try:
        print("  Mojidori is running — 文字取り")
        print("oops", file=sys.stderr)
        assert sys.stdout.encoding.lower().replace("-", "") == "utf8"
    finally:
        sys.stdout.close()
    text = paths.LOG_FILE.read_text(encoding="utf-8")
    assert "文字取り" in text and "oops" in text


def test_window_background_follows_the_theme(monkeypatch):
    monkeypatch.setattr(desktop, "system_is_dark", lambda: False)
    assert desktop.window_background("system") == ("#f5f5f2", False)
    assert desktop.window_background("light") == ("#f5f5f2", False)
    assert desktop.window_background("dark") == ("#202020", True)
    assert desktop.window_background("black") == ("#000000", True)
    monkeypatch.setattr(desktop, "system_is_dark", lambda: True)
    assert desktop.window_background("system") == ("#202020", True)
    assert desktop.window_background("light") == ("#f5f5f2", False)


def test_console_is_left_alone():
    before = (sys.stdout, sys.stderr)
    assert desktop.setup_output() is True
    assert (sys.stdout, sys.stderr) == before


def test_no_window_without_a_web_view(monkeypatch):
    monkeypatch.setitem(sys.modules, "webview", None)  # as if pywebview is not installed
    assert "not installed" in desktop.window_problem()
    with pytest.raises(desktop.WindowUnavailable):
        desktop.open_window("http://127.0.0.1:1", busy=lambda: False)
    assert desktop.window_open() is False and desktop.focus() is False


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux display check")
def test_no_window_without_a_display(monkeypatch):
    class FakeWebview:
        pass
    monkeypatch.setitem(sys.modules, "webview", FakeWebview())
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert desktop.window_problem() == "there is no display"


def test_alert_never_raises(monkeypatch, capsys):
    monkeypatch.setattr(desktop.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    if sys.platform == "win32":
        monkeypatch.setattr(desktop.ctypes.windll.user32, "MessageBoxW", lambda *a: 0)
    desktop.alert("Something broke")
    assert "Something broke" in capsys.readouterr().err
    assert os.getpid()
