"""Phase 1: get audio, chat replay and viewer clips for a job. No video yet.

Writes (all timestamps are seconds into the original VOD):
  audio.wav          16 kHz mono; starts at meta.audio_offset (non-zero with a time range)
  chat.json          [{t, user, text, emotes}]   (empty if the platform has no chat replay)
  viewer_clips.json  [{t, duration, views, title, slug}]   (Twitch only)

Chat and viewer clips are nice-to-have signals: if they fail, the job continues with a
warning instead of failing, because audio + transcript alone can still find highlights.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .. import download, media, twitch
from .base import StepContext, StepError

# progress budget per sub-task (fractions of the step's bar)
AUDIO_DL = (0.0, 0.70)
AUDIO_WAV = (0.70, 0.80)
CHAT = (0.80, 0.97)
CLIPS = (0.97, 1.0)


def _span(rng: tuple[float, float], f: float) -> float:
    return rng[0] + (rng[1] - rng[0]) * f


def _fmt_dur(s: float | None) -> str:
    if not s:
        return "?"
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def run(ctx: StepContext) -> None:
    opts = ctx.job.get("options") or {}
    start = opts.get("start")
    end = opts.get("end")
    warnings: list[str] = []

    if ctx.job["source_type"] == "file":
        _run_local(ctx, Path(ctx.job["source"]), start, end)
    else:
        _run_url(ctx, ctx.job["source"], ctx.job["platform"], start, end, warnings)

    ctx.save_meta(warnings=warnings)
    for w in warnings:
        ctx.log("WARNING " + w)


# ---- local file (OBS recording) -------------------------------------------
def _run_local(ctx: StepContext, src: Path, start: float | None, end: float | None) -> None:
    if not src.exists():
        raise StepError(f"File not found: {src}")
    info = media.probe(src)
    if not info["has_audio"]:
        raise StepError("This file has no audio track.")
    duration = info["duration"]
    _check_range(start, end, duration)
    title = info["title"] or src.stem
    ctx.db.update_job(ctx.job_id, title=title)
    ctx.save_meta(title=title, streamer=None, duration=duration, date=None,
                  audio_offset=start or 0, range=[start, end], local_path=str(src),
                  width=info["width"], height=info["height"])

    ctx.progress(0, "Extracting audio")
    media.extract_audio(src, ctx.paths.audio, duration, start=start, end=end,
                        on_progress=lambda f: ctx.progress(f * 0.95, f"Extracting audio {f * 100:.0f}%"),
                        cancel=ctx._cancel, log=ctx.log)
    ctx.write_json(ctx.paths.chat, [])
    ctx.write_json(ctx.paths.viewer_clips, [])
    ctx.save_meta(chat_messages=0, viewer_clips=0)
    seg = ((end or duration or 0) - (start or 0)) or None
    ctx.progress(1, f"Audio {_fmt_dur(seg)} · no chat (local file)")


# ---- URL --------------------------------------------------------------------
def _run_url(ctx: StepContext, url: str, platform: str, start: float | None, end: float | None,
             warnings: list[str]) -> None:
    cookies = ctx.config.download.cookies_from_browser
    ctx.progress(0, "Reading VOD info")
    info = download.fetch_info(url, ctx.log, cookies)
    if info.get("is_live"):
        raise StepError("This stream is still live. Wait until it ends and the VOD is available.")
    if info.get("_type") == "playlist":
        raise StepError("That link is a playlist or channel. Paste the link of one VOD.")

    duration = info.get("duration")
    _check_range(start, end, duration)
    ts = info.get("timestamp") or info.get("release_timestamp")
    title = info.get("title") or info.get("id")
    meta = {
        "title": title,
        "streamer": info.get("uploader") or info.get("channel"),
        "streamer_login": info.get("uploader_id") or info.get("channel_id"),
        "video_id": info.get("id"),
        "duration": duration,
        "date": datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None,
        "timestamp": ts,
        "webpage_url": info.get("webpage_url") or url,
        "thumbnail": info.get("thumbnail"),
        "was_live": info.get("was_live"),
        "audio_offset": start or 0,
        "range": [start, end],
    }
    ctx.db.update_job(ctx.job_id, title=title)
    ctx.save_meta(**meta)
    ctx.log(f"VOD: {title} · {meta['streamer']} · {_fmt_dur(duration)}")

    # 1. audio only (a few hundred MB instead of many GB of video)
    for old in ctx.paths.root.glob("audio_src.*"):
        old.unlink()
    ctx.progress(0.01, "Downloading audio" + (" (selected range)" if start or end else ""))
    src = download.download_audio(
        url, ctx.paths.root, ctx.log,
        on_progress=lambda f, m: ctx.progress(_span(AUDIO_DL, f), m),
        cancel=ctx._cancel, start=start, end=end, cookies_from_browser=cookies,
        # HLS sites (Twitch, Kick) cut ranges cheaply. Elsewhere (YouTube) partial downloads
        # are throttled to playback speed, while the whole audio track downloads in seconds.
        use_ranges=platform in ("twitch", "kick"),
    )
    # 2. normalise to 16 kHz mono WAV
    seg = ((end or duration or 0) - (start or 0)) or None
    cut_from = cut_to = None
    if (start or end) and seg:
        # yt-dlp's time ranges are not exact for every format: some files still begin at
        # 0:00 (seen with YouTube webm audio). Detect that and trim precisely here.
        got = media.probe(src)["duration"] or 0
        if got > seg + 2:
            cut_from, cut_to = (start or 0), (start or 0) + seg
            ctx.log(f"downloaded {got:.1f}s for a {seg:.1f}s range; trimming from {cut_from:.1f}s")
    ctx.progress(AUDIO_WAV[0], "Converting audio")
    media.extract_audio(src, ctx.paths.audio, seg, start=cut_from, end=cut_to,
                        on_progress=lambda f: ctx.progress(_span(AUDIO_WAV, f), f"Converting audio {f * 100:.0f}%"),
                        cancel=ctx._cancel, log=ctx.log)
    src.unlink(missing_ok=True)

    # 3. chat replay
    chat: list[dict] = []
    ctx.progress(CHAT[0], "Downloading chat")
    try:
        if platform == "twitch":
            chat = twitch.download_chat(
                str(info["id"]).lstrip("v"), start or 0, end or duration,
                on_progress=lambda f, n: ctx.progress(_span(CHAT, f), f"Downloading chat · {n:,} messages"),
            )
        elif platform == "youtube":
            if info.get("was_live") or "live_chat" in (info.get("subtitles") or {}):
                chat = download.download_youtube_live_chat(url, ctx.paths.root, ctx.log, start or 0, end, cookies)
            else:
                warnings.append("Regular YouTube upload: no chat replay, highlights will use audio + transcript only.")
        else:
            warnings.append(f"Chat replay is not supported for {platform}; using audio + transcript only.")
    except (twitch.TwitchError, StepError) as e:
        warnings.append(f"Chat replay could not be downloaded: {e}")
    ctx.write_json(ctx.paths.chat, chat)

    # 4. viewer clips (Twitch)
    clips: list[dict] = []
    if platform == "twitch" and meta["streamer_login"]:
        ctx.progress(CLIPS[0], "Looking up viewer clips")
        try:
            clips = twitch.download_viewer_clips(meta["streamer_login"], str(info["id"]).lstrip("v"), ts)
            if start is not None or end is not None:
                clips = [c for c in clips if (start or 0) <= c["t"] <= (end or float("inf"))]
        except twitch.TwitchError as e:
            warnings.append(f"Viewer clips could not be loaded: {e}")
    ctx.write_json(ctx.paths.viewer_clips, clips)

    ctx.save_meta(chat_messages=len(chat), viewer_clips=len(clips))
    parts = [f"Audio {_fmt_dur(seg)}", f"{len(chat):,} chat messages"]
    if platform == "twitch":
        parts.append(f"{len(clips)} viewer clips")
    ctx.progress(1, " · ".join(parts))


def _check_range(start: float | None, end: float | None, duration: float | None) -> None:
    if duration and start is not None and start >= duration:
        raise StepError(f"Start time {_fmt_dur(start)} is after the end of the VOD ({_fmt_dur(duration)}).")
    if start is not None and end is not None and end <= start:
        raise StepError("End time must be after start time.")

