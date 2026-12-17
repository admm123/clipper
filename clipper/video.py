"""Video: download sections around highlights, render vertical 9:16 clips."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import media
from .steps.base import StepError

PREVIEW = (540, 960)
FINAL = (1080, 1920)

# Only one render at a time (job runner + on-demand renders from the UI share the CPU/GPU).
render_lock = threading.Lock()


# ---- section download ----------------------------------------------------------
def video_format(max_height: int) -> str:
    """Prefer H.264 (fast to decode on CPU) at <= max_height."""
    return (f"bv*[height<={max_height}][vcodec^=avc1]+ba[acodec^=mp4a]/"
            f"bv*[height<={max_height}][vcodec^=avc1]+ba/"
            f"b[height<={max_height}]/bv*[height<={max_height}]+ba/b")


SECTION_STALL_SECONDS = 60


def _kill_ffmpeg_writing(stem: Path) -> int:
    """Kill ffmpeg processes started by this process that write `stem`.* (yt-dlp runs ffmpeg
    for section downloads and gives no handle to it). Linux/WSL only; elsewhere a no-op."""
    import os
    import signal
    me, killed = os.getpid(), 0
    proc = Path("/proc")
    if not proc.exists():
        return 0
    for d in proc.iterdir():
        if not d.name.isdigit():
            continue
        try:
            status = (d / "status").read_text()
            ppid = int(next(l.split()[1] for l in status.splitlines() if l.startswith("PPid:")))
            cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except (OSError, StopIteration, ValueError):
            continue
        if ppid == me and "ffmpeg" in cmd.split(" ", 1)[0] and str(stem) in cmd:
            try:
                os.kill(int(d.name), signal.SIGKILL)
                killed += 1
            except OSError:
                pass
    return killed


def _salvage(stem: Path, out: Path, want: float, log: Callable[[str], None]) -> bool:
    """ffmpeg 6.x sometimes hangs on HLS while shutting down, after the file is complete.
    Keep the file if it is a readable video covering (nearly) the whole section."""
    for part in sorted(out.parent.glob(stem.name + ".part*")):
        try:
            info = media.probe(part)
        except Exception:
            continue
        if info.get("width") and (info.get("duration") or 0) >= want * 0.95:
            part.replace(out)
            log(f"{out.name}: ffmpeg hung after finishing; the file is complete, keeping it")
            return True
    return False


def hls_shift(url: str, max_height: int, audio_wav: Path, audio_offset: float, audio_end: float,
              work: Path, log: Callable[[str], None], cookies_from_browser: str | None = None) -> float | None:
    """Measure once per job how the VOD's playlist clock relates to the job's audio
    (see hls.measure_shift). None when the stream isn't fetched segment by segment."""
    from . import hls
    from .download import _base_opts
    try:
        pl = hls.load_playlist(hls.resolve_format(url, video_format(max_height), _base_opts(log, cookies_from_browser)))
    except hls.Unsupported:
        return None
    except Exception as e:                      # yt-dlp lookup failed: download_section will report it
        log(f"timing probe skipped: {e}")
        return None
    return hls.measure_shift(pl, audio_wav, audio_offset, audio_end, work, log)


def download_section(url: str, start: float, end: float, out: Path, max_height: int,
                     log: Callable[[str], None], cookies_from_browser: str | None = None,
                     cancel: threading.Event | None = None, shift: float | None = 0.0) -> None:
    """Download only [start, end] of the VOD's video+audio with yt-dlp (which handles the
    site's cookies, tokens and headers). Streams are copied, not re-encoded."""
    import yt_dlp
    from yt_dlp.utils import download_range_func

    from .download import _base_opts, _friendly
    from .steps.base import Cancelled

    def hook(d: dict) -> None:
        if cancel is not None and cancel.is_set():
            raise Cancelled()

    stem = out.with_suffix("")
    # HLS VODs (Twitch, Kick): fetch the segments ourselves; ffmpeg's HLS reader can hang
    from . import hls
    try:
        fmt = hls.resolve_format(url, video_format(max_height), _base_opts(log, cookies_from_browser))
        pl = hls.load_playlist(fmt)
        # start/end are audio times; the playlist is `shift` seconds behind (unknown: pad 20 s)
        pad = 1.5 if shift is not None else 20.0
        sh = shift or 0.0
        hls.download_range(pl, start - sh - pad, end - sh + pad, out, log, cancel)
        return
    except hls.Unsupported as e:
        log(f"section {start:.0f}-{end:.0f}s: segment download not possible ({e}); using yt-dlp")
    except yt_dlp.utils.DownloadError as e:
        raise StepError(_friendly(e)) from e

    opts = {
        **_base_opts(log, cookies_from_browser),
        "format": video_format(max_height),
        "download_ranges": download_range_func(None, [(start, end)]),
        "force_keyframes_at_cuts": False,
        "merge_output_format": "mp4",
        "outtmpl": {"default": str(stem) + ".part.%(ext)s"},
        "progress_hooks": [hook],
        "overwrites": True,
        "quiet": True,
        # ffmpeg otherwise waits forever when the video server stops answering mid-download
        "external_downloader_args": {"ffmpeg_i": ["-rw_timeout", "30000000"]},
    }

    # watchdog: ffmpeg gives yt-dlp no progress, so watch the output file instead
    finished = threading.Event()
    why: list[str] = []

    def watchdog() -> None:
        last_size, last_change = -1, time.monotonic()
        while not finished.wait(3):
            size = sum(p.stat().st_size for p in out.parent.glob(stem.name + ".part*") if p.exists())
            if size != last_size:
                last_size, last_change = size, time.monotonic()
            if cancel is not None and cancel.is_set():
                why.append("cancelled")
            elif time.monotonic() - last_change > SECTION_STALL_SECONDS:
                why.append("stalled")
            if why:
                if _kill_ffmpeg_writing(stem):
                    log(f"section {start:.0f}-{end:.0f}s: download {why[0]}, stopped ffmpeg")
                return
    threading.Thread(target=watchdog, daemon=True, name=f"watch-{stem.name}").start()
    try:
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(url, download=True)
            got = Path((info.get("requested_downloads") or [{}])[0].get("filepath") or "")
    except Cancelled:
        raise
    except yt_dlp.utils.DownloadError as e:
        if cancel is not None and cancel.is_set():
            raise Cancelled() from e
        if why == ["stalled"]:
            if _salvage(stem, out, end - start, log):
                return
            raise StepError(f"The download stopped receiving data for {SECTION_STALL_SECONDS} s.") from e
        raise StepError(_friendly(e)) from e
    finally:
        finished.set()
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    if why == ["stalled"]:
        if _salvage(stem, out, end - start, log):
            return
        raise StepError(f"The download stopped receiving data for {SECTION_STALL_SECONDS} s.")
    if not got.exists():
        found = sorted(out.parent.glob(stem.name + ".part.*"))
        if not found:
            raise StepError("yt-dlp finished but wrote no video file.")
        got = found[0]
    got.replace(out)


def align_segment(seg: Path, audio_wav: Path, audio_offset: float, expected_t0: float,
                  search: float = 20.0) -> tuple[float, float]:
    """Find where the segment really starts in the VOD by matching its audio against the
    job's audio.wav. Returns (t0, confidence 0..1). Guards against inexact cuts."""
    import subprocess

    import numpy as np

    from .whisper import read_wav

    sr = 8000
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", "2", "-i", str(seg),
                        "-t", "8", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"], capture_output=True)
    probe = np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768
    if len(probe) < sr * 3 or float(np.abs(probe).max()) < 1e-3:
        return expected_t0, 0.0                 # too short or silent: trust the request
    lo = max(audio_offset, expected_t0 + 2 - search)
    ref16 = read_wav(audio_wav, lo - audio_offset, expected_t0 + 2 + search + 8 - audio_offset)
    ref = ref16[::2]                            # 16 kHz -> 8 kHz
    if len(ref) < len(probe):
        return expected_t0, 0.0
    # normalised cross-correlation via FFT
    n = len(ref) + len(probe)
    nfft = 1 << (n - 1).bit_length()
    corr = np.fft.irfft(np.fft.rfft(ref, nfft) * np.conj(np.fft.rfft(probe, nfft)), nfft)[: len(ref) - len(probe) + 1]
    # sliding window energy of ref with a running sum: O(n) (np.convolve here is O(n*m): minutes)
    c = np.concatenate([[0.0], np.cumsum(ref.astype(np.float64) ** 2)])
    win = c[len(probe):] - c[: len(c) - len(probe)]
    energy = np.sqrt(np.maximum(win, 0)) * np.sqrt(float((probe ** 2).sum())) + 1e-9
    ncc = corr / energy[: len(corr)]
    k = int(np.argmax(ncc))
    conf = float(ncc[k])
    if conf < 0.5:
        return expected_t0, conf
    return round(lo + k / sr - 2, 3), conf


# ---- render -------------------------------------------------------------------
def _even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


def _crop_expr(box: list[float] | None, src_w: int, src_h: int) -> str:
    if not box:
        return ""
    x, y, w, h = box
    return f"crop={_even(w * src_w)}:{_even(h * src_h)}:{int(x * src_w)}:{int(y * src_h)},"


def blur_filter(W: int, H: int, crop: str = "") -> str:
    """The (optionally cropped) frame in the middle, a blurred zoomed copy behind it."""
    return (f"[0:v]{crop}split=2[bgsrc][fgsrc];"
            f"[bgsrc]scale={W // 4}:{H // 4}:force_original_aspect_ratio=increase,"
            f"crop={W // 4}:{H // 4},boxblur=8:2,scale={W}:{H},eq=brightness=-0.08[bg];"
            f"[fgsrc]scale={W}:-2[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[v]")


def fill_filter(W: int, H: int, crop: str) -> str:
    """A user-placed window (ideally 9:16) scaled to fill the whole frame."""
    return (f"[0:v]{crop}scale={W}:{H}:force_original_aspect_ratio=increase,"
            f"crop={W}:{H},setsar=1[v]")


def face_filter(W: int, H: int, src_w: int, src_h: int, cmd_file: Path) -> str:
    """9:16 window over the full source height, moved by sendcmd to follow the face."""
    cw = min(src_w, _even(src_h * W / H))
    path = str(cmd_file).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    return (f"[0:v]sendcmd=f='{path}',crop@fc={cw}:{src_h}:0:0,"
            f"scale={W}:{H},setsar=1[v]")


def face_commands(track: list[tuple[float, float]], src_w: int, src_h: int, W: int, H: int) -> str:
    cw = min(src_w, _even(src_h * W / H))
    lines = []
    for t, cx in track:
        x = int(min(max(0, cx * src_w - cw / 2), src_w - cw))
        lines.append(f"{t:.2f} crop@fc x {x};")
    return "\n".join(lines) + "\n"


def split_filter(W: int, H: int, src_w: int, src_h: int, facecam: list[float],
                 gameplay: list[float] | None) -> str:
    """Facecam on the top third, gameplay on the bottom two thirds."""
    top_h = _even(H / 3)
    bot_h = H - top_h
    fx, fy, fw, fh = facecam
    gx, gy, gw, gh = gameplay or _default_gameplay(src_w, src_h, W, bot_h)

    def crop(x, y, w, h):
        return (f"crop={_even(w * src_w)}:{_even(h * src_h)}:"
                f"{int(x * src_w)}:{int(y * src_h)}")
    return (f"[0:v]split=2[cam][game];"
            f"[cam]{crop(fx, fy, fw, fh)},scale={W}:{top_h}:force_original_aspect_ratio=increase,"
            f"crop={W}:{top_h}:(iw-{W})/2:(ih-{top_h})*0.3[top];"     # keep the head: faces sit high
            f"[game]{crop(gx, gy, gw, gh)},scale={W}:{bot_h}:force_original_aspect_ratio=increase,"
            f"crop={W}:{bot_h}[bot];"
            f"[top][bot]vstack=inputs=2,setsar=1[v]")


def _default_gameplay(src_w: int, src_h: int, W: int, bot_h: int) -> list[float]:
    """Centre crop of the full frame with the bottom panel's aspect ratio."""
    want_w = src_h * W / bot_h / src_w        # as a fraction of the source width
    w = min(1.0, want_w)
    return [round((1 - w) / 2, 4), 0.0, round(w, 4), 1.0]


def render(src: Path, src_t0: float, start: float, end: float, out: Path, *, layout: str,
           size: tuple[int, int], encoder: str, loudness: float, src_w: int, src_h: int,
           facecam: list[float] | None = None, gameplay: list[float] | None = None,
           face_track: list[tuple[float, float]] | None = None, subtitles: Path | None = None,
           crop: list[float] | None = None, fonts_dir: Path | None = None,
           final: bool = False, cancel: threading.Event | None = None,
           log: Callable[[str], None] | None = None,
           on_progress: Callable[[float], None] | None = None) -> None:
    W, H = size
    dur = end - start
    ss = max(0.0, start - src_t0)
    if layout == "split" and facecam:
        graph = split_filter(W, H, src_w, src_h, facecam, gameplay)
    elif layout == "crop" and crop:
        graph = fill_filter(W, H, _crop_expr(crop, src_w, src_h))
    elif layout == "face" and face_track:
        cmd_file = out.with_suffix(".cmds.txt")
        cmd_file.write_text(face_commands(face_track, src_w, src_h, W, H))
        graph = face_filter(W, H, src_w, src_h, cmd_file)
    else:
        graph = blur_filter(W, H, _crop_expr(crop, src_w, src_h))
    if subtitles:
        def q(p: Path) -> str:
            return str(p).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        opt = f"filename='{q(subtitles)}'" + (f":fontsdir='{q(fonts_dir)}'" if fonts_dir else "")
        graph = graph[:-3] + f"[pre];[pre]subtitles={opt}[v]"
    fps = 60 if final else 30
    graph += f";[v]fps=fps='min(source_fps,{fps})'[vo]"
    afilter = f"loudnorm=I={loudness}:TP=-1.5:LRA=11,aresample=48000"
    if encoder == "h264_nvenc":
        venc = ["-c:v", "h264_nvenc", "-preset", "p5" if final else "p2", "-cq", "21" if final else "28"]
    else:
        venc = ["-c:v", "libx264", "-preset", "medium" if final else "veryfast",
                "-crf", "20" if final else "27"]
    args = ["-ss", f"{ss:.3f}", "-i", str(src), "-t", f"{dur:.3f}",
            "-filter_complex", graph, "-map", "[vo]", "-map", "0:a:0?",
            *venc, "-pix_fmt", "yuv420p", "-af", afilter,
            "-c:a", "aac", "-b:a", "160k" if final else "128k", "-movflags", "+faststart"]
    tmp = out.with_suffix(".part.mp4")
    try:
        media.run_ffmpeg(args + [str(tmp)], dur, on_progress=on_progress, cancel=cancel, log=log)
    finally:
        if layout == "face":
            out.with_suffix(".cmds.txt").unlink(missing_ok=True)
    tmp.replace(out)


def frame_jpeg(src: Path, t: float, width: int = 960) -> bytes:
    import subprocess

    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", f"{max(0, t):.3f}",
                        "-i", str(src), "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4",
                        "-f", "image2", "-c:v", "mjpeg", "-"], capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise StepError("Could not read a frame from the video.")
    return r.stdout
