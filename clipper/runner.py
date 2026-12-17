"""Runs jobs one at a time in a background thread, step by step.

- Steps already marked 'done' are skipped, so resuming a failed job continues
  where it stopped instead of starting over.
- One worker on purpose: transcription and the LLM use all of the CPU/GPU anyway.
"""

from __future__ import annotations

import logging
import queue
import secrets
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

from .config import Config
from .db import Database
from .steps import PIPELINE, STEP_NAMES
from .steps.base import Cancelled, JobPaths, StepContext, StepError, StepNotReady
from .system import SystemInfo

log = logging.getLogger("clipper.runner")


def new_job_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)


class JobRunner:
    def __init__(self, cfg: Config, db: Database, system: SystemInfo):
        self.cfg = cfg
        self.db = db
        self.system = system
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._cancel: dict[str, threading.Event] = {}
        self._current: str | None = None
        self._thread = threading.Thread(target=self._worker, name="job-runner", daemon=True)

    def start(self) -> None:
        self.db.mark_interrupted()
        self._thread.start()

    def job_paths(self, job_id: str) -> JobPaths:
        return JobPaths(self.cfg.paths.jobs_dir / job_id)

    # ---- public API -------------------------------------------------------
    def create_job(self, source: str, source_type: str, platform: str | None,
                   options: dict | None = None) -> dict:
        job_id = new_job_id()
        paths = self.job_paths(job_id)
        paths.root.mkdir(parents=True)
        paths.clips_dir.mkdir()
        job = self.db.create_job(job_id, source, source_type, platform, STEP_NAMES, options)
        self.enqueue(job_id)
        return job

    def enqueue(self, job_id: str) -> None:
        self.db.update_job(job_id, status="queued", error=None)
        self._cancel[job_id] = threading.Event()
        self._queue.put(job_id)

    def resume(self, job_id: str) -> None:
        """Continue from the first step that is not done."""
        self.enqueue(job_id)

    def rerun_from(self, job_id: str, step: str) -> None:
        """Redo `step` and everything after it (e.g. after changing scoring weights)."""
        if job_id == self._current:
            raise RuntimeError("Job is running; cancel it first.")
        self.db.reset_steps_from(job_id, step)
        self.enqueue(job_id)

    def cancel(self, job_id: str) -> None:
        ev = self._cancel.get(job_id)
        if ev:
            ev.set()

    def is_active(self, job_id: str) -> bool:
        job = self.db.get_job(job_id)
        return bool(job and job["status"] in ("queued", "running"))

    # ---- worker -----------------------------------------------------------
    def _worker(self) -> None:
        while True:
            job_id = self._queue.get()
            try:
                self._run_job(job_id)
            except Exception:  # never let the worker die
                log.exception("job %s crashed the runner", job_id)
            finally:
                self._current = None

    def _run_job(self, job_id: str) -> None:
        job = self.db.get_job(job_id)
        cancel = self._cancel.setdefault(job_id, threading.Event())
        if job is None or job["status"] != "queued":
            return  # deleted or cancelled while waiting
        if cancel.is_set():
            self.db.update_job(job_id, status="cancelled")
            return
        if not self.system.ffmpeg_ok:
            self.db.update_job(job_id, status="failed",
                               error="ffmpeg is not installed. Install it and restart Clipper.")
            return

        self._current = job_id
        self.db.update_job(job_id, status="running", error=None)
        paths = self.job_paths(job_id)
        paths.root.mkdir(parents=True, exist_ok=True)
        done = {s["step"] for s in job["steps"] if s["status"] == "done"}

        for step in PIPELINE:
            if step.name in done:
                continue
            self.db.update_job(job_id, current_step=step.name)
            self.db.update_step(job_id, step.name, status="running", progress=0,
                                message=None, started_at=time.time(), finished_at=None)
            ctx = StepContext(
                job_id=job_id,
                job=self.db.get_job(job_id) or job,
                paths=paths,
                config=self.cfg,
                system=self.system,
                db=self.db,
                _progress=lambda f, m, s=step.name: self._report(job_id, s, f, m),
                _cancel=cancel,
            )
            ctx.log(f"[{datetime.now():%H:%M:%S}] start {step.name}")
            try:
                step.run(ctx)
            except Cancelled:
                self._finish_step(job_id, step.name, "failed", "Cancelled")
                self.db.update_job(job_id, status="cancelled")
                return
            except StepNotReady as e:
                self._finish_step(job_id, step.name, "blocked", str(e))
                self.db.update_job(job_id, status="blocked", error=f"{step.label}: {e}")
                return
            except StepError as e:
                ctx.log(f"error: {e}")
                self._finish_step(job_id, step.name, "failed", str(e))
                self.db.update_job(job_id, status="failed", error=f"{step.label}: {e}")
                return
            except Exception as e:
                ctx.log(traceback.format_exc())
                self._finish_step(job_id, step.name, "failed", f"{type(e).__name__}: {e}")
                self.db.update_job(job_id, status="failed",
                                   error=f"{step.label}: unexpected error ({type(e).__name__}: {e})."
                                         f" Details in {paths.log}")
                return
            ctx.log(f"[{datetime.now():%H:%M:%S}] done {step.name}")
            # keep the step's last message (e.g. "Audio 3:12:00 · 41,233 chat messages")
            self._finish_step(job_id, step.name, "done", ..., progress=1.0)

        self.db.update_job(job_id, status="done", current_step=None)

    def _report(self, job_id: str, step: str, fraction: float, message: str | None) -> None:
        fields: dict = {"progress": round(fraction, 4)}
        if message is not None:
            fields["message"] = message
        self.db.update_step(job_id, step, **fields)

    def _finish_step(self, job_id: str, step: str, status: str, message,
                     progress: float | None = None) -> None:
        fields: dict = {"status": status, "finished_at": time.time()}
        if message is not ...:
            fields["message"] = message
        if progress is not None:
            fields["progress"] = progress
        self.db.update_step(job_id, step, **fields)


def delete_job_files(root: Path) -> None:
    import shutil

    if root.exists():
        shutil.rmtree(root)
