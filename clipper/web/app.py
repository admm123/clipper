"""FastAPI backend for the local UI. Bound to 127.0.0.1 only."""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import __version__
from ..config import Config
from ..db import Database
from ..runner import JobRunner, delete_job_files
from ..sources import SourceError, parse_source, parse_timestamp
from ..steps import PIPELINE, STEP_NAMES
from .. import settings as settings_mod
from ..system import SystemInfo
from ..updates import YtDlpUpdater

STATIC = Path(__file__).parent / "static"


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

    @app.get("/api/system")
    def get_system() -> dict:
        return {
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
        return db.list_jobs()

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
            "candidates": _json.loads(paths.candidates.read_text(encoding="utf-8")),
            "scores": _json.loads(scores_file.read_text(encoding="utf-8")) if scores_file.exists() else None,
            "meta": job["meta"], "platform": job["platform"],
        }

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
