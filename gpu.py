"""
Mojidori — NVIDIA graphics card support for the built-in engine.

The engine (CTranslate2) talks to the card through the driver that is
already on the computer, plus one NVIDIA maths library, cuBLAS, which is not.
cuBLAS is too big to ship with every download (about 550 MB), so the app
fetches it on request: the official wheel from PyPI, checked against a known
SHA-256, unpacked into the app's support folder. Nothing is installed
system-wide and removing it is deleting a folder.

    status()            what the UI needs to know
    ready()             can a transcription run on the card right now?
    installer.start()   fetch the library in the background
"""

import ctypes
import hashlib
import http.client
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from paths import GPU_DIR

# cuBLAS for CUDA 12.8, the toolkit the engine's own wheels are built with.
# Any 12.x would load; this one also knows the RTX 50 series.
CUBLAS_VERSION = "12.8.4.1"
PACKAGES: Dict[str, Dict[str, Any]] = {
    "win32-amd64": {
        "url": "https://files.pythonhosted.org/packages/70/61/"
               "7d7b3c70186fb651d0fbd35b01dbfc8e755f69fd58f817f3d0f642df20c3/"
               "nvidia_cublas_cu12-12.8.4.1-py3-none-win_amd64.whl",
        "sha256": "47e9b82132fa8d2b4944e708049229601448aaad7e6f296f630f2d1a32de35af",
        "size": 567544208,
        "files": ["nvidia/cublas/bin/cublasLt64_12.dll", "nvidia/cublas/bin/cublas64_12.dll"],
    },
    "linux-x86_64": {
        "url": "https://files.pythonhosted.org/packages/dc/61/"
               "e24b560ab2e2eaeb3c839129175fb330dfcfc29e5203196e5541a4c44682/"
               "nvidia_cublas_cu12-12.8.4.1-py3-none-manylinux_2_27_x86_64.whl",
        "sha256": "8ac4e771d5a348c551b2a426eda6193c19aa630236b418086020df5ba9667142",
        "size": 594346921,
        "files": ["nvidia/cublas/lib/libcublasLt.so.12", "nvidia/cublas/lib/libcublas.so.12"],
    },
}
SYSTEM_LIBRARY = "cublas64_12.dll" if sys.platform == "win32" else "libcublas.so.12"
MANIFEST = "installed.json"
MAX_PAUSE_SEC = 20  # longest wait between download attempts
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _platform_key() -> str:
    machine = platform.machine().lower()
    machine = {"x64": "amd64", "x86-64": "x86_64"}.get(machine, machine)
    return f"{sys.platform}-{machine}"


def package() -> Optional[Dict[str, Any]]:
    """The library download for this computer, or None if there isn't one."""
    return PACKAGES.get(_platform_key())


def turned_off() -> bool:
    return os.environ.get("MOJIDORI_GPU", "").strip().lower() in ("off", "0", "no", "false")


# ── what is in the computer ─────────────────────────────────────────────

_lock = threading.RLock()
_cache: Dict[str, Any] = {}


def device_count() -> int:
    """NVIDIA cards the engine can see. Needs only the driver."""
    if turned_off():
        return 0
    with _lock:
        if "count" not in _cache:
            try:
                import ctranslate2
                _cache["count"] = int(ctranslate2.get_cuda_device_count())
            except Exception:
                _cache["count"] = 0
        return _cache["count"]


def describe() -> Dict[str, Any]:
    """Name and memory of the first card, from the driver's own tool."""
    with _lock:
        if "card" in _cache:
            return _cache["card"]
    card: Dict[str, Any] = {"name": None, "vram_mb": None}
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, errors="replace", timeout=8,
            stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
        if r.returncode == 0 and r.stdout.strip():
            name, _, memory = r.stdout.strip().splitlines()[0].rpartition(",")
            card["name"] = name.strip() or None
            card["vram_mb"] = int(float(memory.strip()))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    with _lock:
        _cache["card"] = card
    return card


def load() -> Optional[Dict[str, int]]:
    """How busy the first card is right now, or None if the driver won't say."""
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, errors="replace", timeout=8,
            stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
        percent, free = r.stdout.strip().splitlines()[0].split(",")
        return {"percent": int(percent), "free_mb": int(free)}
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def vram_mb() -> Optional[int]:
    return describe()["vram_mb"] if device_count() else None


def compute_type() -> str:
    """How the engine should do its sums on this card."""
    name = (describe()["name"] or "").upper()
    # The GTX 16 series computes half precision wrongly (blank transcripts).
    if "GTX 16" in name:
        return "float32"
    try:
        import ctranslate2
        if "float16" in ctranslate2.get_supported_compute_types("cuda"):
            return "float16"
    except Exception:
        pass
    return "float32"


# ── the library on disk ─────────────────────────────────────────────────

def _library_files(folder: Path = None) -> List[Path]:
    pkg = package()
    folder = folder or GPU_DIR
    return [folder / Path(name).name for name in pkg["files"]] if pkg else []


def installed(folder: Path = None) -> bool:
    """True if our own copy of the library is complete."""
    folder = folder or GPU_DIR
    files = _library_files(folder)
    if not files or not all(f.is_file() for f in files):
        return False
    try:
        manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    sizes = manifest.get("files", {})
    return all(sizes.get(f.name) == f.stat().st_size for f in files)


def _load(files: List[Path]) -> bool:
    """Load the libraries into this process, so the engine finds them by name."""
    folder = str(files[0].parent)
    if sys.platform == "win32":
        if folder not in os.environ.get("PATH", "").split(os.pathsep):
            os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")
        try:
            os.add_dll_directory(folder)
        except (OSError, AttributeError):
            pass
    mode = getattr(ctypes, "RTLD_GLOBAL", 0)
    try:
        for f in files:  # dependencies first
            ctypes.CDLL(str(f), mode=mode)
        return True
    except OSError:
        return False


def _system_copy_loads() -> bool:
    """A CUDA toolkit installed by the user works just as well as our copy."""
    try:
        ctypes.CDLL(SYSTEM_LIBRARY)
        return True
    except OSError:
        return False


def ready() -> bool:
    """Can the built-in engine use the graphics card right now?"""
    if device_count() < 1:
        return False
    with _lock:
        if _cache.get("problem"):
            return False
        if "ready" not in _cache:
            _cache["ready"] = (installed() and _load(_library_files())) or _system_copy_loads()
        return _cache["ready"]


def forget() -> None:
    """Look at the library again on the next question, and give a card that
    failed another chance."""
    with _lock:
        _cache.pop("ready", None)
        _cache.pop("problem", None)


def explain(error: BaseException) -> str:
    """Why the card could not be used, in words that say what to do."""
    text = str(error).strip()
    low = text.lower()
    if "driver version is insufficient" in low:
        return ("The NVIDIA driver on this computer is too old. Update it from "
                "nvidia.com/drivers, then start Mojidori again.")
    if "out of memory" in low:
        return ("The graphics card ran out of memory. Close other programs that use it, "
                "or pick the Fast quality.")
    if "cublas" in low and ("not found" in low or "cannot be loaded" in low):
        return "The NVIDIA library Mojidori downloaded could not be loaded. Set it up again."
    return f"The graphics card reported an error: {text[:300]}"


def failed(error: BaseException) -> str:
    """Stop using the card for now; returns the explanation for the log."""
    reason = explain(error)
    with _lock:
        _cache["problem"] = reason
    return reason


# ── fetching the library ────────────────────────────────────────────────

class Cancelled(Exception):
    pass


class InstallError(Exception):
    """Carries a sentence that is fit to show to the user."""


class _Interrupted(Exception):
    """The connection failed part-way; what arrived is kept."""


def _friendly(error: BaseException) -> str:
    if isinstance(error, InstallError):
        return str(error)
    if isinstance(error, _Interrupted):
        return ("The download stopped. Check your internet connection and try again; "
                "it will carry on from where it stopped.")
    if isinstance(error, OSError):
        return f"Could not save the download ({error.strerror or error})."
    return f"Something went wrong ({error})."


def _fetch(url: str, part: Path, have: int, size: int,
           report: Callable[[int, int], None], cancel: threading.Event) -> None:
    """One connection: append to `part` from byte `have` until done or dropped."""
    request = urllib.request.Request(url, headers={"User-Agent": "Mojidori"})
    if have:
        request.add_header("Range", f"bytes={have}-")
    try:
        response = urllib.request.urlopen(request, timeout=30)
    except urllib.error.HTTPError as e:
        if e.code == 416:  # the partial file is not the start of this one
            part.unlink(missing_ok=True)
            raise _Interrupted() from e
        raise InstallError(f"The download server answered with an error ({e.code}). "
                           "Try again later.") from e
    except (OSError, http.client.HTTPException) as e:
        raise _Interrupted() from e
    with response:
        resumed = response.status == 206
        if not resumed:
            have = 0
        with open(part, "ab" if resumed else "wb") as out:
            while True:
                if cancel.is_set():
                    raise Cancelled()
                try:
                    chunk = response.read(1 << 18)
                except (OSError, http.client.HTTPException) as e:
                    raise _Interrupted() from e
                if not chunk:
                    return
                out.write(chunk)
                have += len(chunk)
                report(have, size)


def download(url: str, dest: Path, size: int, sha256: str,
             report: Callable[[int, int], None], cancel: threading.Event,
             attempts: int = 6) -> None:
    """Download `url` to `dest`, resuming a partial file, then check it."""
    part = dest.with_name(dest.name + ".part")
    failures = 0
    while True:
        have = part.stat().st_size if part.exists() else 0
        if have > size:
            part.unlink()
            have = 0
        if have == size:
            break
        try:
            _fetch(url, part, have, size, report, cancel)
        except _Interrupted:
            now = part.stat().st_size if part.exists() else 0
            failures = 1 if now > have else failures + 1
            if failures >= attempts:
                raise
            if cancel.wait(min(2 ** failures, MAX_PAUSE_SEC)):
                raise Cancelled()

    digest = hashlib.sha256()
    with open(part, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            if cancel.is_set():
                raise Cancelled()
            digest.update(chunk)
    if digest.hexdigest() != sha256:
        part.unlink(missing_ok=True)
        raise InstallError("The download arrived damaged, so it was thrown away. Try again.")
    os.replace(part, dest)


def unpack(wheel: Path, members: List[str], folder: Path,
           report: Callable[[int, int], None], cancel: threading.Event) -> Dict[str, int]:
    """Copy `members` out of the wheel into `folder`; return their sizes."""
    sizes: Dict[str, int] = {}
    with zipfile.ZipFile(wheel) as archive:
        infos = [archive.getinfo(name) for name in members]
        total = sum(i.file_size for i in infos)
        done = 0
        for info in infos:
            target = folder / Path(info.filename).name
            if target.is_file() and target.stat().st_size == info.file_size:
                # Left from before and possibly still loaded; it is the same file.
                sizes[target.name] = info.file_size
                done += info.file_size
                report(done, total)
                continue
            partial = target.with_name(target.name + ".part")
            with archive.open(info) as src, open(partial, "wb") as out:
                while True:
                    if cancel.is_set():
                        out.close()
                        partial.unlink(missing_ok=True)
                        raise Cancelled()
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    report(done, total)
            os.replace(partial, target)
            sizes[target.name] = info.file_size
    return sizes


class Installer:
    """Fetches the library on a background thread and remembers how it went."""

    def __init__(self, folder: Path = None, pkg: Dict[str, Any] = None):
        self.folder = folder or GPU_DIR
        self.pkg = pkg if pkg is not None else package()
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._state = {"state": "idle", "done": 0, "total": 0, "message": ""}

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def _set(self, **changes) -> None:
        with self._lock:
            self._state.update(changes)

    def start(self) -> bool:
        """Begin (or carry on) the download. False if one is already going."""
        with self._lock:
            if self.busy or not self.pkg:
                return False
            self._cancel.clear()
            self._state.update(state="downloading", done=0, total=self.pkg["size"], message="")
            self._thread = threading.Thread(target=self._run, daemon=True, name="gpu-setup")
            self._thread.start()
            return True

    def cancel(self) -> bool:
        if not self.busy:
            return False
        self._cancel.set()
        return True

    def wait(self, timeout: float = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def remove(self) -> bool:
        """Delete our copy and stop using the card."""
        if self.busy:
            return False
        # Windows will not delete a library this process has loaded. Dropping
        # the manifest first means whatever is left is cleared by tidy() the
        # next time the app starts.
        (self.folder / MANIFEST).unlink(missing_ok=True)
        shutil.rmtree(self.folder, ignore_errors=True)
        self._set(state="idle", done=0, total=0, message="")
        with _lock:
            _cache["ready"] = False
            _cache.pop("problem", None)
        return True

    def _run(self) -> None:
        pkg = self.pkg
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            wheel = self.folder / "download.whl"
            part = wheel.with_name(wheel.name + ".part")
            have = part.stat().st_size if part.exists() else 0
            # The wheel and what comes out of it sit side by side for a moment.
            needed = int((pkg["size"] - have) + pkg["size"] * 1.6)
            free = shutil.disk_usage(self.folder).free
            if free < needed:
                raise InstallError(
                    f"There is not enough free disk space: {needed / 1e9:.1f} GB is needed "
                    f"and {free / 1e9:.1f} GB is free.")

            last = [0.0]

            def progress(state: str):
                def report(done: int, total: int):
                    now = time.time()
                    if now - last[0] >= 0.2 or done >= total:
                        last[0] = now
                        self._set(state=state, done=done, total=total)
                return report

            download(pkg["url"], wheel, pkg["size"], pkg["sha256"],
                     progress("downloading"), self._cancel)
            self._set(state="unpacking", done=0, total=0)
            sizes = unpack(wheel, pkg["files"], self.folder, progress("unpacking"), self._cancel)
            wheel.unlink(missing_ok=True)
            (self.folder / MANIFEST).write_text(
                json.dumps({"cublas": CUBLAS_VERSION, "files": sizes}, indent=2),
                encoding="utf-8")
            forget()
            self._set(state="idle", done=0, total=0, message="")
        except Cancelled:
            self._set(state="idle", done=0, total=0, message="")
        except BaseException as e:  # shown in the UI; never kills the app
            self._set(state="error", message=_friendly(e))


installer = Installer()


def tidy() -> None:
    """Clear out what a removal could not delete while the app was running."""
    try:
        if GPU_DIR.is_dir() and not installed() and not any(GPU_DIR.glob("*.whl*")):
            shutil.rmtree(GPU_DIR, ignore_errors=True)
    except OSError:
        pass


def status() -> Dict[str, Any]:
    """Everything the UI shows about the graphics card."""
    count = device_count()
    card = describe() if count else {"name": None, "vram_mb": None}
    pkg = package()
    out = installer.snapshot()
    out.update(
        present=count > 0,
        name=card["name"],
        vram_mb=card["vram_mb"],
        ready=ready(),
        installed=installed(),
        problem=_cache.get("problem"),
        can_install=bool(pkg),
        download_mb=round(pkg["size"] / 1e6) if pkg else None,
        off=turned_off(),
    )
    return out
