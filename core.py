#!/usr/bin/env python3
"""
Mojidori — Core transcription engine.
Importable module: used by both CLI (transcribe_lecture.py) and web UI (app.py).

Providers:
  - fast  : on-device faster-whisper (private, free, the default)
  - local : on-device openai-whisper (optional install, slower)
  - groq  : Groq Cloud whisper-large-v3-turbo (FREE tier, very fast, needs key)
  - openai: OpenAI whisper-1 (paid, needs key)

Log protocol: progress_cb receives plain strings with standard prefixes so any
frontend can render a terminal-style console:
  [STEP n/m] step headers      [OK] success        [WARN] warning
  [ERR] error                  [AUDIO] audio stage [API] api stage

Status protocol: status_cb(stage, progress, detail, text) reports where a file
is, for progress bars. stage is one of audio / download / loading /
transcribing / saving; progress is 0..1 or None when it can't be measured.
text, when set, is the next phrase of the transcript.
"""

import importlib.util
import os
import sys
import json
import math
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import warnings
import zipfile
from dataclasses import dataclass, asdict
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional, Tuple, List, Callable, Dict, Any

import gpu
from paths import ENV_FILE, FROZEN, MODELS_DIR

os.environ['KMP_DUPLICATE_LIB_OK'] = 'TRUE'
os.environ['PYTHONIOENCODING'] = 'utf-8'
os.environ.setdefault('HF_HUB_DISABLE_TELEMETRY', '1')
os.environ.setdefault('HF_HUB_DISABLE_SYMLINKS_WARNING', '1')
os.environ.setdefault('HF_HUB_VERBOSITY', 'error')  # no "set a HF_TOKEN" notices
if FROZEN and not (os.environ.get('HF_HOME') or os.environ.get('HF_HUB_CACHE')):
    # The app keeps its speech models with its other downloads, so that
    # uninstalling it gives the disk space back.
    os.environ['HF_HUB_CACHE'] = str(MODELS_DIR)

# pydub warns at import when FFmpeg is not on PATH; find_ffmpeg() gives it ours.
warnings.filterwarnings("ignore", message="Couldn't find ff", category=RuntimeWarning)

# Load .env (API keys) if python-dotenv is available — never fatal if missing.
try:
    from dotenv import load_dotenv
    load_dotenv(ENV_FILE)
except ImportError:
    pass

AUDIO_VIDEO_EXTENSIONS = {
    '.mp3', '.mp4', '.wav', '.m4a', '.flac', '.ogg', '.opus', '.webm',
    '.avi', '.mov', '.mkv', '.wmv', '.aac', '.wma', '.mpeg', '.mpg',
    '.m4v', '.3gp', '.amr', '.aiff', '.aif',
}


class Cancelled(Exception):
    """Raised inside a transcription when the user asked to stop."""


def _check_cancel(cancel: Optional[threading.Event]) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled()

# Not a Whisper code: the built-in engine detects the language again as it goes.
MIXED = "mixed"

# The ten most-picked languages first, then every other language Whisper knows.
LANGUAGES = {
    "Auto-detect": None,
    "Mixed languages": MIXED,
    "English": "en",
    "Spanish": "es",
    "French": "fr",
    "German": "de",
    "Italian": "it",
    "Portuguese": "pt",
    "Chinese": "zh",
    "Japanese": "ja",
    "Korean": "ko",
    "Afrikaans": "af", "Albanian": "sq", "Amharic": "am", "Arabic": "ar",
    "Armenian": "hy", "Assamese": "as", "Azerbaijani": "az", "Bashkir": "ba",
    "Basque": "eu", "Belarusian": "be", "Bengali": "bn", "Bosnian": "bs",
    "Breton": "br", "Bulgarian": "bg", "Burmese": "my", "Catalan": "ca",
    "Croatian": "hr", "Czech": "cs", "Danish": "da", "Dutch": "nl",
    "Estonian": "et", "Faroese": "fo", "Finnish": "fi", "Galician": "gl",
    "Georgian": "ka", "Greek": "el", "Gujarati": "gu", "Haitian Creole": "ht",
    "Hausa": "ha", "Hawaiian": "haw", "Hebrew": "he", "Hindi": "hi",
    "Hungarian": "hu", "Icelandic": "is", "Indonesian": "id", "Javanese": "jw",
    "Kannada": "kn", "Kazakh": "kk", "Khmer": "km", "Lao": "lo",
    "Latin": "la", "Latvian": "lv", "Lingala": "ln", "Lithuanian": "lt",
    "Luxembourgish": "lb", "Macedonian": "mk", "Malagasy": "mg", "Malay": "ms",
    "Malayalam": "ml", "Maltese": "mt", "Maori": "mi", "Marathi": "mr",
    "Mongolian": "mn", "Nepali": "ne", "Norwegian": "no", "Nynorsk": "nn",
    "Occitan": "oc", "Pashto": "ps", "Persian": "fa", "Polish": "pl",
    "Punjabi": "pa", "Romanian": "ro", "Russian": "ru", "Sanskrit": "sa",
    "Serbian": "sr", "Shona": "sn", "Sindhi": "sd", "Sinhala": "si",
    "Slovak": "sk", "Slovenian": "sl", "Somali": "so", "Sundanese": "su",
    "Swahili": "sw", "Swedish": "sv", "Tagalog": "tl", "Tajik": "tg",
    "Tamil": "ta", "Tatar": "tt", "Telugu": "te", "Thai": "th",
    "Tibetan": "bo", "Turkish": "tr", "Turkmen": "tk", "Ukrainian": "uk",
    "Urdu": "ur", "Uzbek": "uz", "Vietnamese": "vi", "Welsh": "cy",
    "Yiddish": "yi", "Yoruba": "yo",
}

MODEL_SIZES = ["tiny", "base", "small", "medium", "large-v2", "large-v3"]

# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------
PROVIDERS: Dict[str, Dict[str, Any]] = {
    "fast": {
        "label": "This computer",
        "blurb": "Private and free. Nothing leaves your machine.",
        "needs_key": False,
        "module": "faster_whisper",
        "models": ["tiny", "base", "small", "medium", "large-v3-turbo", "large-v3"],
        "default_model": "small",
    },
    "groq": {
        "label": "Groq cloud",
        "blurb": "Fastest. Free with a Groq key; audio is sent to Groq.",
        "needs_key": True,
        "module": "groq",
        "env_var": "GROQ_API_KEY",
        "key_url": "https://console.groq.com/keys",
        "models": ["whisper-large-v3-turbo", "whisper-large-v3"],
        "default_model": "whisper-large-v3-turbo",
        "max_mb": 25,
    },
    "openai": {
        "label": "OpenAI cloud",
        "blurb": "Paid per minute; audio is sent to OpenAI.",
        "needs_key": True,
        "module": "openai",
        "env_var": "OPENAI_API_KEY",
        "key_url": "https://platform.openai.com/api-keys",
        "models": ["whisper-1"],
        "default_model": "whisper-1",
        "max_mb": 25,
    },
    "local": {
        "label": "This computer (classic Whisper)",
        "blurb": "The original OpenAI engine. Same models, about 4x slower.",
        "needs_key": False,
        "module": "whisper",
        "models": MODEL_SIZES,
        "default_model": "large-v3",
    },
}

QUALITIES = ("fast", "balanced", "best")

# Which model each quality level means, per engine and per hardware. A laptop
# CPU cannot run large-v3 in reasonable time, so "balanced" there is `small`.
QUALITY_MODELS: Dict[str, Dict[str, Dict[str, str]]] = {
    "fast": {
        "cpu": {"fast": "base", "balanced": "small", "best": "large-v3-turbo"},
        "gpu": {"fast": "small", "balanced": "large-v3-turbo", "best": "large-v3"},
    },
    "local": {
        "cpu": {"fast": "base", "balanced": "small", "best": "large-v3"},
        "gpu": {"fast": "small", "balanced": "large-v3", "best": "large-v3"},
    },
    "groq": {
        "any": {"fast": "whisper-large-v3-turbo", "balanced": "whisper-large-v3-turbo",
                "best": "whisper-large-v3"},
    },
    "openai": {
        "any": {"fast": "whisper-1", "balanced": "whisper-1", "best": "whisper-1"},
    },
}

# Audio pipeline defaults
DEFAULT_TARGET_DBFS = -20.0
MAX_SAFE_GAIN_DB = 30.0
HIGHPASS_HZ = 80            # kills rumble / hum / DC offset
WHISPER_RATE = 16000        # Whisper's native sample rate
API_CHUNK_MIN = 10          # minutes per API chunk (stays well under 25 MB)
SILENCE_DBFS = -50.0        # below this ≈ digital silence


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------

def check_cuda() -> bool:
    try:
        import torch
        return torch.cuda.is_available()
    except (ImportError, AttributeError, RuntimeError, OSError):
        return False


def engine_available(provider: str) -> bool:
    """True if the Python package behind a provider is installed."""
    module = PROVIDERS.get(provider, {}).get("module")
    if not module:
        return False
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def default_provider() -> str:
    for pid in ("fast", "local"):
        if engine_available(pid):
            return pid
    return "fast"


_gpu_cache: Dict[str, bool] = {}


def gpu_usable(provider: str = "fast") -> bool:
    """Can this engine really run on an NVIDIA GPU here?"""
    if provider == "fast":
        if gpu.ready():
            return True
        # PyTorch with CUDA brings the same NVIDIA libraries along.
        if "fast" not in _gpu_cache:
            _gpu_cache["fast"] = (gpu.device_count() > 0 and engine_available("local")
                                  and check_cuda())
        return _gpu_cache["fast"]
    if provider not in _gpu_cache:
        _gpu_cache[provider] = check_cuda() if provider == "local" else False
    return _gpu_cache[provider]


# Rough graphics memory each model needs with the built-in engine (float16).
GPU_MODEL_MB = {"large-v3": 5000, "large-v2": 5000, "large-v3-turbo": 3000, "medium": 3000}


def _fits_gpu(model: str, vram_mb: Optional[int]) -> str:
    """`model`, or the next smaller one the card's memory can hold."""
    if not vram_mb:
        return model
    for candidate in (model, "large-v3-turbo"):
        if GPU_MODEL_MB.get(candidate, 0) <= min(vram_mb, GPU_MODEL_MB.get(model, 0)):
            return candidate
    return "small"


def recommend_model(provider: str, quality: str = "balanced") -> str:
    """The model a quality level maps to for this engine on this hardware."""
    table = QUALITY_MODELS.get(provider)
    if not table:
        return PROVIDERS.get(provider, {}).get("default_model", "small")
    quality = quality if quality in QUALITIES else "balanced"
    if "any" in table:
        return table["any"][quality]
    if not gpu_usable(provider):
        return table["cpu"][quality]
    return _fits_gpu(table["gpu"][quality], gpu.vram_mb())


def resolve_model(provider: str, model: Optional[str], quality: str = "balanced") -> str:
    """An explicit, valid model wins; otherwise the quality level decides."""
    if model and model != "auto" and model in PROVIDERS.get(provider, {}).get("models", []):
        return model
    return recommend_model(provider, quality)


# ---------------------------------------------------------------------------
# FFmpeg — the copy that ships with the imageio-ffmpeg package (the same
# version on every machine), else one found on PATH. Nothing needs ffprobe.
# ---------------------------------------------------------------------------

_ffmpeg_path: Optional[str] = None
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_ffmpeg() -> Optional[str]:
    global _ffmpeg_path
    if _ffmpeg_path and Path(_ffmpeg_path).exists():
        return _ffmpeg_path
    found = os.environ.get("MOJIDORI_FFMPEG")
    if not found:
        try:
            import imageio_ffmpeg
            found = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            found = shutil.which("ffmpeg")
    _ffmpeg_path = found
    if found:
        try:
            from pydub import AudioSegment
            AudioSegment.converter = found
        except ImportError:
            pass
    return found


def _ffmpeg_reason(stderr: str) -> str:
    lines = [l.strip() for l in (stderr or "").splitlines() if l.strip()]
    text = "\n".join(lines)
    if "does not contain any stream" in text or "matches no streams" in text:
        return "it has no audio track"
    if "No such file or directory" in text:
        return "the file is no longer there"
    if "Error opening input" in text or "Invalid data found" in text:
        return "it is damaged or not an audio or video file"
    return lines[-1][-200:] if lines else "unknown error"


def load_audio(path: Path):
    """Decode any audio/video file to a pydub AudioSegment (16-bit PCM)."""
    from pydub import AudioSegment

    path = Path(path)
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        if path.suffix.lower() == ".wav":
            return AudioSegment.from_wav(str(path))
        raise RuntimeError(
            "FFmpeg is missing, so this file can't be read. "
            "Reinstall Mojidori's packages (pip install -r requirements.txt) "
            "or install FFmpeg.")

    fd, tmp = tempfile.mkstemp(prefix="mojidori_", suffix=".wav")
    os.close(fd)
    try:
        r = subprocess.run(
            [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-i", str(path), "-vn", "-map", "0:a:0",
             "-acodec", "pcm_s16le", "-f", "wav", tmp],
            capture_output=True, text=True, errors="replace",
            stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
        if r.returncode != 0:
            raise RuntimeError(f"Could not read {path.name}: {_ffmpeg_reason(r.stderr)}.")
        return AudioSegment.from_wav(tmp)
    finally:
        cleanup_files([tmp])


_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)")
_META_LINE = re.compile(r"^\s{2,}(\S(?:.*?\S)?)\s*:\s*(\S.*?)\s*$")
# A phone or recorder stores when the class happened inside the file. Prefer
# the tag that keeps the device's own clock; the others are usually UTC.
_DATE_RANK = {
    "com.apple.quicktime.creationdate": 0,
    "creation_time": 1,
    "date": 2,
    "tdrc": 2,
    "originaldate": 2,
    "icrd": 3,
}
_media_cache: Dict[Tuple[str, int, int], Tuple[Optional[float], Optional[float]]] = {}


def _parse_recorded(text: str) -> Optional[datetime]:
    """A media date tag as a local time, or None when it is not a real date."""
    raw = (text or "").strip().strip('"')
    if not raw or re.fullmatch(r"\d{4}", raw):
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    normalized = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", normalized)
    if "T" not in normalized and " " in normalized:
        normalized = normalized.replace(" ", "T", 1)
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    parsed = parsed.replace(microsecond=0)
    if parsed.year < 1990 or parsed > datetime.now() + timedelta(days=1):
        return None
    return parsed


def _times_from_header(text: str) -> Tuple[Optional[float], Optional[datetime]]:
    """Duration and recording time printed by `ffmpeg -i`."""
    duration = None
    found = _DURATION_RE.search(text or "")
    if found:
        duration = (int(found.group(1)) * 3600 + int(found.group(2)) * 60
                    + float(found.group(3)))
    best_rank = len(_DATE_RANK)
    recorded = None
    for line in (text or "").splitlines():
        hit = _META_LINE.match(line)
        if not hit:
            continue
        rank = _DATE_RANK.get(hit.group(1).strip().lower())
        if rank is None or rank >= best_rank:
            continue
        parsed = _parse_recorded(hit.group(2))
        if parsed is None:
            continue
        best_rank = rank
        recorded = parsed
        if best_rank == 0:
            break
    return duration, recorded


def _ffmpeg_header(path: Path) -> str:
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return ""
    try:
        result = subprocess.run(
            [ffmpeg, "-nostdin", "-hide_banner", "-i", str(path)],
            capture_output=True, text=True, errors="replace", timeout=20,
            stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
    except (subprocess.SubprocessError, OSError):
        return ""
    return result.stderr or ""


def _file_recorded(path: Path) -> Optional[datetime]:
    """The file's own date when the recording stored none.

    A copy onto this computer often keeps the original modified time and
    stamps today as the created time, so the earlier of the two is the one
    that still says when the class happened.
    """
    try:
        st = path.stat()
    except OSError:
        return None
    stamps = [st.st_mtime] if st.st_mtime > 0 else []
    birth = getattr(st, "st_birthtime", None)
    if isinstance(birth, (int, float)) and birth > 0:
        stamps.append(birth)
    if not stamps:
        return None
    try:
        return datetime.fromtimestamp(min(stamps)).replace(microsecond=0)
    except (OverflowError, OSError, ValueError):
        return None


def probe_media(path: Path) -> Tuple[Optional[float], Optional[float]]:
    """Length in seconds, and when the recording was made, as a unix time.

    The recording time comes from the date stored in the file. When the file
    has no such date, it comes from the file's own created or modified time.
    """
    path = Path(path)
    try:
        st = path.stat()
    except OSError:
        return None, None
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key in _media_cache:
        return _media_cache[key]
    duration, tagged = _times_from_header(_ffmpeg_header(path))
    recorded = tagged or _file_recorded(path)
    if len(_media_cache) > 500:
        _media_cache.clear()
    found = (duration, recorded.timestamp() if recorded else None)
    _media_cache[key] = found
    return found


def probe_duration(path: Path) -> Optional[float]:
    """Length of a media file in seconds, read from its header. None if unknown."""
    return probe_media(path)[0]


def recording_datetime(path: Path) -> datetime:
    """When this recording was made, from its metadata, then from the file date."""
    _, stamp = probe_media(path)
    if stamp:
        return datetime.fromtimestamp(stamp).replace(microsecond=0)
    return datetime.now().replace(microsecond=0)


def format_timestamp(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def extract_class_code(filename: str) -> str:
    match = re.match(r'^([A-Z]+[0-9]+)', filename.upper())
    return match.group(1) if match else "Unknown"


def get_audio_files(folder: Path) -> List[Path]:
    files = [f for f in folder.iterdir()
             if f.is_file() and f.suffix.lower() in AUDIO_VIDEO_EXTENSIONS]
    files.sort(key=lambda x: x.name.lower())
    return files


def cleanup_files(paths) -> int:
    """Best-effort delete of temp files. Returns count removed."""
    removed = 0
    for p in paths or []:
        try:
            p = Path(p)
            if p.is_file():
                p.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def resolve_api_key(provider: str, explicit: str = None) -> Optional[str]:
    """Explicit key > environment > None."""
    if explicit:
        return explicit.strip() or None
    env_var = PROVIDERS.get(provider, {}).get("env_var")
    if env_var:
        return os.environ.get(env_var) or None
    return None


# ---------------------------------------------------------------------------
# Audio analysis — deep inspection before touching a single sample
# ---------------------------------------------------------------------------

@dataclass
class AudioReport:
    duration_sec: float = 0.0
    channels: int = 0
    sample_rate: int = 0
    rms_dbfs: float = float("-inf")
    peak_dbfs: float = float("-inf")
    dynamic_range_db: float = 0.0
    silence_ratio: float = 0.0      # fraction of 1-sec windows below SILENCE_DBFS
    is_silent: bool = False
    is_quiet: bool = False
    is_very_quiet: bool = False
    is_loud: bool = False
    is_clipped: bool = False
    warnings: List[str] = None

    def __post_init__(self):
        if self.warnings is None:
            self.warnings = []

    def summary(self) -> str:
        return (f"{self.duration_sec/60:.1f} min · {self.channels}ch @ {self.sample_rate}Hz · "
                f"RMS {self.rms_dbfs:.1f} dBFS · peak {self.peak_dbfs:.1f} dBFS · "
                f"dyn-range {self.dynamic_range_db:.1f} dB · silence {self.silence_ratio*100:.0f}%")


def analyze_audio(path: Path, audio=None) -> AudioReport:
    """Full diagnostic pass. Raises RuntimeError on unreadable/empty audio.
    Pass an already-decoded `audio` to skip decoding the file again."""
    if audio is None:
        audio = load_audio(path)

    rep = AudioReport()
    rep.duration_sec = len(audio) / 1000.0
    rep.channels = audio.channels
    rep.sample_rate = audio.frame_rate

    if rep.duration_sec < 1.0:
        raise RuntimeError(f"Audio is only {rep.duration_sec:.1f}s — too short to transcribe.")

    rep.rms_dbfs = audio.dBFS
    if rep.rms_dbfs == float("-inf"):
        raise RuntimeError("No audio signal detected (digital silence). Check the source file.")

    peak_ratio = audio.max / audio.max_possible_amplitude if audio.max_possible_amplitude else 0
    rep.peak_dbfs = 20 * math.log10(peak_ratio) if peak_ratio > 0 else float("-inf")
    rep.dynamic_range_db = rep.peak_dbfs - rep.rms_dbfs

    # Silence scan in 1-second windows (cap scan at first 30 min for huge files)
    window_ms = 1000
    total_windows = max(1, int(len(audio) / window_ms))
    scan_windows = min(total_windows, 1800)
    step = max(1, total_windows // scan_windows)
    silent = 0
    checked = 0
    for i in range(0, total_windows, step):
        chunk = audio[i * window_ms:(i + 1) * window_ms]
        checked += 1
        if chunk.dBFS < SILENCE_DBFS:
            silent += 1
    rep.silence_ratio = silent / checked if checked else 0.0

    rep.is_silent = rep.silence_ratio > 0.95
    rep.is_quiet = rep.rms_dbfs < -30.0
    rep.is_very_quiet = rep.rms_dbfs < -40.0
    rep.is_loud = rep.rms_dbfs > -12.0
    rep.is_clipped = audio.max >= audio.max_possible_amplitude * 0.99

    if rep.is_silent:
        rep.warnings.append("File is >95% silence — transcription will be mostly empty.")
    if rep.is_clipped:
        rep.warnings.append("Clipping detected — peaks are crushed; quality may suffer.")
    if rep.is_very_quiet:
        rep.warnings.append(f"Very quiet ({rep.rms_dbfs:.1f} dBFS) — strong gain boost needed.")
    if rep.channels > 1:
        rep.warnings.append(f"Stereo ({rep.channels}ch) — will downmix to mono for Whisper.")
    if rep.sample_rate != WHISPER_RATE:
        rep.warnings.append(f"Resampling {rep.sample_rate}Hz → {WHISPER_RATE}Hz for Whisper.")

    return rep


def target_for_level(dbfs: float) -> Tuple[float, str]:
    """Where the voice should land, from how loud it is now."""
    if dbfs < -40.0:
        return -16.0, "very quiet source — boosting harder for intelligibility"
    if dbfs < -30.0:
        return -18.0, "quiet source — normalising to speech level"
    if dbfs > -12.0:
        return -14.0, "hot source — taming to leave headroom"
    return DEFAULT_TARGET_DBFS, "healthy level — standard speech target"


def recommend_target(report: AudioReport) -> Tuple[float, str]:
    """Pick a target RMS based on the analysis."""
    return target_for_level(report.rms_dbfs)


def _speech_level(audio) -> float:
    """Loudness of the voice itself, in dBFS.

    Short windows that are silence are left out, then the loudest tenth of
    what remains (a cough, a door) is left out too, and the median of the rest
    is the voice. A long pause does not make a memo look quieter, and one
    shout does not make it look louder. When nothing rises out of the noise,
    the whole-file average is used.
    """
    import numpy as np

    view = audio if audio.sample_width == 2 else audio.set_sample_width(2)
    samples = np.frombuffer(view.raw_data, dtype=np.int16).astype(np.float64)
    if view.channels > 1:
        samples = samples.reshape(-1, view.channels).mean(axis=1)
    window = max(1, int(view.frame_rate * 0.25))
    count = samples.size // window
    if count == 0:
        return float(audio.dBFS)
    frames = samples[:count * window].reshape(count, window)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    db = 20.0 * np.log10(np.maximum(rms, 1e-9) / float(view.max_possible_amplitude))
    active = np.sort(db[db >= SILENCE_DBFS])
    if active.size == 0:
        return float(audio.dBFS)
    if active.size >= 10:
        active = active[:max(1, int(round(active.size * 0.9)))]
    return float(np.median(active))


def _limit_peaks(audio, ceiling_db: float = -1.0):
    """Hold only the samples louder than `ceiling_db`. Quiet samples stay put.

    Returns (audio, limited). A global turn-down would give back the boost a
    quiet memo just received, so a cough is flattened on its own.
    """
    import numpy as np

    if audio.sample_width != 2:
        audio = audio.set_sample_width(2)
    samples = np.frombuffer(audio.raw_data, dtype=np.int16).astype(np.float64)
    if samples.size == 0:
        return audio, False
    ceiling = float(audio.max_possible_amplitude) * (10 ** (ceiling_db / 20.0))
    if float(np.max(np.abs(samples))) <= ceiling:
        return audio, False
    np.clip(samples, -ceiling, ceiling, out=samples)
    return audio._spawn(samples.astype(np.int16).tobytes()), True


# ---------------------------------------------------------------------------
# Robust normalization pipeline
#   clean (highpass → mono → 16 kHz) → gain the voice → limit only the peaks
# ---------------------------------------------------------------------------

def clean_and_normalize(
    input_file: Path,
    output_folder: Path,
    target_dbfs: float = None,
    highpass: bool = True,
    max_gain_db: float = MAX_SAFE_GAIN_DB,
    keep_enhanced: bool = True,
    progress_cb: Callable = None,
) -> Tuple[Optional[Path], AudioReport, Optional[AudioReport]]:
    """
    Returns (enhanced_path_or_None, before_report, after_report_or_None).
    enhanced_path is None when the source was already optimal (nothing to fix).
    Raises RuntimeError on fatal audio problems (caller decides: abort or skip).
    """
    def _log(msg):
        if progress_cb:
            progress_cb(msg)

    _log("[AUDIO] ── audio pipeline ──")
    _log(f"[AUDIO] Loading: {input_file.name}")
    audio = load_audio(input_file)
    before = analyze_audio(input_file, audio)
    _log(f"[AUDIO] Before: {before.summary()}")
    for w in before.warnings:
        _log(f"[WARN] {w}")
    if before.is_silent:
        raise RuntimeError("File is essentially silent — refusing to process.")

    # — Pass 0: cleanup (always safe, always applied to the working copy) —
    if highpass:
        _log(f"[AUDIO] High-pass @ {HIGHPASS_HZ}Hz (removes rumble/hum/DC offset)…")
        audio = audio.high_pass_filter(HIGHPASS_HZ)
    if audio.channels > 1:
        _log("[AUDIO] Downmixing to mono…")
        audio = audio.set_channels(1)
    if audio.frame_rate != WHISPER_RATE:
        _log(f"[AUDIO] Resampling to {WHISPER_RATE}Hz…")
        audio = audio.set_frame_rate(WHISPER_RATE)

    # — Pass 1: gain the voice, ignoring pauses and a single loud moment —
    speech_db = _speech_level(audio)
    if target_dbfs is None:
        target_dbfs, reason = target_for_level(speech_db)
        _log(f"[AUDIO] Voice at {speech_db:.0f} dBFS. "
             f"Auto target: {target_dbfs:.0f} dBFS ({reason})")
    else:
        _log(f"[AUDIO] Voice at {speech_db:.0f} dBFS. Manual target: {target_dbfs:.0f} dBFS")

    gain_needed = target_dbfs - speech_db
    if abs(gain_needed) > max_gain_db:
        capped = max_gain_db if gain_needed > 0 else -max_gain_db
        _log(f"[WARN] Gain {gain_needed:+.1f} dB exceeds safe ±{max_gain_db:.0f} dB "
             f"— capping at {capped:+.1f} dB")
        gain_needed = capped
        target_dbfs = speech_db + gain_needed

    if abs(gain_needed) < 0.5 and not highpass and before.channels == 1 \
            and before.sample_rate == WHISPER_RATE:
        _log("[OK] Audio already optimal — no processing needed")
        return None, before, None

    _log(f"[AUDIO] Pass 1/2: applying {gain_needed:+.1f} dB to the voice…")
    if audio.sample_width != 2:
        audio = audio.set_sample_width(2)
    audio = audio.apply_gain(gain_needed)

    # — Pass 2: flatten only the samples that would clip —
    audio, limited = _limit_peaks(audio)
    if limited:
        _log("[AUDIO] Pass 2/2: holding only the loudest moments at -1 dBFS. "
             "The quiet parts stay boosted.")
    else:
        _log("[AUDIO] Pass 2/2: nothing peaked — limiter idle")

    landed = _speech_level(audio)
    if abs(landed - target_dbfs) > 3.0:
        _log(f"[WARN] Voice landed at {landed:.1f} dBFS, "
             f"{abs(landed - target_dbfs):.1f} dB off the target. Transcribing it anyway.")

    # — Export + verify (never trust the math; measure the file) —
    out = output_folder / f"{input_file.stem}_enhanced.wav"
    n = 1
    while out.exists():
        out = output_folder / f"{input_file.stem}_enhanced_{n}.wav"
        n += 1
    audio.export(str(out), format="wav")
    after = analyze_audio(out)

    problems = []
    if after.is_clipped:
        problems.append("output still clips")
    if after.is_silent:
        problems.append("output is silent — pipeline fault")
    if problems:
        cleanup_files([out])
        raise RuntimeError("Verification failed: " + "; ".join(problems))

    _log(f"[AUDIO] After:  {after.summary()}")
    _log(f"[OK] Enhanced audio saved: {out.name}")
    return out, before, after


# ---------------------------------------------------------------------------
# Transcript cleanup + beautiful formatting.
# Rule: never delete real words. Only fix mechanical artifacts:
#   - stray spaces before punctuation ("word ." → "word.")
#   - collapsed whitespace, sentence capitalization at paragraph starts
#   - exact-duplicate consecutive paragraphs (a known Whisper loop artifact)
# ---------------------------------------------------------------------------

_PUNCT_SPACE = re.compile(r'\s+([.,!?;:%])')
_MULTI_SPACE = re.compile(r'\s+')
_OPEN_BRACKET_SPACE = re.compile(r'([(“"‘])\s+')

LANG_NAMES = {v: k for k, v in LANGUAGES.items() if v}


def _clean_text(text: str) -> str:
    text = _MULTI_SPACE.sub(' ', text).strip()
    text = _PUNCT_SPACE.sub(r'\1', text)
    text = _OPEN_BRACKET_SPACE.sub(r'\1', text)
    text = re.sub(r'\.{2,}', '.', text)          # ".." / "..." stutters → "."
    text = re.sub(r'(.)\1{3,}', r'\1\1', text)   # "soooo" → "soo" (keeps emphasis, kills loops)
    return text.strip()


def _cap_first(text: str) -> str:
    for i, ch in enumerate(text):
        if ch.isalpha():
            return text[:i] + ch.upper() + text[i + 1:]
    return text


_ABBREV = {'e.g', 'i.e', 'etc', 'vs', 'dr', 'mr', 'mrs', 'ms', 'st',
           'fig', 'eq', 'sec', 'ch', 'no', 'approx', 'min', 'max', 'dept',
           'univ', 'u.s', 'u.k', 'a.m', 'p.m'}


def _fix_sentence_case(text: str) -> str:
    """Capitalize sentence starts, guarding common abbreviations."""
    text = _cap_first(text)

    def _rep(m):
        prev_word = re.search(r'([A-Za-z]+(?:\.[A-Za-z]+)*)\.$', m.group(1).rstrip())
        if prev_word and prev_word.group(1).lower() in _ABBREV:
            return m.group(0)
        return m.group(1) + m.group(2).upper()

    return re.sub(r'(.+?[.!?]\s+)([a-z])', _rep, text)


def _build_paragraphs(result, include_timestamps: bool, include_segments: bool = True) -> List[str]:
    """Segment-aware paragraphing → cleaned, timestamped paragraph strings."""
    raw_paras: List[Tuple[float, str]] = []  # (timestamp_sec, text)

    if include_segments and "segments" in result and result["segments"]:
        # Pre-clean segments + drop consecutive duplicates (Whisper loop artifact)
        segs: List[Tuple[float, float, str]] = []
        for seg in result["segments"]:
            t = _clean_text(seg.get("text", ""))
            if not t:
                continue
            if segs and t == segs[-1][2]:
                continue
            segs.append((seg["start"], seg["end"], t))

        buf: list[str] = []
        last_end = 0.0
        para_start = 0.0
        for i, (start, end, text) in enumerate(segs):
            gap = start - last_end if i > 0 else 0.0
            is_end = text.endswith(('.', '!', '?', ':', ';', '。', '！', '？'))
            # Break on: long pause, sentence end + short pause, or runaway length
            if buf and (gap > 2.5 or (is_end and gap > 1.2) or len(" ".join(buf)) > 600):
                raw_paras.append((para_start, " ".join(buf)))
                buf = []
            if not buf:
                para_start = start
            else:
                # Missing punctuation at a join where the next segment starts a
                # new capitalized sentence → restore the period. Lectures rarely
                # continue mid-sentence with a capital letter.
                prev = buf[-1]
                if not prev.endswith(('.', '!', '?', ';', ':', ',', '。', '！', '？', '、')) and text[:1].isupper():
                    buf[-1] = prev + '.'
            buf.append(text)
            last_end = end
        if buf:
            raw_paras.append((para_start, " ".join(buf)))
    else:
        # Fallback: sentence-based chunking
        full = result.get("text", "").strip()
        sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', full) if s.strip()]
        buf = []
        for sent in sentences:
            buf.append(sent)
            if len(buf) >= 4 or len(" ".join(buf)) > 600:
                raw_paras.append((0.0, " ".join(buf)))
                buf = []
        if buf:
            raw_paras.append((0.0, " ".join(buf)))

    # Final polish + drop exact-duplicate consecutive paragraphs (belt & braces)
    paras: List[str] = []
    prev = None
    for ts, text in raw_paras:
        text = _fix_sentence_case(_clean_text(text))
        if not text or text == prev:
            continue
        prev = text
        prefix = f"[{format_timestamp(ts)}] " if include_timestamps else ""
        paras.append(f"{prefix}{text}")
    return paras


def format_transcript(result, include_timestamps=True, include_segments=True,
                      title: str = "Lecture", meta: dict = None,
                      recorded: datetime = None) -> str:
    paras = _build_paragraphs(result, include_timestamps, include_segments)
    body = "\n\n".join(paras)

    lang = LANG_NAMES.get(result.get("language", ""), result.get("language", "Unknown"))
    dur_min = result.get("duration", 0) / 60
    words = count_words(body)
    read_min = max(1, round(words / 200))
    meta = meta or {}
    engine = meta.get("engine", "")
    bar = "=" * 78

    flagged = uncertain_segments(result)
    lines = [
        bar,
        title.upper(),
        bar,
        f"Date: {(recorded or datetime.now()).strftime('%Y-%m-%d %H:%M')}  ·  "
        f"Language: {lang}  ·  Duration: {dur_min:.1f} min",
        f"Words: ~{words:,}  ·  ~{read_min} min read  ·  Paragraphs: {len(paras)}"
        + (f"  ·  Engine: {engine}" if engine else "")
        + (f"  ·  ⚠ {len(flagged)} to verify" if flagged else ""),
        bar,
        "",
        body,
    ]
    if flagged:
        lines += ["", "-" * 78,
                  f"SEGMENTS TO VERIFY ({len(flagged)}) — low model confidence, worth a re-listen:"]
        for seg in flagged[:MAX_FLAGGED]:
            lines.append(f"[{format_timestamp(seg.get('start', 0))}] "
                         f"\"{_clean_text(seg.get('text', ''))}\"")
        if len(flagged) > MAX_FLAGGED:
            lines.append(f"…and {len(flagged) - MAX_FLAGGED} more (see raw JSON).")
    lines += ["", bar,
              f"END — {len(paras)} paragraphs · generated by Mojidori",
              bar]
    return "\n".join(lines)


_TS_PREFIX = re.compile(r"^\[(\d\d:\d\d:\d\d)\] ?", re.M)
# Japanese and Chinese are written without spaces: count each character.
_CJK = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_WORD_RE = re.compile(rf"[{_CJK}]|[^\W_{_CJK}]+(?:['’][^\W_{_CJK}]+)*")
_BAR_RE = re.compile(r"^={20,}$")
_RULE_RE = re.compile(r"^-{20,}$")


def count_words(text: str) -> int:
    """Words in any script, ignoring [hh:mm:ss] paragraph stamps."""
    return len(_WORD_RE.findall(_TS_PREFIX.sub("", text)))


def _parse_header_fields(lines: List[str]) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    for line in lines:
        for part in line.split("  ·  "):
            part = part.strip()
            if ":" in part:
                key, value = part.split(":", 1)
                fields[key.strip().lower()] = value.strip()
            elif part.endswith("min read"):
                fields["read"] = part
            elif part.endswith("to verify"):
                fields["verify"] = part.lstrip("⚠ ").split()[0]
    return fields


def parse_transcript(text: str) -> Dict[str, Any]:
    """Split a transcript .txt written by format_transcript back into its
    parts for display. Text in any other shape comes back as one block."""
    lines = text.splitlines()
    bars = [i for i, line in enumerate(lines) if _BAR_RE.match(line)]
    if len(bars) < 3 or bars[0] != 0 or bars[1] != 2:
        return {"title": "", "meta": {}, "paragraphs": [{"t": None, "text": text.strip()}],
                "flagged": [], "parsed": False}

    title = lines[1].strip()
    meta = _parse_header_fields(lines[bars[1] + 1:bars[2]])
    end = bars[-2] if len(bars) >= 5 else len(lines)
    body_lines = lines[bars[2] + 1:end]

    flagged: List[Dict[str, Any]] = []
    rule = next((i for i, line in enumerate(body_lines) if _RULE_RE.match(line)), None)
    if rule is not None:
        for line in body_lines[rule + 2:]:
            m = _TS_PREFIX.match(line)
            if m:
                flagged.append({"t": m.group(1), "text": line[m.end():].strip().strip('"')})
        body_lines = body_lines[:rule]

    paragraphs: List[Dict[str, Any]] = []
    for block in re.split(r"\n\s*\n", "\n".join(body_lines).strip()):
        block = block.strip()
        if not block:
            continue
        m = _TS_PREFIX.match(block)
        if m:
            paragraphs.append({"t": m.group(1), "text": block[m.end():].strip()})
        else:
            paragraphs.append({"t": None, "text": block})
    return {"title": title, "meta": meta, "paragraphs": paragraphs,
            "flagged": flagged, "parsed": True}


def read_transcript_meta(path: Path) -> Dict[str, str]:
    """Header fields (date, language, duration, words…) of a transcript file,
    read from its first lines only."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            head = [next(f, "").rstrip("\n") for _ in range(8)]
    except OSError:
        return {}
    bars = [i for i, line in enumerate(head) if _BAR_RE.match(line)]
    if len(bars) < 3:
        return {}
    return _parse_header_fields(head[bars[1] + 1:bars[2]])


def recorded_epoch(meta: Dict[str, str], fallback: float) -> float:
    """Unix time of the Date line in a transcript header, else `fallback`."""
    text = (meta.get("date") or "").strip()
    for fmt, size in (("%Y-%m-%d %H:%M", 16), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(text[:size], fmt).timestamp()
        except ValueError:
            continue
    return fallback


def friendly_error(error: BaseException) -> str:
    """Turn an engine exception into one sentence a non-programmer can act on."""
    text = str(error).strip() or error.__class__.__name__
    low = text.lower()
    if isinstance(error, MemoryError) or "out of memory" in low or "bad_alloc" in low:
        return ("This computer ran out of memory. Pick a lighter quality "
                "(Fast or Balanced) and try again.")
    if any(s in low for s in ("error code: 401", "invalid api key", "invalid_api_key",
                              "incorrect api key")):
        return "The API key was rejected. Check it in Settings."
    if "error code: 429" in low or "rate limit" in low:
        return "The cloud service is rate-limiting this key. Wait a minute and try again."
    if any(s in low for s in ("connection error", "name resolution", "getaddrinfo",
                              "max retries exceeded", "network is unreachable",
                              "connecterror", "timed out")):
        return "No internet connection (or the service is unreachable). Try again when online."
    if "no space left" in low:
        return "The disk is full. Free some space and try again."
    return text


# ---------------------------------------------------------------------------
# API providers — chunked transcription for long lectures
# ---------------------------------------------------------------------------

def _export_mp3(segment, dest: Path) -> None:
    """Write a pydub segment as a small mono mp3 (64k, 16 kHz)."""
    wav = dest.with_suffix(".wav")
    try:
        segment.export(str(wav), format="wav")  # pydub writes WAV without FFmpeg
        r = subprocess.run(
            [find_ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-i", str(wav), "-ac", "1", "-ar", "16000", "-b:a", "64k", str(dest)],
            capture_output=True, text=True, errors="replace",
            stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
        if r.returncode != 0:
            raise RuntimeError(f"Could not prepare the audio for upload: "
                               f"{_ffmpeg_reason(r.stderr)}.")
    finally:
        cleanup_files([wav])


def _split_for_api(audio_path: Path, chunk_min: int, tmpdir: Path,
                   progress_cb: Callable = None) -> List[Tuple[Path, float]]:
    """Split into compressed mp3 chunks. Returns [(chunk_path, offset_sec)]."""
    audio = load_audio(audio_path)
    chunk_ms = chunk_min * 60 * 1000
    out: List[Tuple[Path, float]] = []
    if len(audio) <= chunk_ms:
        return [(audio_path, 0.0)]
    n = (len(audio) + chunk_ms - 1) // chunk_ms
    if progress_cb:
        progress_cb(f"[API] Splitting into {n} × ~{chunk_min}min chunks (mp3 64k mono)…")
    for i in range(n):
        seg = audio[i * chunk_ms:(i + 1) * chunk_ms]
        cp = tmpdir / f"chunk_{i:03d}.mp3"
        _export_mp3(seg, cp)
        out.append((cp, i * chunk_ms / 1000.0))
    return out


def merge_chunk_results(chunks: List[Dict[str, Any]], offsets: List[float],
                        language: str = None) -> Dict[str, Any]:
    """Pure function: stitch per-chunk verbose_json into one Whisper-style result."""
    merged_text: List[str] = []
    merged_segments: List[Dict[str, Any]] = []
    duration = 0.0
    for res, off in zip(chunks, offsets):
        merged_text.append(res.get("text", "").strip())
        for seg in res.get("segments", []) or []:
            merged_segments.append({
                "id": len(merged_segments),
                "start": seg.get("start", 0) + off,
                "end": seg.get("end", 0) + off,
                "text": seg.get("text", ""),
            })
        duration = max(duration, off + res.get("duration", 0))
    if not language:
        language = chunks[0].get("language", "Unknown") if chunks else "Unknown"
    return {"text": " ".join(t for t in merged_text if t),
            "segments": merged_segments,
            "language": language,
            "duration": duration}


def transcribe_via_api(
    audio_path: Path,
    provider: str,
    api_key: str,
    model: str = None,
    language: str = None,
    chunk_min: int = API_CHUNK_MIN,
    retries: int = 3,
    progress_cb: Callable = None,
    status_cb: Callable = None,
    cancel: threading.Event = None,
) -> Dict[str, Any]:
    """Transcribe via Groq/OpenAI with chunking, retries, and temp cleanup."""
    def _log(msg):
        if progress_cb:
            progress_cb(msg)

    def _status(stage, progress=None, detail="", text=None):
        if status_cb:
            status_cb(stage, progress, detail, text)

    if provider == "groq":
        try:
            from groq import Groq
        except ImportError:
            raise RuntimeError("groq package missing — run: pip install groq")
        client = Groq(api_key=api_key)
        model = model or PROVIDERS["groq"]["default_model"]
        call = lambda f, m, lang: client.audio.transcriptions.create(
            file=f, model=m, language=lang,
            response_format="verbose_json", temperature=0.0)
    elif provider == "openai":
        try:
            from openai import OpenAI
        except ImportError:
            raise RuntimeError("openai package missing — run: pip install openai")
        client = OpenAI(api_key=api_key)
        model = model or PROVIDERS["openai"]["default_model"]
        call = lambda f, m, lang: client.audio.transcriptions.create(
            file=f, model=m, language=lang,
            response_format="verbose_json", temperature=0.0)
    else:
        raise RuntimeError(f"Unknown API provider: {provider}")

    tmpdir = Path(tempfile.mkdtemp(prefix="at_chunks_"))
    try:
        chunks = _split_for_api(audio_path, chunk_min, tmpdir, progress_cb=_log)
        results, offsets = [], []
        for i, (cp, off) in enumerate(chunks, 1):
            _check_cancel(cancel)
            _status("transcribing", (i - 1) / len(chunks),
                    f"part {i} of {len(chunks)}" if len(chunks) > 1 else "")
            size_mb = cp.stat().st_size / 1024 / 1024
            _log(f"[API] Chunk {i}/{len(chunks)} → {provider} ({model}, {size_mb:.1f} MB)…")
            last_err = None
            for attempt in range(1, retries + 1):
                try:
                    with open(cp, "rb") as f:
                        r = call(f, model, language)
                    d = r.model_dump() if hasattr(r, "model_dump") else dict(r)
                    results.append(d)
                    offsets.append(off)
                    _log(f"[OK] Chunk {i}/{len(chunks)} done")
                    _status("transcribing", i / len(chunks),
                            f"part {i} of {len(chunks)}" if len(chunks) > 1 else "",
                            (d.get("text") or "").strip() or None)
                    last_err = None
                    break
                except Exception as e:
                    last_err = e
                    _log(f"[WARN] Chunk {i} attempt {attempt}/{retries} failed: {e}")
                    if attempt < retries:
                        _check_cancel(cancel)
                        time.sleep(2 * attempt)
            if last_err is not None:
                raise RuntimeError(f"Chunk {i} failed after {retries} tries: {last_err}")
        _status("transcribing", 1.0)
        _log(f"[API] Stitching {len(results)} chunks…")
        return merge_chunk_results(results, offsets, language)
    finally:
        cleanup_files(tmpdir.glob("*.mp3"))
        try:
            tmpdir.rmdir()
        except OSError:
            pass


def test_api_key(provider: str, api_key: str) -> Tuple[bool, str]:
    """Validate a key with a cheap models-list call. Returns (ok, message)."""
    try:
        if provider == "groq":
            from groq import Groq
            models = Groq(api_key=api_key).models.list()
            names = [m.id for m in models.data or []]
            whisper = [n for n in names if "whisper" in n.lower()]
            return True, f"Connected — Whisper models: {', '.join(whisper) or 'none visible'}"
        if provider == "openai":
            from openai import OpenAI
            models = OpenAI(api_key=api_key).models.list()
            names = [m.id for m in models.data or []]
            ok = any("whisper" in n for n in names)
            return True, "Connected — Whisper available ✓" if ok else "Connected, but no Whisper access"
        return False, f"Unknown provider: {provider}"
    except ImportError as e:
        return False, f"SDK missing: {e} — pip install {provider}"
    except Exception as e:
        friendly = friendly_error(e)
        if friendly.startswith("The API key was rejected"):
            return False, "That key was rejected. Check that all of it was copied."
        return False, friendly if friendly != str(e).strip() else f"Key rejected: {e}"


# ---------------------------------------------------------------------------
# faster-whisper engine + model-cache clarity + confidence + subtitles
# ---------------------------------------------------------------------------

MODEL_SIZES_GB = {"tiny": "75 MB", "base": "150 MB", "small": "500 MB",
                  "medium": "1.5 GB", "large-v2": "3 GB", "large-v3": "3 GB",
                  "large-v3-turbo": "1.6 GB",
                  "whisper-large-v3-turbo": "1.6 GB", "whisper-large-v3": "3 GB",
                  "whisper-1": "n/a (cloud)"}

ENGLISH_PROMPT = ("This is an English language lecture. "
                  "Transcribe only English speech with proper punctuation.")

# The files faster-whisper needs from a model repo (mirrors its own list).
FAST_MODEL_FILES = ["config.json", "preprocessor_config.json", "model.bin",
                    "tokenizer.json", "vocabulary.*"]


# How faster-whisper computes on a CPU. "int8" is about 1.5x faster and uses
# half the memory, but with CTranslate2 4.9 on a 4-core x86 machine its
# multi-threaded encoder gave different output from run to run for the same
# audio (and once a transcript in the wrong language); float32 is repeatable.
CPU_COMPUTE_TYPE = os.environ.get("MOJIDORI_CPU_COMPUTE", "").strip() or "float32"


def initial_prompt_for(language: Optional[str]) -> Optional[str]:
    """The English steering prompt only helps English audio; on anything else
    it pulls the model toward English, so leave it out."""
    return ENGLISH_PROMPT if language == "en" else None


def fast_model_path(model_name: str) -> Optional[str]:
    """Folder of an already-downloaded faster-whisper model, or None."""
    try:
        from faster_whisper.utils import download_model
        path = download_model(model_name, local_files_only=True)
    except Exception:
        return None
    return path if (Path(path) / "model.bin").exists() else None


def model_cached(provider: str, model_name: str) -> bool:
    """True if the model weights are already on disk (no first-run download)."""
    if provider == "local":
        return (Path.home() / ".cache" / "whisper" / f"{model_name}.pt").exists()
    if provider == "fast":
        return fast_model_path(model_name) is not None
    return True  # cloud providers hold the model


def warn_if_downloading(provider: str, model_name: str, progress_cb: Callable = None):
    if not model_cached(provider, model_name):
        size = MODEL_SIZES_GB.get(model_name, "?")
        if progress_cb:
            progress_cb(f"[WARN] First run — downloading {model_name} model (~{size}, one-time). "
                        f"This can take a while; later runs are instant.")


class _NullWriter:
    def write(self, text):
        return len(text)

    def flush(self):
        pass


def _hub_tqdm(report: Callable[[int, int], None]):
    """A tqdm class that draws nothing and reports downloaded bytes instead."""
    from tqdm.auto import tqdm as base_tqdm

    bars: Dict[int, Tuple[float, float]] = {}

    class HubTqdm(base_tqdm):
        def __init__(self, *args, **kwargs):
            kwargs.pop("name", None)
            kwargs["file"] = _NullWriter()
            kwargs["disable"] = False
            self._counts_bytes = kwargs.get("unit") == "B"
            super().__init__(*args, **kwargs)

        def update(self, n=1):
            out = super().update(n)
            if self._counts_bytes:
                bars[id(self)] = (self.n or 0, self.total or 0)
                done, total = max(bars.values(), key=lambda bar: bar[1])
                report(int(done), int(total))
            return out

    return HubTqdm


def _download_fast_model_files(model_name: str, report: Callable[[int, int], None]) -> str:
    import huggingface_hub
    from faster_whisper import utils as fw_utils

    repo = getattr(fw_utils, "_MODELS", {}).get(model_name, model_name)
    try:
        return huggingface_hub.snapshot_download(
            repo, allow_patterns=FAST_MODEL_FILES, tqdm_class=_hub_tqdm(report))
    except TypeError:
        # Older huggingface_hub without tqdm_class: download without byte counts.
        return fw_utils.download_model(model_name)


def ensure_fast_model(
    model_name: str,
    progress_cb: Callable = None,
    status_cb: Callable = None,
    cancel: threading.Event = None,
) -> str:
    """Return the local folder of a faster-whisper model, downloading it on
    first use with byte-level progress."""
    cached = fast_model_path(model_name)
    if cached:
        return cached

    size = MODEL_SIZES_GB.get(model_name, "?")
    if progress_cb:
        progress_cb(f"[WARN] First run — downloading the {model_name} speech model "
                    f"(~{size}, one time). Later runs start right away.")
    if status_cb:
        status_cb("download", None, f"about {size}")

    last = [0.0]

    def _report(done: int, total: int):
        mb = 1024 * 1024
        if total < 30 * mb:  # only the small config files are known so far
            return
        now = time.time()
        if now - last[0] < 0.2 and done < total:
            return
        last[0] = now
        if status_cb:
            status_cb("download", min(1.0, done / total),
                      f"{done / mb:.0f} of {total / mb:.0f} MB")

    box: Dict[str, Any] = {}

    def _work():
        try:
            box["path"] = _download_fast_model_files(model_name, _report)
        except BaseException as e:  # surfaced on the calling thread below
            box["error"] = e

    worker = threading.Thread(target=_work, daemon=True, name="model-download")
    worker.start()
    while worker.is_alive():
        worker.join(0.25)
        _check_cancel(cancel)
    if "error" in box:
        raise RuntimeError(
            "Could not download the speech model. Check your internet "
            f"connection and try again. ({box['error']})") from box["error"]
    if progress_cb:
        progress_cb(f"[OK] Speech model {model_name} downloaded")
    return box["path"]


def phrase_clips(samples, min_clip: float = 3.0) -> List[float]:
    """[start, end, start, end, …] in seconds, cut in the middle of pauses, so
    the language is detected per phrase. The clips cover all of the audio: voice
    detection only picks where to cut, because it misses quiet speech."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    total = len(samples) / WHISPER_RATE
    speech = get_speech_timestamps(
        samples, VadOptions(min_silence_duration_ms=300, speech_pad_ms=0))
    cuts = [0.0]
    for a, b in zip(speech, speech[1:]):
        cut = (a["end"] + b["start"]) / 2 / WHISPER_RATE
        if cut - cuts[-1] >= min_clip and total - cut >= min_clip:
            cuts.append(cut)
    cuts.append(total)
    return [t for pair in zip(cuts, cuts[1:]) for t in pair]


def transcribe_via_faster_whisper(
    audio_path: Path,
    model_name: str = "small",
    language: str = None,
    device: str = "auto",
    progress_cb: Callable = None,
    status_cb: Callable = None,
    cancel: threading.Event = None,
) -> Dict[str, Any]:
    """Same guards as local Whisper, ~4x faster via CTranslate2."""
    def _log(msg):
        if progress_cb:
            progress_cb(msg)

    def _status(stage, progress=None, detail="", text=None):
        if status_cb:
            status_cb(stage, progress, detail, text)

    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise RuntimeError("faster-whisper missing — run: pip install faster-whisper")

    mixed = language == MIXED
    model_dir = ensure_fast_model(model_name, progress_cb, status_cb, cancel)
    _check_cancel(cancel)

    def _run(device: str, compute: str) -> Dict[str, Any]:
        _status("loading")
        _log(f"[STEP 3/4] Loading faster-whisper ({model_name}) on {device}/{compute}…")
        fw = WhisperModel(model_dir, device=device, compute_type=compute)
        _check_cancel(cancel)

        # Decode with our own FFmpeg and hand over raw samples: the engine's
        # built-in decoder depends on a PyAV version that matches it.
        samples = decode_pcm16k(audio_path)
        _check_cancel(cancel)

        _log("[STEP 3/4] Transcribing (fast engine — watch it go)…")
        _status("transcribing", 0.0)
        segments_gen, info = fw.transcribe(
            samples,
            language=None if mixed else language,
            multilingual=mixed,
            clip_timestamps=phrase_clips(samples) if mixed else "0",
            task="transcribe",
            condition_on_previous_text=False,
            compression_ratio_threshold=2.4,
            log_prob_threshold=-1.0,
            no_speech_threshold=0.6,
            temperature=(0.0, 0.2, 0.4, 0.6, 0.8, 1.0),
            initial_prompt=initial_prompt_for(language),
        )
        if not language:
            _log(f"[OK] Detected language: {LANG_NAMES.get(info.language, info.language)} "
                 f"({info.language_probability * 100:.0f}% sure)")
        total = float(info.duration or 0)
        segs = []
        for s in segments_gen:
            _check_cancel(cancel)
            segs.append({"start": float(s.start), "end": float(s.end), "text": s.text,
                         "avg_logprob": float(s.avg_logprob),
                         "no_speech_prob": float(s.no_speech_prob)})
            detail = (f"{format_timestamp(s.end)} of {format_timestamp(total)}"
                      if total > 0 else "")
            progress = min(1.0, float(s.end) / total) if total > 0 else None
            _status("transcribing", progress, detail, (s.text or "").strip() or None)
        _status("transcribing", 1.0)
        return {"text": " ".join(s["text"].strip() for s in segs),
                "segments": segs,
                "language": MIXED if mixed else info.language,
                "duration": float(info.duration),
                "device": device}

    if device == "auto":
        device = "cuda" if gpu_usable("fast") else "cpu"
    if device != "cuda":
        return _run(device, CPU_COMPUTE_TYPE)
    try:
        return _run("cuda", gpu.compute_type())
    except Cancelled:
        raise
    except Exception as e:
        # A driver that is too old, a card that is out of memory, a missing
        # library: none of them should cost the user the transcript.
        _log(f"[WARN] {gpu.failed(e)}")
        _log("[WARN] Carrying on with the processor, which is slower.")
        return _run("cpu", CPU_COMPUTE_TYPE)


UNCERTAIN_LOGPROB = -0.8  # avg_logprob below this ⇒ worth a re-listen
MAX_FLAGGED = 30


def uncertain_segments(result: Dict[str, Any],
                       threshold: float = UNCERTAIN_LOGPROB) -> List[Dict[str, Any]]:
    """Segments the model itself scored as shaky. Empty list if unscored."""
    out = []
    for seg in result.get("segments", []) or []:
        lp = seg.get("avg_logprob")
        if lp is None:
            continue
        try:
            if float(lp) < threshold:
                out.append(seg)
        except (TypeError, ValueError):
            continue
    return out


def _srt_stamp(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    return f"{ms//3600000:02d}:{(ms//60000)%60:02d}:{(ms//1000)%60:02d},{ms%1000:03d}"


def _wrap_sub(text: str, width: int = 84) -> str:
    if len(text) <= width:
        return text
    cut = text.rfind(" ", 0, width)
    cut = cut if cut > width // 2 else width
    return text[:cut].rstrip() + "\n" + text[cut:].strip()


def write_srt(segments: List[Dict[str, Any]], path: Path):
    lines = []
    n = 0
    for seg in segments:
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        n += 1
        lines += [str(n),
                  f"{_srt_stamp(seg.get('start', 0))} --> {_srt_stamp(seg.get('end', 0))}",
                  _wrap_sub(text), ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def write_vtt(segments: List[Dict[str, Any]], path: Path):
    lines = ["WEBVTT", ""]
    for seg in segments:
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        lines += [f"{_srt_stamp(seg.get('start', 0)).replace(',', '.')} --> "
                  f"{_srt_stamp(seg.get('end', 0)).replace(',', '.')}",
                  _wrap_sub(text), ""]
    path.write_text("\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------------------------
# Main transcription entry points
# ---------------------------------------------------------------------------

def decode_pcm16k(path: Path):
    """Decode to the float32 mono 16 kHz array classic Whisper expects, using
    our own FFmpeg so nothing has to be on PATH."""
    import numpy as np

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("FFmpeg is missing, so this file can't be read.")
    r = subprocess.run(
        [ffmpeg, "-nostdin", "-threads", "0", "-i", str(path), "-f", "s16le",
         "-ac", "1", "-acodec", "pcm_s16le", "-ar", str(WHISPER_RATE), "-"],
        capture_output=True, stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
    if r.returncode != 0:
        reason = _ffmpeg_reason(r.stderr.decode("utf-8", "replace"))
        raise RuntimeError(f"Could not read {Path(path).name}: {reason}.")
    return np.frombuffer(r.stdout, np.int16).flatten().astype(np.float32) / 32768.0


def transcribe_file(
    input_file: Path,
    processed_folder: Path,
    model_name: str = "small",
    language: str = None,
    normalize: bool = True,
    include_timestamps: bool = True,
    include_segments: bool = True,
    device: str = "auto",
    provider: str = "fast",
    api_key: str = None,
    target_dbfs: float = None,
    highpass: bool = True,
    progress_cb: Callable = None,
    status_cb: Callable = None,
    cancel: threading.Event = None,
) -> dict:
    """Transcribe one file into processed_folder/<name>/. Raises Cancelled if
    `cancel` is set along the way; a failed or cancelled run leaves nothing
    half-written behind."""
    input_file = Path(input_file)
    base_name = input_file.stem
    lecture_dir = processed_folder / base_name
    existed = lecture_dir.exists()
    lecture_dir.mkdir(parents=True, exist_ok=True)
    made: List[Path] = []
    try:
        return _transcribe_file(
            input_file, lecture_dir, made, model_name, language, normalize,
            include_timestamps, include_segments, device, provider, api_key,
            target_dbfs, highpass, progress_cb, status_cb, cancel)
    except BaseException:
        if existed:
            cleanup_files(made)
        else:
            shutil.rmtree(lecture_dir, ignore_errors=True)
        raise


def _transcribe_file(
    input_file: Path, lecture_dir: Path, made: List[Path],
    model_name, language, normalize, include_timestamps, include_segments,
    device, provider, api_key, target_dbfs, highpass,
    progress_cb, status_cb, cancel,
) -> dict:
    t0 = time.time()
    base_name = input_file.stem

    def _log(msg):
        if progress_cb:
            progress_cb(msg)

    def _status(stage, progress=None, detail="", text=None):
        if status_cb:
            status_cb(stage, progress, detail, text)

    _log(f"[STEP 1/4] Input: {input_file.name} ({input_file.stat().st_size/1024/1024:.1f} MB)")
    recorded = recording_datetime(input_file)
    _log(f"[AUDIO] Recorded {recorded.strftime('%Y-%m-%d %H:%M')}")

    # — audio pipeline —
    _status("audio")
    _log("[STEP 2/4] Audio pipeline…")
    audio_file = input_file
    enhanced = None
    audio_info: Dict[str, Any] = {}
    if normalize:
        try:
            enhanced, before, after = clean_and_normalize(
                input_file, lecture_dir, target_dbfs=target_dbfs,
                highpass=highpass, progress_cb=_log)
            audio_info = {"before": before.summary(),
                          "after": after.summary() if after else "unchanged (already optimal)"}
            if enhanced:
                audio_file = enhanced
                made.append(enhanced)
        except RuntimeError as e:
            _log(f"[ERR] Audio pipeline: {e}")
            raise
    else:
        try:
            rep = analyze_audio(input_file)
            audio_info = {"before": rep.summary(), "after": "skipped (normalization off)"}
            _log(f"[AUDIO] {rep.summary()} (normalization disabled)")
        except RuntimeError as e:
            _log(f"[ERR] {e}")
            raise
    _check_cancel(cancel)

    # — transcription —
    _log("[STEP 3/4] Transcription…")
    key = resolve_api_key(provider, api_key)
    if provider in ("groq", "openai"):
        if not key:
            raise RuntimeError(
                f"No API key for {PROVIDERS[provider]['label']}. Add one in Settings.")
        _log(f"[API] Provider: {provider} · model: {model_name}")
        _status("transcribing", 0.0)
        wp_result = transcribe_via_api(
            audio_file, provider, key, model=model_name,
            language=language, progress_cb=_log, status_cb=status_cb, cancel=cancel)
    elif provider == "fast":
        wp_result = transcribe_via_faster_whisper(
            audio_file, model_name=model_name, language=language,
            device=device, progress_cb=_log, status_cb=status_cb, cancel=cancel)
    else:
        try:
            import whisper
        except ImportError:
            raise RuntimeError(
                "Classic Whisper is not installed — run: "
                "pip install -r requirements-classic.txt")
        if device == "auto":
            device = "cuda" if check_cuda() else "cpu"
        if not model_cached("local", model_name):
            _status("download", None, f"about {MODEL_SIZES_GB.get(model_name, '?')}")
        warn_if_downloading("local", model_name, _log)
        _log(f"[STEP 3/4] Loading local Whisper ({model_name}) on {device}…")
        model = whisper.load_model(model_name, device=device)
        _check_cancel(cancel)
        _status("transcribing", None)
        _log("[STEP 3/4] Transcribing (this is the slow part — watch GPU/CPU)…")
        samples = decode_pcm16k(audio_file)
        wp_result = model.transcribe(
            samples,
            language=language,
            verbose=False,
            task="transcribe",
            fp16=(device == "cuda"),
            # Accuracy guards: never let one bad window poison the rest,
            # retry failed windows at higher temperatures, drop low-confidence
            # and repetitive (hallucinated) segments.
            condition_on_previous_text=False,
            temperature=(0.0, 0.2, 0.4, 0.6, 0.8, 1.0),
            compression_ratio_threshold=2.4,
            logprob_threshold=-1.0,
            no_speech_threshold=0.6,
            initial_prompt=initial_prompt_for(language),
        )
        wp_result.setdefault("duration", len(samples) / WHISPER_RATE)
    _check_cancel(cancel)

    # — format & save —
    _status("saving")
    _log("[STEP 4/4] Formatting + saving…")
    engine = (f"{provider} {model_name}" if provider in ("local", "fast")
              else f"{provider}/{model_name}")
    formatted = format_transcript(wp_result, include_timestamps, include_segments,
                                  title=base_name, meta={"engine": engine},
                                  recorded=recorded)
    transcript_path = lecture_dir / f"{base_name}_transcript.txt"
    json_path = lecture_dir / f"{base_name}_transcript_raw.json"
    srt_path = lecture_dir / f"{base_name}.srt"
    vtt_path = lecture_dir / f"{base_name}.vtt"
    transcript_path.write_text(formatted, encoding="utf-8")
    json_path.write_text(json.dumps(wp_result, indent=2, ensure_ascii=False), encoding="utf-8")
    write_srt(wp_result.get("segments", []) or [], srt_path)
    write_vtt(wp_result.get("segments", []) or [], vtt_path)
    _log(f"[OK] Saved: {transcript_path.name} + {srt_path.name} + {vtt_path.name}")

    elapsed = time.time() - t0
    stats = {
        "name": base_name,
        "language": wp_result.get("language", "Unknown"),
        "duration_min": round(wp_result.get("duration", 0) / 60, 1),
        "chars": len(formatted),
        "uncertain": len(uncertain_segments(wp_result)),
        "elapsed_min": round(elapsed / 60, 1),
        "provider": provider,
    }
    _log(f"[OK] Done in {elapsed/60:.1f} min — {stats['duration_min']} min audio, "
         f"{stats['chars']} chars → {transcript_path.name}")

    return {
        "transcript_text": formatted,
        "transcript_path": str(transcript_path),
        "json_path": str(json_path),
        "srt_path": str(srt_path),
        "vtt_path": str(vtt_path),
        "enhanced_path": str(enhanced) if enhanced else None,
        "audio": audio_info,
        "stats": stats,
    }


def transcribe_queue(
    queue_folder: Path,
    processed_folder: Path,
    model_name: str = "small",
    language: str = None,
    normalize: bool = True,
    include_timestamps: bool = True,
    include_segments: bool = True,
    device: str = "auto",
    provider: str = "fast",
    api_key: str = None,
    target_dbfs: float = None,
    highpass: bool = True,
    archive_dir: Path = None,
    progress_cb: Callable = None,
    status_cb: Callable = None,
    cancel: threading.Event = None,
) -> dict:
    files = get_audio_files(queue_folder)
    if not files:
        if progress_cb:
            progress_cb("[WARN] Queue is empty — drop files into queue/ and retry.")
        return {"total": 0, "successful": 0, "failed": 0, "results": []}

    if progress_cb:
        progress_cb(f"[STEP 0/4] {len(files)} file(s) queued · provider={provider} · model={model_name}")

    results, successful, failed = [], 0, 0
    for i, f in enumerate(files, 1):
        def _log(msg, _f=f, _i=i, _n=len(files)):
            if progress_cb:
                progress_cb(f"[{_i}/{_n} {Path(_f).name}] {msg}")
        try:
            r = transcribe_file(
                f, processed_folder, model_name=model_name, language=language,
                normalize=normalize, include_timestamps=include_timestamps,
                include_segments=include_segments, device=device, provider=provider,
                api_key=api_key, target_dbfs=target_dbfs, highpass=highpass,
                progress_cb=_log, status_cb=status_cb, cancel=cancel)
            if archive_dir is not None:
                try:
                    dest = archive_original(f, archive_dir)
                    _log(f"[OK] Original archived → archive/{dest.parent.name}/{dest.name}")
                except Exception as e:
                    _log(f"[WARN] Could not archive original: {e}")
            results.append({"file": f.name, "ok": True, **r["stats"]})
            successful += 1
        except Cancelled:
            if progress_cb:
                progress_cb(f"[{i}/{len(files)} {f.name}] [WARN] Cancelled")
            break
        except Exception as e:
            if progress_cb:
                progress_cb(f"[{i}/{len(files)} {f.name}] [ERR] {e}")
            results.append({"file": f.name, "ok": False, "error": str(e)})
            failed += 1

    return {"total": len(files), "successful": successful,
            "failed": failed, "results": results}


# ---------------------------------------------------------------------------
# Zip archiving
# ---------------------------------------------------------------------------

def archive_to_zip(original_file: Path, zip_path: Path, class_code: str) -> bool:
    try:
        mode = 'a' if zip_path.exists() else 'w'
        with zipfile.ZipFile(zip_path, mode, zipfile.ZIP_DEFLATED) as zf:
            zf.write(original_file, f"{class_code}/{original_file.name}")
        return True
    except Exception:
        return False


def archive_original(src: Path, archive_dir: Path) -> Path:
    """Move a finished original into archive/<ClassCode>/ (collision-safe)."""
    dest_dir = archive_dir / extract_class_code(src.name)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    n = 1
    while dest.exists():
        dest = dest_dir / f"{src.stem}_{n}{src.suffix}"
        n += 1
    shutil.move(str(src), str(dest))
    return dest


def maybe_ping_ntfy(subject: str, message: str) -> bool:
    """POST a phone notification via ntfy if NTFY_TOPIC is configured.

    Env: NTFY_URL (default https://ntfy.sh), NTFY_TOPIC (unset = silent no-op).
    Never raises — returns True only if the ping was accepted.
    """
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return False
    url = os.environ.get("NTFY_URL", "https://ntfy.sh").rstrip("/")
    try:
        req = urllib.request.Request(
            f"{url}/{topic}", data=message.encode("utf-8"),
            headers={"Title": subject[:200]}, method="POST")
        with urllib.request.urlopen(req, timeout=10):
            pass
        return True
    except Exception:
        return False
