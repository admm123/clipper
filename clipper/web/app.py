"""FastAPI backend for the local UI. Bound to 127.0.0.1 only."""

from __future__ import annotations

import os
import sys
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi import Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import __version__
from ..config import Config
from ..db import Database
from ..runner import JobRunner, delete_job_files
from ..sources import SourceError, parse_source, parse_timestamp
from ..steps import PIPELINE, STEP_NAMES
from .. import clips as clip_svc
from .. import settings as settings_mod
from ..captions import CAPTION_STYLES, TEXT_FONTS
from ..export import ExportManager
from .. import upload as upload_mod
from ..steps.base import StepError
from ..system import SystemInfo
from ..updates import YtDlpUpdater

STATIC = Path(__file__).parent / "static"


class RenderRequest(BaseModel):
    layout: str | None = None


class ClipUpdate(BaseModel):
    status: str | None = None          # candidate | approved | rejected
    title: str | None = None
    start: float | None = None
    end: float | None = None
    layout: str | None = None
    edit: dict | None = None           # {captions: {style, position}, texts: [...], crop: [x,y,w,h] | null}
    words: list[dict] | None = None    # corrected caption words [{start, end, word}]


class UploadText(BaseModel):
    title: str
    description: str = ""
    hashtags: list[str] = []


class PostedUpdate(BaseModel):
    platform: str
    posted: bool


class PresetUpdate(BaseModel):
    facecam: list[float] | None = None
    gameplay: list[float] | None = None


class SettingsUpdate(BaseModel):
    values: dict[str, Any]


class NewJob(BaseModel):
    source: str
    start: str | None = None   # optional time range, e.g. "1:20:00"
    end: str | None = None


def create_app(cfg: Config, db: Database, system: SystemInfo, runner: JobRunner,
               updater: YtDlpUpdater | None = None) -> FastAPI:
    app = FastAPI(title="Clipper", version=__version__, docs_url="/api/docs", redoc_url=None)

    def job_or_404(job_id: str) -> dict:
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(404, "Job not found")
        return job

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    llm_state: dict = {"at": 0.0, "value": None}

    def llm_status() -> dict:
        """Is the AI usable? Cached for 30 s (asking Ollama takes up to 3 s when it is down)."""
        if time.time() - llm_state["at"] > 30:
            model = cfg.llm.model.for_device(system.device)
            installed = settings_mod.ollama_models(cfg.llm.ollama_host) if cfg.llm.enabled else None
            llm_state["value"] = {
                "enabled": cfg.llm.enabled, "model": model, "reachable": installed is not None,
                "ready": bool(installed) and any(m == model or m.split(":")[0] == model for m in installed),
            }
            llm_state["at"] = time.time()
        return llm_state["value"]

    @app.get("/api/system")
    def get_system() -> dict:
        return {
            "llm": llm_status(),
            "version": __version__,
            "system": system.to_dict(),
            "yt_dlp": updater.to_dict() if updater else None,
            "paths": {k: str(v) for k, v in cfg.paths.model_dump().items()},
            "pipeline": [{"name": s.name, "label": s.label} for s in PIPELINE],
        }

    # ---- settings ---------------------------------------------------------
    cfg_path = cfg._path
    boot_values = settings_mod.raw_values(cfg_path)

    @app.get("/api/settings")
    def get_settings() -> dict:
        return {
            "config_file": str(cfg_path),
            "spec": settings_mod.spec_for_ui(),
            "values": settings_mod.raw_values(cfg_path),
            "resolved_paths": {k: str(v) for k, v in cfg.paths.model_dump().items()},
            "downloaded_models": settings_mod.downloaded_models(cfg.paths.models_dir),
            "ollama_models": settings_mod.ollama_models(cfg.llm.ollama_host),
            "detected": {"device": system.device, "gpu": system.gpu_name, "encoder": system.encoder},
            "restart_pending": settings_mod.restart_pending(boot_values, cfg_path),
        }

    @app.put("/api/settings")
    def put_settings(body: SettingsUpdate) -> dict:
        try:
            new = settings_mod.save(cfg_path, body.values)
        except settings_mod.SettingsError as e:
            raise HTTPException(400, {"message": "Some settings are not valid.", "errors": e.errors})
        settings_mod.apply_live(cfg, new)
        return get_settings()

    @app.post("/api/restart")
    def restart() -> dict:
        if any(j["status"] in ("queued", "running") for j in db.list_jobs()):
            raise HTTPException(409, "A job is running. Cancel it or wait until it finishes, then restart.")

        def do_restart() -> None:
            # replace this process with a fresh one started the same way
            os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])

        threading.Timer(0.5, do_restart).start()
        return {"restarting": True}

    @app.get("/api/jobs")
    def list_jobs() -> list[dict]:
        counts = db.clip_counts()
        jobs = db.list_jobs()
        for j in jobs:
            j["clips"] = counts.get(j["id"], {})
        return jobs

    @app.post("/api/jobs", status_code=201)
    def create_job(body: NewJob) -> dict:
        try:
            src = parse_source(body.source)
            start, end = parse_timestamp(body.start), parse_timestamp(body.end)
        except SourceError as e:
            raise HTTPException(400, str(e))
        if start is not None and end is not None and end <= start:
            raise HTTPException(400, "End time must be after start time.")
        options = {k: v for k, v in (("start", start), ("end", end)) if v is not None}
        return runner.create_job(src.value, src.source_type, src.platform, options)

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> dict:
        return job_or_404(job_id)

    @app.get("/api/jobs/{job_id}/transcript")
    def transcript(job_id: str) -> FileResponse:
        job_or_404(job_id)
        p = runner.job_paths(job_id).transcript
        if not p.exists():
            raise HTTPException(404, "No transcript yet")
        return FileResponse(p, media_type="application/json")

    @app.get("/api/jobs/{job_id}/highlights")
    def highlights(job_id: str) -> dict:
        job = job_or_404(job_id)
        paths = runner.job_paths(job_id)
        if not paths.candidates.exists():
            raise HTTPException(404, "No highlights yet")
        import json as _json
        scores_file = paths.root / "scores.json"
        return {
            "candidates": [clip_view(c) for c in db.list_clips(job_id)],
            "scores": _json.loads(scores_file.read_text(encoding="utf-8")) if scores_file.exists() else None,
            "meta": job["meta"], "platform": job["platform"],
            "preset": clip_svc.get_preset(cfg.paths.data_dir, clip_svc.preset_key(job)),
            "has_video": bool(clip_svc.load_segments(paths)),
        }

    exports = ExportManager(cfg, system, db, runner)

    def clip_view(c: dict) -> dict:
        m = c.get("meta") or {}
        prev = c.get("preview_path")
        return {
            "edited": bool(m.get("edit")), "words_source": m.get("words_source", "fast"),
            "exported_to": m.get("exported_to") if m.get("exported_to") and Path(m["exported_to"]).exists() else None,
            "posted": m.get("posted") or {},
            "id": c["id"], "rank": c["rank"], "start": c["start_s"], "end": c["end_s"],
            "score": c["score"], "title": c["title"], "reason": c["reason"], "status": c["status"],
            "layout": c["layout"], "peak": m.get("peak"), "signals": m.get("signals") or {},
            "transcript": m.get("transcript", ""),
            "preview": (f"/api/clips/{c['id']}/preview?v={int(m.get('rendered_at') or 0)}"
                        if prev and Path(prev).exists() else None),
        }

    def clip_or_404(clip_id: int) -> tuple[dict, dict]:
        c = db.get_clip(clip_id)
        if not c:
            raise HTTPException(404, "Clip not found")
        return c, job_or_404(c["job_id"])

    @app.get("/api/clips/{clip_id}/preview")
    def clip_preview(clip_id: int) -> FileResponse:
        c, _ = clip_or_404(clip_id)
        if not c.get("preview_path") or not Path(c["preview_path"]).exists():
            raise HTTPException(404, "No preview yet")
        return FileResponse(c["preview_path"], media_type="video/mp4")

    @app.get("/api/clips/{clip_id}/frame")
    def clip_frame(clip_id: int) -> Response:
        """A full frame from the middle of the clip, for drawing the facecam box."""
        c, job = clip_or_404(clip_id)
        paths = runner.job_paths(job["id"])
        seg = clip_svc.find_segment(paths, c["start_s"], c["end_s"])
        if not seg:
            raise HTTPException(409, "The video for this clip isn't downloaded yet.")
        from ..video import frame_jpeg
        mid = (c["start_s"] + c["end_s"]) / 2 - seg["t0"]
        try:
            return Response(frame_jpeg(Path(seg["path"]), mid), media_type="image/jpeg")
        except StepError as e:
            raise HTTPException(500, str(e))

    @app.post("/api/clips/{clip_id}/render")
    def clip_render(clip_id: int, body: RenderRequest) -> dict:
        """Re-render one preview now with the clip's saved settings (runs in a worker thread)."""
        c, job = clip_or_404(clip_id)
        if body.layout is not None:
            if body.layout not in clip_svc.LAYOUTS:
                raise HTTPException(400, f"Layout must be one of {', '.join(clip_svc.LAYOUTS)}")
            db.update_clip(clip_id, layout=body.layout, meta={**(c.get("meta") or {}), "layout_by_user": True})
            c = db.get_clip(clip_id)
        try:
            c = clip_svc.render_preview(cfg, system, db, job, c, runner.job_paths(job["id"]),
                                        layout=c["layout"] if (c.get("meta") or {}).get("layout_by_user") else None)
        except StepError as e:
            raise HTTPException(409, str(e))
        return clip_view(c)

    @app.get("/api/clips/{clip_id}")
    def clip_detail(clip_id: int) -> dict:
        """Everything the clip editor needs."""
        c, job = clip_or_404(clip_id)
        paths = runner.job_paths(job["id"])
        pad = cfg.download.segment_padding
        seg = clip_svc.find_segment(paths, c["start_s"], c["end_s"])
        words, source = clip_svc.clip_words(cfg, paths, c)
        return {
            **clip_view(c), "edit": clip_svc.edit_state(cfg, c), "words": words, "words_source": source,
            "limits": {"min": seg["t0"] if seg else c["start_s"] - pad,
                       "max": seg["t1"] if seg else c["end_s"] + pad},
            "clip_limits": {"min_s": cfg.clips.min_seconds, "max_s": cfg.clips.max_seconds},
            "preset": clip_svc.get_preset(cfg.paths.data_dir, clip_svc.preset_key(job)),
            "job": {"id": job["id"], "title": job["title"], "platform": job["platform"],
                    "source_type": job["source_type"], "meta": job["meta"]},
        }

    @app.patch("/api/clips/{clip_id}")
    def clip_update(clip_id: int, body: ClipUpdate) -> dict:
        c, job = clip_or_404(clip_id)
        fields: dict = {}
        meta = dict(c.get("meta") or {})
        if body.status is not None:
            if body.status not in ("candidate", "approved", "rejected"):
                raise HTTPException(400, "status must be candidate, approved or rejected")
            fields["status"] = body.status
        if body.title is not None:
            fields["title"] = body.title.strip()[:200]
        if body.start is not None or body.end is not None:
            start = float(body.start if body.start is not None else c["start_s"])
            end = float(body.end if body.end is not None else c["end_s"])
            if end - start < 1:
                raise HTTPException(400, "The clip must be at least 1 second long.")
            if end - start > 180:
                raise HTTPException(400, "Clips can be at most 3 minutes long.")
            paths = runner.job_paths(job["id"])
            if clip_svc.load_segments(paths) and not clip_svc.find_segment(paths, start, end):
                raise HTTPException(409, "That goes beyond the downloaded video. Increase “Extra video around "
                                         "clips” in Settings and rerun “Download clip video” to trim further.")
            fields["start_s"], fields["end_s"] = round(start, 2), round(end, 2)
        if body.layout is not None:
            if body.layout not in clip_svc.LAYOUTS:
                raise HTTPException(400, f"Layout must be one of {', '.join(clip_svc.LAYOUTS)}")
            fields["layout"] = body.layout
            meta["layout_by_user"] = True
        if body.edit is not None:
            e = body.edit
            out: dict = {}
            try:
                if "crop" in e:
                    out["crop"] = clip_svc.validate_box(e["crop"])
                if "captions" in e:
                    cap = e["captions"] or {}
                    style = cap.get("style")
                    if style not in (*CAPTION_STYLES, "none"):
                        raise ValueError(f"Unknown caption style {style!r}")
                    out["captions"] = {"style": style, "position": min(0.92, max(0.08, float(cap.get("position", 0.62))))}
                if "texts" in e:
                    texts = []
                    for t in (e["texts"] or [])[:20]:
                        texts.append({
                            "text": str(t.get("text") or "")[:200],
                            "x": min(1.0, max(0.0, float(t.get("x", 0.5)))),
                            "y": min(1.0, max(0.0, float(t.get("y", 0.15)))),
                            "size": int(min(300, max(20, float(t.get("size", 80))))),
                            "color": str(t.get("color") or "#FFFFFF")[:9],
                            "style": t.get("style") if t.get("style") in ("outline", "box", "plain") else "outline",
                            "font": t.get("font") if t.get("font") in TEXT_FONTS else "Anton",
                            "start": max(0.0, float(t.get("start") or 0)),
                            "end": None if t.get("end") in (None, "") else max(0.0, float(t["end"])),
                        })
                    out["texts"] = texts
            except (ValueError, TypeError) as err:
                raise HTTPException(400, str(err))
            meta["edit"] = {**(meta.get("edit") or {}), **out}
        if body.words is not None:
            words = []
            for w in body.words:
                try:
                    txt = str(w["word"]).strip()
                    if txt:
                        words.append({"start": float(w["start"]), "end": float(w["end"]), "word": txt[:60]})
                except (KeyError, TypeError, ValueError):
                    raise HTTPException(400, "Each word needs start, end and word.")
            if words:
                meta["words"] = sorted(words, key=lambda w: w["start"])
                meta["words_source"] = "edited"
            else:                       # empty list = forget corrections, back to the transcript
                for k in ("words", "words_source", "words_range"):
                    meta.pop(k, None)
        fields["meta"] = meta
        db.update_clip(clip_id, **fields)
        return clip_detail(clip_id)

    @app.post("/api/clips/{clip_id}/accurate")
    def clip_accurate(clip_id: int) -> dict:
        """Run the accurate caption model on this clip now (worker thread; ~seconds per clip)."""
        c, job = clip_or_404(clip_id)
        try:
            clip_svc.accurate_words(cfg, system, db, job, c, runner.job_paths(job["id"]))
        except StepError as e:
            raise HTTPException(409, str(e))
        except Exception as e:      # model download problems etc.
            raise HTTPException(500, str(e))
        return clip_detail(clip_id)

    def exported_or_409(c: dict) -> Path:
        p = (c.get("meta") or {}).get("exported_to")
        if not p or not Path(p).exists():
            raise HTTPException(409, "Export this clip first (approve it, then Export approved).")
        return Path(p)

    def upload_view(c: dict) -> dict:
        m = c.get("meta") or {}
        up = m.get("upload") or {"title": c["title"] or "", "description": "", "hashtags": []}
        f = upload_mod.fields(up)
        posted = m.get("posted") or {}
        return {"id": c["id"], "file": str(exported_or_409(c)), "upload": up,
                "platforms": [{"id": k, **v, "fields": f[k], "posted": posted.get(k)}
                              for k, v in upload_mod.PLATFORMS.items()]}

    @app.get("/api/clips/{clip_id}/upload")
    def clip_upload(clip_id: int) -> dict:
        c, _ = clip_or_404(clip_id)
        return upload_view(c)

    @app.put("/api/clips/{clip_id}/upload")
    def clip_upload_text(clip_id: int, body: UploadText) -> dict:
        """Edit the title / description / hashtags the export wrote."""
        c, _ = clip_or_404(clip_id)
        up = {"title": body.title.strip()[:200], "description": body.description.strip()[:4000],
              "hashtags": [t.strip() for t in body.hashtags if t.strip()][:30]}
        db.update_clip(clip_id, meta={**(c.get("meta") or {}), "upload": up})
        return upload_view(db.get_clip(clip_id))

    @app.post("/api/clips/{clip_id}/posted")
    def clip_posted(clip_id: int, body: PostedUpdate) -> dict:
        c, _ = clip_or_404(clip_id)
        if body.platform not in upload_mod.PLATFORMS:
            raise HTTPException(400, "Unknown platform")
        m = dict(c.get("meta") or {})
        posted = dict(m.get("posted") or {})
        if body.posted:
            posted[body.platform] = int(time.time())
        else:
            posted.pop(body.platform, None)
        m["posted"] = posted
        db.update_clip(clip_id, meta=m)
        return upload_view(db.get_clip(clip_id))

    @app.post("/api/clips/{clip_id}/reveal")
    def clip_reveal(clip_id: int) -> dict:
        """Show the exported video in Explorer / Finder / the file manager."""
        c, _ = clip_or_404(clip_id)
        path = exported_or_409(c)
        try:
            upload_mod.reveal(path)
        except (OSError, subprocess.SubprocessError) as e:
            raise HTTPException(500, f"Could not open the folder: {e}")
        return {"ok": True}

    @app.get("/api/clips/{clip_id}/file")
    def clip_file(clip_id: int) -> FileResponse:
        """The exported MP4 as a download (fallback when the folder cannot be opened)."""
        c, _ = clip_or_404(clip_id)
        p = exported_or_409(c)
        return FileResponse(p, media_type="video/mp4", filename=p.name)

    @app.get("/api/clips")
    def all_clips(status: str | None = None, exported: bool = False, limit: int = 60) -> list[dict]:
        """Clips across jobs. status=candidate: waiting for review (best first);
        exported=true: exported clips (newest first)."""
        rows = db.list_all_clips(status=status, limit=2000 if (status or exported) else limit)
        out = []
        for r in rows:
            v = clip_view(r)
            if exported and not v["exported_to"]:
                continue
            v["job"] = {"id": r["job_id"], "title": r.get("job_title"), "platform": r.get("job_platform")}
            out.append(v)
        if status == "candidate":
            out.sort(key=lambda v: -(v["score"] or 0))
        return out[:limit]

    @app.get("/api/jobs/{job_id}/thumb")
    def job_thumb(job_id: str):
        """A picture for the job card: the platform's thumbnail, else a frame from the video."""
        job = job_or_404(job_id)
        m = job.get("meta") or {}
        if str(m.get("thumbnail") or "").startswith("http"):
            return RedirectResponse(m["thumbnail"])
        if job.get("platform") == "youtube" and m.get("video_id"):
            return RedirectResponse(f"https://i.ytimg.com/vi/{m['video_id']}/hqdefault.jpg")
        paths = runner.job_paths(job_id)
        thumb = paths.root / "thumb.jpg"
        if not thumb.exists():
            src, at = None, 5.0
            if m.get("local_path") and Path(m["local_path"]).exists():
                src = Path(m["local_path"])
                at = float((m.get("range") or [None])[0] or 0) + min(60.0, float(m.get("duration") or 60) * 0.1)
            else:
                segs = clip_svc.load_segments(paths)
                if segs and Path(segs[0]["path"]).exists():
                    src = Path(segs[0]["path"])
            if not src:
                raise HTTPException(404, "No picture yet")
            r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-ss", f"{at:.1f}",
                                "-i", str(src), "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "5", str(thumb)],
                               capture_output=True, timeout=60)
            if r.returncode != 0 or not thumb.exists():
                raise HTTPException(404, "No picture yet")
        return FileResponse(thumb, media_type="image/jpeg")

    @app.get("/api/clips/{clip_id}/waveform")
    def clip_waveform(clip_id: int, bins: int = 600) -> dict:
        """Loudness peaks of the audio around the clip, for the editor's trim timeline."""
        import numpy as np
        from .. import whisper
        c, job = clip_or_404(clip_id)
        paths = runner.job_paths(job["id"])
        if not paths.audio.exists():
            raise HTTPException(404, "No audio")
        seg = clip_svc.find_segment(paths, c["start_s"], c["end_s"])
        pad = cfg.download.segment_padding
        t0 = seg["t0"] if seg else c["start_s"] - pad
        t1 = seg["t1"] if seg else c["end_s"] + pad
        off = float((job.get("meta") or {}).get("audio_offset") or 0)
        t0 = max(t0, off)
        a = whisper.read_wav(paths.audio, t0 - off, t1 - off)
        bins = max(50, min(2000, bins))
        if len(a) < bins:
            return {"t0": t0, "t1": t1, "peaks": []}
        n = len(a) // bins
        p = np.abs(a[: n * bins]).reshape(bins, n).max(axis=1)
        ref = float(np.percentile(p, 99)) or 1.0
        return {"t0": round(t0, 3), "t1": round(t1, 3), "peaks": [round(float(min(1.0, v / ref)), 3) for v in p]}

    @app.get("/api/jobs/{job_id}/log")
    def job_log(job_id: str, lines: int = 300) -> Response:
        job_or_404(job_id)
        p = runner.job_paths(job_id).log
        text = p.read_text(encoding="utf-8", errors="replace").splitlines()[-max(10, min(5000, lines)):] if p.exists() else []
        return Response("\n".join(text), media_type="text/plain; charset=utf-8")

    @app.put("/api/upload")
    async def upload_file(request: Request, name: str) -> dict:
        """Receive a dropped video file (streamed) into <data_dir>/uploads/ and return its path."""
        import re as _re
        safe = _re.sub(r"[^\w.\- ]+", "_", Path(name).name).strip() or "video.mp4"
        if Path(safe).suffix.lower() not in (".mp4", ".mkv", ".mov", ".webm", ".flv", ".ts", ".avi", ".m4v"):
            raise HTTPException(400, "Drop a video file (mp4, mkv, mov, webm, flv, ts, avi).")
        folder = cfg.paths.data_dir / "uploads"
        folder.mkdir(parents=True, exist_ok=True)
        dst = folder / safe
        k = 1
        while dst.exists():
            dst = folder / f"{Path(safe).stem} ({k}){Path(safe).suffix}"
            k += 1
        tmp = dst.with_suffix(dst.suffix + ".part")
        with open(tmp, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
        tmp.replace(dst)
        return {"path": str(dst), "size": dst.stat().st_size}

    @app.get("/api/caption_styles")
    def caption_styles() -> dict:
        return {"styles": [{"id": k, **v} for k, v in CAPTION_STYLES.items()], "fonts": TEXT_FONTS}

    @app.get("/api/fonts/{name}")
    def font_file(name: str) -> FileResponse:
        """The bundled fonts, so the editor can show text in the same font as the render."""
        from ..captions import FONTS_DIR
        p = FONTS_DIR / name
        if p.suffix != ".ttf" or not p.exists() or p.parent != FONTS_DIR:
            raise HTTPException(404, "Font not found")
        return FileResponse(p, media_type="font/ttf")

    @app.post("/api/jobs/{job_id}/export")
    def export_start(job_id: str) -> dict:
        job_or_404(job_id)
        try:
            return exports.start(job_id)
        except RuntimeError as e:
            raise HTTPException(409, str(e))

    @app.get("/api/jobs/{job_id}/export")
    def export_status(job_id: str) -> dict:
        job_or_404(job_id)
        return exports.get(job_id)

    @app.post("/api/jobs/{job_id}/export/cancel")
    def export_cancel(job_id: str) -> dict:
        exports.cancel(job_id)
        return exports.get(job_id)

    @app.put("/api/jobs/{job_id}/preset")
    def put_preset(job_id: str, body: PresetUpdate) -> dict:
        job = job_or_404(job_id)
        try:
            data = {"facecam": clip_svc.validate_box(body.facecam),
                    "gameplay": clip_svc.validate_box(body.gameplay), "auto": False}
        except ValueError as e:
            raise HTTPException(400, str(e))
        return clip_svc.save_preset(cfg.paths.data_dir, clip_svc.preset_key(job), data)

    @app.get("/api/jobs/{job_id}/audio")
    def audio(job_id: str) -> FileResponse:
        """The job's audio, so the transcript view can play from any line (supports seeking)."""
        job_or_404(job_id)
        p = runner.job_paths(job_id).audio
        if not p.exists():
            raise HTTPException(404, "No audio yet")
        return FileResponse(p, media_type="audio/wav")

    @app.post("/api/jobs/{job_id}/resume")
    def resume(job_id: str) -> dict:
        job_or_404(job_id)
        if runner.is_active(job_id):
            raise HTTPException(409, "Job is already queued or running")
        runner.resume(job_id)
        return job_or_404(job_id)

    @app.post("/api/jobs/{job_id}/rerun/{step}")
    def rerun(job_id: str, step: str) -> dict:
        job_or_404(job_id)
        if step not in STEP_NAMES:
            raise HTTPException(400, f"Unknown step {step}")
        if runner.is_active(job_id):
            raise HTTPException(409, "Job is queued or running; cancel it first")
        runner.rerun_from(job_id, step)
        return job_or_404(job_id)

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str) -> dict:
        job = job_or_404(job_id)
        runner.cancel(job_id)
        if job["status"] == "queued":
            db.update_job(job_id, status="cancelled")
        return job_or_404(job_id)

    @app.delete("/api/jobs/{job_id}", status_code=204)
    def delete(job_id: str) -> None:
        job_or_404(job_id)
        if runner.is_active(job_id):
            raise HTTPException(409, "Cancel the job before deleting it")
        db.delete_job(job_id)
        delete_job_files(runner.job_paths(job_id).root)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
