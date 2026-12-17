"""ffmpeg / ffprobe helpers: probe a file, extract audio with progress."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from .steps.base import Cancelled, StepError


def probe(path: Path) -> dict:
    """Duration, title and stream info of a media file."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True,
    )
    if out.returncode != 0:
        raise StepError(f"ffprobe could not read {path.name}: {out.stderr.strip()[:300]}")
    data = json.loads(out.stdout or "{}")
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    return {
        "duration": float(fmt.get("duration") or 0) or None,
        "title": (fmt.get("tags") or {}).get("title"),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "width": video.get("width") if video else None,
        "height": video.get("height") if video else None,
    }


STALL_SECONDS = 180


def run_ffmpeg(args: list[str], duration: float | None,
               on_progress: Callable[[float], None] | None = None,
               cancel: threading.Event | None = None, log: Callable[[str], None] | None = None) -> None:
    """Run ffmpeg, reporting 0..1 progress parsed from `-progress pipe:1`. ffmpeg is killed if
    it prints no progress for STALL_SECONDS (it reports every ~0.5 s while working)."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
           "-progress", "pipe:1", "-nostats", *args]
    if log:
        log("$ " + " ".join(cmd))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    stderr_lines: list[str] = []
    t = threading.Thread(target=lambda: stderr_lines.extend(proc.stderr), daemon=True)  # type: ignore[arg-type]
    t.start()
    last = [time.monotonic()]
    stalled = threading.Event()

    def watchdog() -> None:
        while proc.poll() is None:
            if time.monotonic() - last[0] > STALL_SECONDS:
                stalled.set()
                proc.kill()
                return
            time.sleep(2)
    threading.Thread(target=watchdog, daemon=True).start()
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            last[0] = time.monotonic()
            if cancel is not None and cancel.is_set():
                proc.kill()
                raise Cancelled()
            key, _, val = line.strip().partition("=")
            if key == "out_time_us" and duration and on_progress and val.isdigit():
                on_progress(min(1.0, int(val) / 1e6 / duration))
        proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
    t.join(timeout=2)
    if stalled.is_set():
        if log:
            log(f"ffmpeg made no progress for {STALL_SECONDS} s and was stopped")
        raise StepError(f"ffmpeg stopped responding (no progress for {STALL_SECONDS} s). Try again.")
    if proc.returncode != 0:
        err = "".join(stderr_lines).strip()
        if log and err:
            log(err)
        raise StepError(f"ffmpeg failed: {err.splitlines()[-1] if err else 'exit code ' + str(proc.returncode)}")


def extract_audio(src: Path, dst: Path, duration: float | None,
                  start: float | None = None, end: float | None = None, **kw) -> None:
    """Write 16 kHz mono 16-bit WAV: the format whisper wants, and cheap to analyse."""
    args: list[str] = []
    if start:
        args += ["-ss", f"{start:.3f}"]
    args += ["-i", str(src)]
    if end:
        args += ["-t", f"{end - (start or 0):.3f}"]
    args += ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)]
    span = (end or duration or 0) - (start or 0) if (end or duration) else None
    tmp = dst.with_suffix(".part.wav")
    args[-1] = str(tmp)
    run_ffmpeg(args, span, **kw)
    tmp.replace(dst)
