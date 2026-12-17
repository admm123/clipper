"""Phase 4a: download only the video around each highlight (never the whole VOD).

Each clip gets [start - padding, end + padding] so it can be trimmed later without a new
download. Sections are copied without re-encoding; input seeking keeps them aligned, so
t=0 in a segment file is exactly `t0` in the VOD. Writes segments.json: [{path, t0, t1}].
For local files nothing is downloaded: the file itself is the segment."""

from __future__ import annotations

import json
from pathlib import Path

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from .. import clips as clip_svc
from .. import media, video
from .base import Cancelled, StepContext, StepError

# Sites throttle each connection to about playback speed for partial downloads, so a few
# sections at once is much faster overall.
PARALLEL = 3


def run(ctx: StepContext) -> None:
    job = ctx.job
    rows = ctx.db.list_clips(ctx.job_id)
    if not rows:
        ctx.write_json(clip_svc.segments_file(ctx.paths), [])
        ctx.progress(1, "No highlights to download")
        return

    if job["source_type"] == "file":
        src = Path((job.get("meta") or {}).get("local_path") or job["source"])
        if not src.exists():
            raise StepError(f"The source file is gone: {src}")
        dur = media.probe(src)["duration"] or 0
        ctx.write_json(clip_svc.segments_file(ctx.paths), [{"path": str(src), "t0": 0.0, "t1": dur}])
        ctx.progress(1, "Using the local file directly")
        return

    pad = ctx.config.download.segment_padding
    vod_end = float((job.get("meta") or {}).get("duration") or 1e9)
    # what we need, merged where clips overlap
    needs = sorted((max(0.0, c["start_s"] - pad), min(vod_end, c["end_s"] + pad)) for c in rows)
    merged: list[list[float]] = []
    for a, b in needs:
        if merged and a <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])

    have = clip_svc.load_segments(ctx.paths)
    todo = [(a, b) for a, b in merged if not any(_covers(s, a, b) for s in have)]
    ctx.paths.segments_dir.mkdir(exist_ok=True)
    if todo:
        _download_all(ctx, job, todo, have)

    # drop segments no clip needs any more (e.g. after rescoring)
    keep = [s for s in have if any(_covers(s, a, b) for a, b in merged)]
    for s in have:
        if s not in keep:
            Path(s["path"]).unlink(missing_ok=True)
    ctx.write_json(clip_svc.segments_file(ctx.paths), keep)
    size = sum(Path(s["path"]).stat().st_size for s in keep) / 1e6
    ctx.progress(1, f"{len(keep)} video sections · {size:,.0f} MB")


def _covers(seg: dict, a: float, b: float, tol: float = 1.0) -> bool:
    """Downloaded sections can start/end a few ms off the request (cuts land on frames);
    the padding leaves room for that."""
    return seg["t0"] <= a + tol and seg["t1"] >= b - tol


def _download_all(ctx: StepContext, job: dict, todo: list[tuple[float, float]], have: list[dict]) -> None:
    cfg = ctx.config.download
    meta = job.get("meta") or {}
    audio_offset = float(meta.get("audio_offset") or 0)
    lock = threading.Lock()
    done = 0
    warnings: list[str] = []
    ctx.progress(0, f"Downloading clip video 0/{len(todo)} ({PARALLEL} at a time)")

    def one(a: float, b: float) -> dict:
        out = ctx.paths.segments_dir / f"{int(a * 1000):010d}_{int(b * 1000):010d}.mp4"
        for attempt in (1, 2):
            try:
                video.download_section(job["source"], a, b, out, cfg.max_height, ctx.log,
                                       cfg.cookies_from_browser, ctx._cancel)
                break
            except StepError:
                if attempt == 2 or ctx._cancel.is_set():
                    raise
                ctx.log(f"section {a:.0f}-{b:.0f}s failed; retrying once")
        t0, conf = (a, 0.0)
        if ctx.paths.audio.exists():
            t0, conf = video.align_segment(out, ctx.paths.audio, audio_offset, a)
            if abs(t0 - a) > 0.15:
                ctx.log(f"section {a:.1f}s actually starts at {t0:.3f}s (match {conf:.2f})")
        dur = media.probe(out)["duration"] or (b - a)
        return {"path": str(out), "t0": round(t0, 3), "t1": round(t0 + dur, 3), "match": round(conf, 2)}

    with ThreadPoolExecutor(PARALLEL) as pool:
        futures = [pool.submit(one, a, b) for a, b in todo]
        try:
            for fut in as_completed(futures):
                seg = fut.result()
                with lock:
                    have.append(seg)
                    ctx.write_json(clip_svc.segments_file(ctx.paths), have)
                    done += 1
                    if seg["match"] and seg["match"] < 0.5:
                        warnings.append(f"Could not verify the timing of the section at {seg['t0']:.0f}s.")
                ctx.progress(done / len(todo), f"Downloading clip video {done}/{len(todo)} ({PARALLEL} at a time)")
        except (Cancelled, StepError):
            ctx._cancel.set()          # stop the other downloads too
            for f in futures:
                f.cancel()
            raise
    for w in warnings:
        ctx.log("WARNING " + w)
