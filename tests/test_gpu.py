import hashlib
import io
import sys
import threading
import types
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import core
import gpu

MEMBERS = ["nvidia/cublas/bin/cublasLt64_12.dll", "nvidia/cublas/bin/cublas64_12.dll"]


def make_wheel() -> bytes:
    """A stand-in for the NVIDIA wheel: the two libraries plus things to skip."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as z:
        z.writestr(MEMBERS[0], b"L" * 300_000)
        z.writestr(MEMBERS[1], b"B" * 120_000)
        z.writestr("nvidia/cublas/bin/nvblas64_12.dll", b"unused")
        z.writestr("nvidia/cublas/include/cublas.h", b"/* header */")
    return buffer.getvalue()


class WheelServer:
    """Serves one file with Range support, and can hang up part-way."""

    def __init__(self, payload: bytes):
        self.payload = payload
        self.drop_after = None   # bytes to send before cutting the connection, once
        self.ranges = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                start = 0
                header = self.headers.get("Range")
                outer.ranges.append(header)
                if header:
                    start = int(header.split("=")[1].split("-")[0])
                    if start >= len(outer.payload):
                        self.send_error(416)
                        return
                    self.send_response(206)
                else:
                    self.send_response(200)
                body = outer.payload[start:]
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if outer.drop_after is not None:
                    body, outer.drop_after = body[:outer.drop_after], None
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/cublas.whl"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def wheel():
    server = WheelServer(make_wheel())
    yield server
    server.close()


@pytest.fixture
def installer(wheel, tmp_path, monkeypatch):
    pkg = {"url": wheel.url, "size": len(wheel.payload),
           "sha256": hashlib.sha256(wheel.payload).hexdigest(), "files": MEMBERS}
    monkeypatch.setattr(gpu, "package", lambda: pkg)
    gpu.forget()
    yield gpu.Installer(tmp_path / "gpu", pkg)
    gpu.forget()


def run(installer):
    assert installer.start() is True
    installer.wait(30)
    return installer.snapshot()


def test_install_fetches_checks_and_unpacks(installer):
    assert gpu.installed(installer.folder) is False
    assert run(installer)["state"] == "idle"
    assert sorted(p.name for p in installer.folder.iterdir()) == [
        "cublas64_12.dll", "cublasLt64_12.dll", gpu.MANIFEST]
    assert (installer.folder / "cublas64_12.dll").read_bytes() == b"B" * 120_000
    assert gpu.installed(installer.folder) is True


def test_a_truncated_library_does_not_count_as_installed(installer):
    run(installer)
    (installer.folder / "cublas64_12.dll").write_bytes(b"short")
    assert gpu.installed(installer.folder) is False


def test_download_resumes_after_the_connection_drops(installer, wheel):
    wheel.drop_after = 50_000
    assert run(installer)["state"] == "idle"
    assert gpu.installed(installer.folder) is True
    assert wheel.ranges == [None, "bytes=50000-"]


def test_download_carries_on_from_an_earlier_attempt(installer, wheel):
    installer.folder.mkdir(parents=True)
    (installer.folder / "download.whl.part").write_bytes(wheel.payload[:1000])
    assert run(installer)["state"] == "idle"
    assert wheel.ranges == ["bytes=1000-"]
    assert gpu.installed(installer.folder) is True


def test_a_damaged_download_is_thrown_away(installer, wheel):
    wheel.payload = wheel.payload[:-1] + b"X"  # same length, different bytes
    state = run(installer)
    assert state["state"] == "error" and "damaged" in state["message"]
    assert gpu.installed(installer.folder) is False
    assert not list(installer.folder.glob("*.whl*")), "nothing half-checked is kept"


def test_no_connection_gives_a_plain_message(installer, wheel, monkeypatch):
    wheel.close()
    monkeypatch.setattr(gpu, "MAX_PAUSE_SEC", 0)
    state = run(installer)
    assert state["state"] == "error" and "internet connection" in state["message"]


def test_not_enough_disk_space_is_said_up_front(installer, wheel, monkeypatch):
    monkeypatch.setattr(gpu.shutil, "disk_usage",
                        lambda path: types.SimpleNamespace(free=1000))
    state = run(installer)
    assert state["state"] == "error" and "disk space" in state["message"]
    assert wheel.ranges == [], "nothing was downloaded"


def test_cancel_stops_and_keeps_the_partial_download(installer, wheel, monkeypatch):
    def cancel_on_first_report(url, part, have, size, report, cancel):
        part.write_bytes(wheel.payload[:2000])
        cancel.set()
        raise gpu.Cancelled()

    monkeypatch.setattr(gpu, "_fetch", cancel_on_first_report)
    assert run(installer)["state"] == "idle"
    assert gpu.installed(installer.folder) is False
    assert (installer.folder / "download.whl.part").stat().st_size == 2000


def test_only_one_install_at_a_time_and_remove(installer, monkeypatch):
    gate = threading.Event()
    real = gpu.download

    def slow(*args, **kwargs):
        gate.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(gpu, "download", slow)
    assert installer.start() is True
    assert installer.start() is False and installer.remove() is False
    gate.set()
    installer.wait(30)
    assert gpu.installed(installer.folder) is True
    assert installer.remove() is True
    assert gpu.installed(installer.folder) is False and not installer.folder.exists()


def test_status_tells_the_ui_what_it_needs(installer, monkeypatch):
    monkeypatch.setattr(gpu, "device_count", lambda: 1)
    monkeypatch.setattr(gpu, "describe",
                        lambda: {"name": "NVIDIA GeForce RTX 3060", "vram_mb": 12288})
    monkeypatch.setattr(gpu, "_system_copy_loads", lambda: False)
    status = gpu.status()
    assert status["present"] and not status["ready"] and status["can_install"]
    assert status["name"] == "NVIDIA GeForce RTX 3060" and status["vram_mb"] == 12288
    assert status["download_mb"] == round(installer.pkg["size"] / 1e6)

    monkeypatch.setenv("MOJIDORI_GPU", "off")
    assert gpu.turned_off() and gpu.status()["off"] is True


def test_turning_the_gpu_off_hides_the_card(monkeypatch):
    monkeypatch.setenv("MOJIDORI_GPU", "off")
    assert gpu.device_count() == 0 and gpu.ready() is False


def test_real_downloads_are_pinned():
    for key, pkg in gpu.PACKAGES.items():
        assert pkg["url"].startswith("https://files.pythonhosted.org/packages/"), key
        assert gpu.CUBLAS_VERSION in pkg["url"]
        assert len(pkg["sha256"]) == 64 and pkg["size"] > 400_000_000
        assert len(pkg["files"]) == 2


@pytest.mark.parametrize("message, expected", [
    ("CUDA failed with error CUDA driver version is insufficient for CUDA runtime version",
     "driver on this computer is too old"),
    ("CUDA failed with error out of memory", "ran out of memory"),
    ("Library cublas64_12.dll is not found or cannot be loaded", "Set it up again"),
    ("something unheard of", "something unheard of"),
])
def test_gpu_errors_say_what_to_do(message, expected):
    assert expected in gpu.explain(RuntimeError(message))


def test_models_are_sized_to_the_cards_memory(monkeypatch):
    monkeypatch.setattr(core, "gpu_usable", lambda provider="fast": True)
    picks = {}
    for vram in (None, 12288, 6144, 4096, 2048):
        monkeypatch.setattr(gpu, "vram_mb", lambda vram=vram: vram)
        picks[vram] = [core.recommend_model("fast", q) for q in core.QUALITIES]
    assert picks[None] == picks[12288] == picks[6144] == ["small", "large-v3-turbo", "large-v3"]
    assert picks[4096] == ["small", "large-v3-turbo", "large-v3-turbo"]
    assert picks[2048] == ["small", "small", "small"]


def test_a_failing_card_falls_back_to_the_processor(monkeypatch, tmp_path):
    """The transcript must survive a card that gives up, whatever the reason."""
    attempts = []

    class Segment:
        start, end, text, avg_logprob, no_speech_prob = 0.0, 2.0, " Hello there.", -0.2, 0.01

    class Info:
        language, language_probability, duration = "en", 0.99, 2.0

    class FakeModel:
        def __init__(self, path, device, compute_type):
            attempts.append((device, compute_type))
            if device == "cuda":
                raise RuntimeError("CUDA failed with error out of memory")

        def transcribe(self, samples, **options):
            return iter([Segment()]), Info()

    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = FakeModel
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    monkeypatch.setattr(core, "ensure_fast_model", lambda *a, **k: str(tmp_path))
    monkeypatch.setattr(core, "decode_pcm16k", lambda path: [0.0] * 16000)
    monkeypatch.setattr(core, "gpu_usable", lambda provider="fast": True)
    monkeypatch.setattr(gpu, "compute_type", lambda: "float16")
    monkeypatch.setattr(gpu, "device_count", lambda: 1)
    gpu.forget()

    log = []
    result = core.transcribe_via_faster_whisper(tmp_path / "talk.wav", progress_cb=log.append)

    assert attempts == [("cuda", "float16"), ("cpu", core.CPU_COMPUTE_TYPE)]
    assert result["text"] == "Hello there." and result["device"] == "cpu"
    assert any("ran out of memory" in line for line in log)
    assert "ran out of memory" in gpu.status()["problem"]
    assert gpu.ready() is False, "the card is left alone until the user tries again"
    gpu.forget()
    assert gpu.status()["problem"] is None


def test_cancelling_on_the_card_does_not_restart_on_the_processor(monkeypatch, tmp_path):
    attempts = []

    class FakeModel:
        def __init__(self, path, device, compute_type):
            attempts.append(device)
            raise core.Cancelled()

    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = FakeModel
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    monkeypatch.setattr(core, "ensure_fast_model", lambda *a, **k: str(tmp_path))
    monkeypatch.setattr(core, "gpu_usable", lambda provider="fast": True)
    monkeypatch.setattr(gpu, "compute_type", lambda: "float16")
    with pytest.raises(core.Cancelled):
        core.transcribe_via_faster_whisper(tmp_path / "talk.wav")
    assert attempts == ["cuda"]
