"""faster-whisper: model download (with progress + checksum), loading, transcription.

Models are downloaded by us rather than by huggingface_hub, so we can show progress in
the UI, verify SHA-256, resume partial downloads, and use a mirror (ModelScope) when
huggingface.co is blocked."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

log = logging.getLogger("clipper.whisper")

SAMPLE_RATE = 16000
NEEDED = {"model.bin", "config.json", "tokenizer.json", "vocabulary.txt", "vocabulary.json",
          "preprocessor_config.json"}

# ModelScope mirrors of the Systran models (uploaded by the GPUStack project)
MODELSCOPE_REPOS = {
    "tiny": "gpustack/faster-whisper-tiny", "base": "gpustack/faster-whisper-base",
    "small": "gpustack/faster-whisper-small", "medium": "gpustack/faster-whisper-medium",
    "large-v2": "gpustack/faster-whisper-large-v2", "large-v3": "gpustack/faster-whisper-large-v3",
    "large": "gpustack/faster-whisper-large-v3",
}


class ModelError(Exception):
    pass


@dataclass
class RemoteFile:
    path: str
    size: int
    sha256: str | None
    url: str


def _get_json(url: str) -> dict | list:
    req = urllib.request.Request(url, headers={"User-Agent": "clipper"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def _list_files(name: str, source: str) -> list[RemoteFile]:
    if source == "modelscope":
        repo = MODELSCOPE_REPOS.get(name)
        if not repo:
            raise ModelError(f"Model {name!r} is not available on the ModelScope mirror. "
                             f"Available: {', '.join(sorted(MODELSCOPE_REPOS))}.")
        data = _get_json(f"https://modelscope.cn/api/v1/models/{repo}/repo/files?Revision=master")
        files = (data.get("Data") or {}).get("Files") or []  # type: ignore[union-attr]
        return [RemoteFile(f["Path"], int(f["Size"]), f.get("Sha256"),
                           f"https://modelscope.cn/api/v1/models/{repo}/repo?Revision=master&FilePath="
                           + urllib.parse.quote(f["Path"]))
                for f in files if f["Path"] in NEEDED]
    from faster_whisper.utils import _MODELS

    repo = _MODELS.get(name)
    if not repo:
        raise ModelError(f"Unknown whisper model {name!r}. Use one of: {', '.join(sorted(_MODELS))}.")
    data = _get_json(f"https://huggingface.co/api/models/{repo}/tree/main")
    return [RemoteFile(f["path"], int(f.get("size") or 0), (f.get("lfs") or {}).get("oid"),
                       f"https://huggingface.co/{repo}/resolve/main/{urllib.parse.quote(f['path'])}")
            for f in data if f.get("type") == "file" and f["path"] in NEEDED]  # type: ignore[union-attr]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def model_dir(models_root: Path, name: str) -> Path:
    return models_root / name


def is_local_model(name: str) -> bool:
    return (Path(name).expanduser() / "model.bin").exists()


def ensure_model(name: str, models_root: Path, source: str,
                 on_progress: Callable[[float, str], None] | None = None,
                 cancel: threading.Event | None = None) -> Path:
    """Return a folder containing the CTranslate2 model, downloading it if needed."""
    if is_local_model(name):
        return Path(name).expanduser()
    dest = model_dir(models_root, name)
    if (dest / ".complete").exists():
        return dest
    try:
        files = _list_files(name, source)
    except ModelError:
        raise
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        host = "huggingface.co" if source == "huggingface" else "modelscope.cn"
        hint = (" huggingface.co looks blocked on this network: set transcribe.model_source: modelscope"
                " in config.yaml to use the ModelScope mirror.") if source == "huggingface" else ""
        raise ModelError(f"Could not reach {host} to download the {name!r} model ({e}).{hint}") from e
    if not any(f.path == "model.bin" for f in files):
        raise ModelError(f"No model.bin found for {name!r} on {source}.")

    dest.mkdir(parents=True, exist_ok=True)
    total = sum(f.size for f in files) or 1
    done_bytes = 0
    for f in files:
        target = dest / f.path
        if target.exists() and target.stat().st_size == f.size:
            done_bytes += f.size
            continue
        part = target.with_name(target.name + ".part")
        have = part.stat().st_size if part.exists() else 0
        req = urllib.request.Request(f.url, headers={"User-Agent": "clipper",
                                                     **({"Range": f"bytes={have}-"} if have else {})})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                if have and r.status != 206:      # server ignored Range: start over
                    have = 0
                with part.open("ab" if have else "wb") as out:
                    got = have
                    while True:
                        if cancel is not None and cancel.is_set():
                            from .steps.base import Cancelled
                            raise Cancelled()
                        buf = r.read(1 << 20)
                        if not buf:
                            break
                        out.write(buf)
                        got += len(buf)
                        if on_progress:
                            on_progress((done_bytes + got) / total,
                                        f"Downloading {name} model {(done_bytes + got) / 1e6:,.0f}"
                                        f" / {total / 1e6:,.0f} MB (one-time)")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise ModelError(f"Model download interrupted ({e}). Resume the job to continue.") from e
        if f.sha256 and len(f.sha256) == 64:
            if on_progress:
                on_progress((done_bytes + f.size) / total, f"Verifying {f.path}")
            if _sha256(part) != f.sha256:
                part.unlink()
                raise ModelError(f"Checksum mismatch for {f.path} of model {name!r}; the broken file was"
                                 " deleted. Resume the job to download it again.")
        part.replace(target)
        done_bytes += f.size
    (dest / ".complete").write_text(source)
    return dest


# ---- loading ------------------------------------------------------------------
_cache: dict[tuple, object] = {}
_cache_lock = threading.Lock()


def load_model(path: Path, device: str):
    """Load (and cache) a WhisperModel. Falls back to CPU if CUDA libraries are missing."""
    from faster_whisper import WhisperModel

    key = (str(path), device)
    with _cache_lock:
        if key in _cache:
            return _cache[key], device
        _cache.clear()   # one model in memory at a time: they are big
        try:
            if device == "cuda":
                m = WhisperModel(str(path), device="cuda", compute_type="float16")
            else:
                m = WhisperModel(str(path), device="cpu", compute_type="int8",
                                 cpu_threads=os.cpu_count() or 4)
        except Exception as e:
            if device != "cuda":
                raise
            log.warning("CUDA load failed (%s); falling back to CPU", e)
            return load_model(path, "cpu")
        _cache[key] = m
        return m, device


# ---- audio ------------------------------------------------------------------
def read_wav(path: Path, start_s: float, end_s: float) -> np.ndarray:
    """Read a slice of a 16 kHz mono 16-bit WAV as float32 in [-1, 1]."""
    import wave

    with wave.open(str(path), "rb") as w:
        if w.getframerate() != SAMPLE_RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ModelError(f"{path.name} is not 16 kHz mono 16-bit; rerun the fetch step.")
        n = w.getnframes()
        a = max(0, int(start_s * SAMPLE_RATE))
        b = min(n, int(end_s * SAMPLE_RATE))
        w.setpos(a)
        raw = w.readframes(max(0, b - a))
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def wav_duration(path: Path) -> float:
    import wave

    with wave.open(str(path), "rb") as w:
        return w.getnframes() / w.getframerate()


def quiet_point(path: Path, around: float, search: float = 15.0) -> float:
    """The quietest 200 ms within ±search seconds of `around`, so chunk boundaries
    fall between words instead of cutting one in half."""
    lo = max(0.0, around - search)
    audio = read_wav(path, lo, around + search)
    win = int(0.2 * SAMPLE_RATE)
    if len(audio) < win * 2:
        return around
    n = len(audio) // win
    energy = (audio[: n * win].reshape(n, win) ** 2).mean(axis=1)
    return lo + (int(np.argmin(energy)) + 0.5) * win / SAMPLE_RATE


def transcribe_array(model, audio: np.ndarray, language: str | None, *, offset: float = 0.0,
                     beam_size: int = 5, on_segment: Callable[[float], None] | None = None,
                     cancel: threading.Event | None = None) -> tuple[list[dict], str, float]:
    """Transcribe float32 audio. Returns (segments, language, language_probability);
    all times are shifted by `offset` so they are VOD times."""
    segments, info = model.transcribe(
        audio, language=language, beam_size=beam_size, word_timestamps=True,
        vad_filter=True, vad_parameters={"min_silence_duration_ms": 500},
        condition_on_previous_text=False,   # avoids repeated-text loops on long noisy audio
    )
    out: list[dict] = []
    for s in segments:
        if cancel is not None and cancel.is_set():
            from .steps.base import Cancelled
            raise Cancelled()
        text = s.text.strip()
        if not text:
            continue
        out.append({
            "start": round(s.start + offset, 2), "end": round(s.end + offset, 2), "text": text,
            "words": [{"start": round(w.start + offset, 2), "end": round(w.end + offset, 2),
                       "word": w.word, "p": round(w.probability, 3)} for w in (s.words or [])],
        })
        if on_segment:
            on_segment(s.end)
    return out, info.language, info.language_probability
