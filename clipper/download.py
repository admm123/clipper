"""yt-dlp used as a library: metadata, audio-only download, live-chat replay (YouTube)."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Callable

from .steps.base import Cancelled, StepError


class _Logger:
    def __init__(self, log: Callable[[str], None]):
        self._log = log

    def debug(self, msg: str) -> None:
        if not msg.startswith("[debug]") and not msg.startswith("[download]"):
            self._log(msg)

    def info(self, msg: str) -> None:
        self._log(msg)

    def warning(self, msg: str) -> None:
        self._log("WARNING " + msg)

    def error(self, msg: str) -> None:
        self._log("ERROR " + msg)


def _js_runtimes() -> dict:
    """yt-dlp needs a JavaScript runtime to solve YouTube's challenges; without one YouTube
    throttles downloads to about playback speed. `deno` is a pip dependency, so it sits next
    to the Python interpreter even when the venv isn't activated."""
    import shutil
    import sys

    here = Path(sys.executable).parent / "deno"
    path = str(here) if here.exists() else shutil.which("deno")
    return {"deno": {"path": path}} if path else {"deno": {}}


def _base_opts(log: Callable[[str], None], cookies_from_browser: str | None) -> dict:
    opts: dict = {
        "js_runtimes": _js_runtimes(),
        "logger": _Logger(log),
        "noprogress": True,
        "noplaylist": True,
        "retries": 10,
        "fragment_retries": 10,
        "concurrent_fragment_downloads": 4,
    }
    if cookies_from_browser:
        opts["cookiesfrombrowser"] = (cookies_from_browser,)
    return opts


def _friendly(e: Exception) -> str:
    msg = str(e).replace("ERROR: ", "")
    msg = re.sub(r"\s*\(caused by .*$", "", msg, flags=re.S)   # drop yt-dlp's nested repeat
    low = msg.lower()
    if any(k in low for k in ("connection reset", "timed out", "connection refused",
                              "name or service not known", "connection aborted")):
        site = re.match(r"\[([\w:]+)\]", msg)
        where = site.group(1).split(":")[0] if site else "the site"
        return (f"Could not connect to {where} (connection reset or timed out). "
                "Check your internet connection; the site may be blocked on this network.")
    if "subscriber" in low or "sub-only" in low or "members-only" in low:
        return "This VOD is for subscribers only. Set download.cookies_from_browser in config.yaml."
    if "does not exist" in low or "404" in low:
        return "VOD not found. It may have been deleted or set to private."
    return msg[:400]


def fetch_info(url: str, log: Callable[[str], None], cookies_from_browser: str | None = None) -> dict:
    import yt_dlp

    try:
        with yt_dlp.YoutubeDL({**_base_opts(log, cookies_from_browser), "skip_download": True}) as y:
            info = y.extract_info(url, download=False)
            return y.sanitize_info(info)
    except yt_dlp.utils.DownloadError as e:
        raise StepError(_friendly(e)) from e


def download_audio(url: str, out_dir: Path, log: Callable[[str], None],
                   on_progress: Callable[[float, str], None], cancel: threading.Event,
                   start: float | None = None, end: float | None = None,
                   cookies_from_browser: str | None = None, use_ranges: bool = True) -> Path:
    """Download only the audio track (Twitch: the 'audio_only' HLS rendition).
    Returns the downloaded file; conversion to WAV happens afterwards with ffmpeg."""
    import yt_dlp
    from yt_dlp.utils import download_range_func

    def hook(d: dict) -> None:
        if cancel.is_set():
            raise Cancelled()
        if d.get("status") != "downloading":
            return
        done = d.get("downloaded_bytes") or 0
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if d.get("fragment_count"):
            frac = (d.get("fragment_index") or 0) / d["fragment_count"]
        elif total:
            frac = done / total
        else:
            return
        speed = d.get("speed")
        msg = f"Downloading audio {frac * 100:.0f}%" + (f" · {speed / 1e6:.1f} MB/s" if speed else "")
        on_progress(frac, msg)

    opts = {
        **_base_opts(log, cookies_from_browser),
        # audio-only rendition if there is one, otherwise the smallest file that has audio
        "format": "bestaudio/audio_only/worst[acodec!=none]",
        "outtmpl": {"default": str(out_dir / "audio_src.%(ext)s")},
        "progress_hooks": [hook],
        "overwrites": True,
    }
    if use_ranges and (start is not None or end is not None):
        opts["download_ranges"] = download_range_func(None, [(start or 0, end or float("inf"))])
        opts["force_keyframes_at_cuts"] = False
    try:
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(url, download=True)
            path = Path(info.get("requested_downloads", [{}])[0].get("filepath") or y.prepare_filename(info))
    except Cancelled:
        raise
    except yt_dlp.utils.DownloadError as e:
        if cancel.is_set():
            raise Cancelled() from e
        raise StepError(_friendly(e)) from e
    if not path.exists():
        found = sorted(out_dir.glob("audio_src.*"))
        if not found:
            raise StepError("yt-dlp finished but no audio file was written.")
        path = found[0]
    return path


def download_youtube_live_chat(url: str, out_dir: Path, log: Callable[[str], None],
                               start: float = 0, end: float | None = None,
                               cookies_from_browser: str | None = None) -> list[dict]:
    """Chat replay of a YouTube live-stream recording as [{t, user, text, emotes}]."""
    import yt_dlp

    opts = {
        **_base_opts(log, cookies_from_browser),
        "skip_download": True,
        "writesubtitles": True,
        "subtitleslangs": ["live_chat"],
        "outtmpl": {"default": str(out_dir / "yt_chat.%(ext)s")},
    }
    try:
        with yt_dlp.YoutubeDL(opts) as y:
            y.extract_info(url, download=True)
    except yt_dlp.utils.DownloadError as e:
        raise StepError(_friendly(e)) from e
    files = sorted(out_dir.glob("yt_chat*.live_chat.json"))
    if not files:
        return []
    msgs: list[dict] = []
    with files[0].open(encoding="utf-8") as f:
        for line in f:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            replay = obj.get("replayChatItemAction") or {}
            t = int(replay.get("videoOffsetTimeMsec") or 0) / 1000
            if t < start or (end is not None and t > end):
                continue
            for act in replay.get("actions") or []:
                r = ((act.get("addChatItemAction") or {}).get("item") or {}).get("liveChatTextMessageRenderer")
                if not r:
                    continue
                runs = (r.get("message") or {}).get("runs") or []
                text = "".join(x.get("text") or (x.get("emoji") or {}).get("shortcuts", [""])[0] for x in runs)
                msgs.append({"t": t, "user": (r.get("authorName") or {}).get("simpleText", "?"),
                             "text": text, "emotes": sum(1 for x in runs if "emoji" in x)})
    files[0].unlink(missing_ok=True)
    msgs.sort(key=lambda m: m["t"])
    return msgs
