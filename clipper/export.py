"""Export approved clips: accurate captions, full-quality 1080x1920 render, and a .txt with
title, description and hashtags, into exports/<date>/<job>/. Runs in a background thread."""

from __future__ import annotations

import logging
import re
import shutil
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

from . import clips as clip_svc
from . import llm as llm_mod
from .steps.base import Cancelled, JobPaths, StepError

log = logging.getLogger("clipper.export")


def slug(text: str, n: int = 50) -> str:
    s = re.sub(r"[^\w\s-]", "", text or "", flags=re.U).strip()
    s = re.sub(r"[\s_-]+", "-", s)
    return (s[:n].strip("-") or "clip")


META_SYSTEM = (
    "You write upload text for short vertical clips (TikTok, YouTube Shorts, Instagram Reels) cut from "
    "live streams. Given the clip's transcript, write: a catchy title (max 70 characters, no hashtags), "
    "a one or two sentence description, and 5-8 relevant hashtags without spaces. Use the language of "
    "the transcript. Answer only with JSON."
)
META_SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "description": {"type": "string"},
                   "hashtags": {"type": "array", "items": {"type": "string"}}},
    "required": ["title", "description", "hashtags"],
}


def upload_text(cfg, system, job: dict, clip: dict, transcript: str) -> dict:
    meta = job.get("meta") or {}
    streamer = meta.get("streamer") or ""
    base_tags = ["#shorts", "#clips"] + ([f"#{re.sub(r'[^A-Za-z0-9_]', '', streamer)}"] if streamer else [])
    if job.get("platform") == "twitch":
        base_tags.append("#twitch")
    fallback = {
        "title": clip.get("title") or "Highlight",
        "description": (transcript[:200] + "…") if len(transcript) > 200 else transcript,
        "hashtags": base_tags,
    }
    if not cfg.llm.enabled or not transcript.strip():
        return fallback
    client = llm_mod.Ollama(cfg.llm.ollama_host, cfg.llm.model.for_device(system.device))
    try:
        client.check()
        ans = client.json_chat(META_SYSTEM,
                               f"Streamer: {streamer or 'unknown'}\nCurrent working title: {clip.get('title')}\n"
                               f"Transcript:\n{transcript[:3000]}", META_SCHEMA, max_tokens=300)
    except llm_mod.LLMError as e:
        log.info("upload text without LLM: %s", e)
        return fallback
    tags = [t if t.startswith("#") else "#" + t for t in (ans.get("hashtags") or []) if isinstance(t, str)]
    tags = [re.sub(r"\s+", "", t) for t in tags][:10]
    return {
        "title": str(ans.get("title") or fallback["title"])[:100],
        "description": str(ans.get("description") or fallback["description"])[:500],
        "hashtags": tags or base_tags,
    }


class ExportManager:
    """One export at a time per job; status is polled by the UI."""

    def __init__(self, cfg, system, db, runner):
        self.cfg, self.system, self.db, self.runner = cfg, system, db, runner
        self.status: dict[str, dict] = {}
        self._cancel: dict[str, threading.Event] = {}

    def get(self, job_id: str) -> dict:
        return self.status.get(job_id) or {"state": "idle"}

    def start(self, job_id: str) -> dict:
        if self.get(job_id).get("state") == "running":
            raise RuntimeError("An export for this job is already running.")
        approved = [c for c in self.db.list_clips(job_id) if c["status"] == "approved"]
        if not approved:
            raise RuntimeError("Approve at least one clip first.")
        self._cancel[job_id] = threading.Event()
        self.status[job_id] = {"state": "running", "done": 0, "total": len(approved), "message": "Starting",
                               "folder": None, "files": [], "errors": []}
        threading.Thread(target=self._run, args=(job_id,), name=f"export-{job_id}", daemon=True).start()
        return self.status[job_id]

    def cancel(self, job_id: str) -> None:
        if job_id in self._cancel:
            self._cancel[job_id].set()

    def _run(self, job_id: str) -> None:
        st = self.status[job_id]
        cancel = self._cancel[job_id]
        try:
            job = self.db.get_job(job_id)
            paths: JobPaths = self.runner.job_paths(job_id)
            folder = (self.cfg.paths.exports_dir / datetime.now().strftime("%Y-%m-%d")
                      / slug(job.get("title") or job_id, 60))
            folder.mkdir(parents=True, exist_ok=True)
            st["folder"] = str(folder)
            approved = sorted((c for c in self.db.list_clips(job_id) if c["status"] == "approved"),
                              key=lambda c: c["rank"] or 0)
            for i, clip in enumerate(approved):
                if cancel.is_set():
                    raise Cancelled()
                label = f"Clip {i + 1}/{len(approved)}"
                try:
                    edit = clip_svc.edit_state(self.cfg, clip)
                    if edit["captions"].get("style") not in (None, "", "none"):
                        st["message"] = f"{label}: accurate captions"
                        clip = clip_svc.accurate_words(
                            self.cfg, self.system, self.db, job, clip, paths, cancel=cancel,
                            on_progress=lambda f, m, lb=label: st.update(message=f"{lb}: {m}"))
                    st["message"] = f"{label}: rendering 1080×1920"
                    clip = clip_svc.render_preview(
                        self.cfg, self.system, self.db, job, clip, paths, final=True, cancel=cancel,
                        on_progress=lambda f, lb=label: st.update(message=f"{lb}: rendering {f * 100:.0f}%"))
                    words, _ = clip_svc.clip_words(self.cfg, paths, clip)
                    text = " ".join(w["word"] for w in words)
                    st["message"] = f"{label}: writing title and hashtags"
                    up = upload_text(self.cfg, self.system, job, clip, text)
                    name = f"{i + 1:02d}_{slug(up['title'])}"
                    dst = folder / f"{name}.mp4"
                    shutil.copy2(clip["final_path"], dst)
                    src_link = _source_link(job, clip["start_s"])
                    (folder / f"{name}.txt").write_text(
                        f"{up['title']}\n\n{up['description']}\n\n{' '.join(up['hashtags'])}\n\n"
                        f"---\nSource: {src_link or job['source']}\n"
                        f"Clip: {_fmt(clip['start_s'])}–{_fmt(clip['end_s'])}\n", encoding="utf-8")
                    meta = {**(clip.get("meta") or {}), "exported_to": str(dst), "upload": up}
                    self.db.update_clip(clip["id"], meta=meta)
                    st["files"].append(str(dst))
                except (StepError, llm_mod.LLMError) as e:
                    st["errors"].append(f"{label}: {e}")
                st["done"] = i + 1
            st["state"] = "done"
            st["message"] = f"Exported {len(st['files'])} clip(s)" + (f", {len(st['errors'])} failed" if st["errors"] else "")
        except Cancelled:
            st["state"], st["message"] = "cancelled", "Export cancelled"
        except Exception as e:
            log.error("export failed: %s", traceback.format_exc())
            st["state"], st["message"] = "failed", f"Export failed: {e}"
        st["finished_at"] = time.time()


def _fmt(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _source_link(job: dict, t: float) -> str | None:
    url = (job.get("meta") or {}).get("webpage_url")
    if not url or job.get("source_type") == "file":
        return None
    t = int(max(0, t))
    if job.get("platform") == "twitch":
        return f"{url.split('?')[0]}?t={t // 3600}h{t % 3600 // 60}m{t % 60}s"
    if job.get("platform") == "youtube":
        return f"{url}{'&' if '?' in url else '?'}t={t}s"
    return url
