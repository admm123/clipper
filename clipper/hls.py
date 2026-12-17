"""Download a time range of an HLS VOD (Twitch, Kick) by fetching only the media segments
that cover it, then cutting locally.

Why not yt-dlp's download_ranges: that streams the range through ffmpeg's HLS demuxer, which
in ffmpeg 6.x sometimes hangs forever on these playlists (observed on Kick: the same section
stalled 3 times in a row while plain segment downloads always worked). Fetching segments
ourselves gives each request a timeout and retries, and ffmpeg then only reads local files."""

from __future__ import annotations

import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import media
from .steps.base import Cancelled, StepError

SEGMENT_TIMEOUT = 30        # seconds per request
SEGMENT_RETRIES = 4
PARALLEL_SEGMENTS = 4
_INFO_TTL = 600             # reuse yt-dlp's answer for the same VOD for 10 minutes


class Unsupported(Exception):
    """This stream can't be fetched segment by segment; use the yt-dlp path instead."""


@dataclass
class Segment:
    start: float
    duration: float
    url: str


@dataclass
class Playlist:
    segments: list[Segment]
    init_url: str | None
    headers: dict


_info_cache: dict[tuple[str, str], tuple[float, dict]] = {}
_info_lock = threading.Lock()


def _http_get(url: str, headers: dict, timeout: float = SEGMENT_TIMEOUT) -> bytes:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def resolve_format(url: str, fmt: str, base_opts: dict) -> dict:
    """yt-dlp's chosen format for the VOD (cached briefly: one lookup per job, not per section)."""
    key = (url, fmt)
    with _info_lock:
        hit = _info_cache.get(key)
        if hit and time.time() - hit[0] < _INFO_TTL:
            return hit[1]
    import yt_dlp
    with yt_dlp.YoutubeDL({**base_opts, "format": fmt, "quiet": True}) as y:
        info = y.extract_info(url, download=False)
    chosen = (info.get("requested_formats") or [info])
    if len(chosen) != 1:
        raise Unsupported("separate video and audio streams")
    f = chosen[0]
    if not str(f.get("protocol", "")).startswith("m3u8"):
        raise Unsupported(f"protocol {f.get('protocol')}")
    with _info_lock:
        _info_cache[key] = (time.time(), f)
    return f


def parse_playlist(text: str, base_url: str, headers: dict) -> Playlist:
    if "#EXT-X-STREAM-INF" in text:
        raise Unsupported("master playlist")
    segs: list[Segment] = []
    t = 0.0
    dur: float | None = None
    init = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#EXT-X-KEY") and "METHOD=NONE" not in line:
            raise Unsupported("encrypted stream")
        if line.startswith("#EXT-X-MAP"):
            uri = line.split("URI=", 1)[1].split(",")[0].strip('"')
            init = urllib.parse.urljoin(base_url, uri)
        elif line.startswith("#EXTINF:"):
            dur = float(line[8:].split(",")[0])
        elif line and not line.startswith("#") and dur is not None:
            segs.append(Segment(t, dur, urllib.parse.urljoin(base_url, line)))
            t += dur
            dur = None
    if not segs:
        raise Unsupported("no segments in playlist")
    return Playlist(segs, init, headers)


def load_playlist(fmt: dict) -> Playlist:
    headers = dict(fmt.get("http_headers") or {})
    url = fmt["url"]
    try:
        text = _http_get(url, headers).decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise Unsupported(f"playlist not readable: {e}") from e
    return parse_playlist(text, url, headers)


def _fetch(url: str, dst: Path, headers: dict, cancel: threading.Event | None) -> None:
    last: Exception | None = None
    for attempt in range(SEGMENT_RETRIES):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        try:
            data = _http_get(url, headers)
            tmp = dst.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(dst)
            return
        except Cancelled:
            raise
        except Exception as e:      # URLError, timeouts, IncompleteRead (cut-off transfer), ...
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise StepError(f"A video piece failed to download {SEGMENT_RETRIES} times: {last}")


def download_range(pl: Playlist, start: float, end: float, out: Path,
                   log: Callable[[str], None], cancel: threading.Event | None = None) -> None:
    """Fetch the segments covering [start, end] (seconds into the VOD) and cut them to an MP4."""
    picked = [s for s in pl.segments if s.start + s.duration > start and s.start < end]
    if not picked:
        raise StepError(f"{start:.0f}–{end:.0f}s is outside the VOD.")
    work = out.parent / (out.stem + ".pieces")
    work.mkdir(exist_ok=True)
    files = [work / f"{i:04d}.ts" for i in range(len(picked))]
    jobs = [(s.url, f) for s, f in zip(picked, files) if not f.exists()]
    if pl.init_url:
        init_file = work / "init.mp4"
        if not init_file.exists():
            jobs.append((pl.init_url, init_file))
    with ThreadPoolExecutor(PARALLEL_SEGMENTS) as pool:
        for fut in [pool.submit(_fetch, u, f, pl.headers, cancel) for u, f in jobs]:
            fut.result()
    joined = work / ("joined.mp4" if pl.init_url else "joined.ts")
    with open(joined, "wb") as w:
        if pl.init_url:
            w.write((work / "init.mp4").read_bytes())
        for f in files:
            w.write(f.read_bytes())
    offset = max(0.0, start - picked[0].start)
    tmp_out = out.with_suffix(".part.mp4")
    media.run_ffmpeg(["-ss", f"{offset:.3f}", "-i", str(joined), "-t", f"{end - start:.3f}",
                      "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart",
                      "-f", "mp4", str(tmp_out)], end - start, cancel=cancel, log=log)
    tmp_out.replace(out)
    for f in work.iterdir():
        f.unlink()
    work.rmdir()


def measure_shift(pl: Playlist, audio_wav: Path, audio_offset: float, audio_end: float,
                  work: Path, log: Callable[[str], None]) -> float | None:
    """The job's audio was cut by ffmpeg, whose idea of "second X" in an HLS VOD can differ
    from the playlist's by a constant (14.9 s on one Kick VOD). Download one segment from the
    middle of the audio, find it in the audio, and return audio_time - playlist_time."""
    from . import video
    work.mkdir(parents=True, exist_ok=True)
    mid = (audio_offset + audio_end) / 2
    cands = sorted(pl.segments, key=lambda s: abs(s.start - mid))[:3]
    for seg in cands:
        f = work / "shift_probe.ts"
        try:
            _fetch(seg.url, f, pl.headers, None)
            t0, conf = video.align_segment(f, audio_wav, audio_offset, seg.start, search=60.0)
        except (StepError, OSError) as e:
            log(f"timing probe failed: {e}")
            continue
        finally:
            f.unlink(missing_ok=True)
        if conf >= 0.6:
            shift = round(t0 - seg.start, 3)
            log(f"playlist time vs audio time: {shift:+.2f} s (match {conf:.2f})")
            return shift
    return None
