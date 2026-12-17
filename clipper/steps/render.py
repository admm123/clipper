"""Phase 4b: render a low-res 9:16 preview of every candidate.

Layout per clip: blurred fill, split screen (facecam on top) or face-follow. The facecam
box is guessed once per streamer and saved as a preset the user can adjust in the UI.
Full-quality renders happen only after approval (Phase 6)."""

from __future__ import annotations

from pathlib import Path

from .. import clips as clip_svc
from .. import faces
from .base import StepContext, StepError


def run(ctx: StepContext) -> None:
    cfg = ctx.config
    rows = [c for c in ctx.db.list_clips(ctx.job_id) if c["status"] != "rejected"]
    if not rows:
        ctx.progress(1, "Nothing to render")
        return
    job = ctx.db.get_job(ctx.job_id) or ctx.job

    # facecam preset: guess it once per streamer from the top clip
    key = clip_svc.preset_key(job)
    preset = clip_svc.get_preset(cfg.paths.data_dir, key)
    if cfg.render.detect_facecam and "facecam" not in preset:
        seg = clip_svc.find_segment(ctx.paths, rows[0]["start_s"], rows[0]["end_s"])
        if seg:
            ctx.progress(0, "Looking for a facecam")
            try:
                box = clip_svc.detect_facecam(Path(seg["path"]),
                                              rows[0]["start_s"] - seg["t0"],
                                              rows[0]["end_s"] - rows[0]["start_s"], cfg.paths.models_dir)
                clip_svc.save_preset(cfg.paths.data_dir, key, {"facecam": box, "auto": True})
                ctx.log(f"facecam for {key}: {box or 'none found'}")
            except faces.FaceError as e:
                ctx.log(f"WARNING facecam detection skipped: {e}")

    failed = 0
    for k, clip in enumerate(rows):
        base = k / len(rows)
        ctx.progress(base, f"Rendering preview {k + 1}/{len(rows)}")
        try:
            clip_svc.render_preview(
                cfg, ctx.system, ctx.db, job, clip, ctx.paths, cancel=ctx._cancel, log=ctx.log,
                on_progress=lambda f, b=base, i=k: ctx.progress(b + f / len(rows), f"Rendering preview {i + 1}/{len(rows)}"))
        except StepError as e:
            failed += 1
            ctx.log(f"clip {clip['id']}: {e}")
    if failed == len(rows):
        raise StepError("No preview could be rendered. Details in the job log.")
    ctx.progress(1, f"{len(rows) - failed} previews" + (f" · {failed} failed" if failed else ""))
