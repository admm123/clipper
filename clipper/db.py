"""SQLite store for jobs, their pipeline steps, and clips."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id           TEXT PRIMARY KEY,
    created_at   REAL NOT NULL,
    source       TEXT NOT NULL,          -- URL or local file path
    source_type  TEXT NOT NULL,          -- 'url' | 'file'
    platform     TEXT,                   -- 'twitch' | 'youtube' | 'kick' | 'local'
    title        TEXT,
    status       TEXT NOT NULL,          -- queued | running | done | failed | blocked | cancelled
    current_step TEXT,
    error        TEXT,
    options      TEXT NOT NULL DEFAULT '{}',  -- JSON: time range etc.
    meta         TEXT NOT NULL DEFAULT '{}'   -- JSON: streamer, duration, date ...
);

CREATE TABLE IF NOT EXISTS job_steps (
    job_id      TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    step        TEXT NOT NULL,
    position    INTEGER NOT NULL,
    status      TEXT NOT NULL,           -- pending | running | done | failed | blocked
    progress    REAL NOT NULL DEFAULT 0, -- 0..1
    message     TEXT,
    started_at  REAL,
    finished_at REAL,
    PRIMARY KEY (job_id, step)
);

CREATE TABLE IF NOT EXISTS clips (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id        TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    rank          INTEGER,
    start_s       REAL NOT NULL,
    end_s         REAL NOT NULL,
    score         REAL,
    reason        TEXT,
    title         TEXT,
    layout        TEXT DEFAULT 'blur',   -- face | split | blur
    caption_style TEXT DEFAULT 'default',
    status        TEXT NOT NULL DEFAULT 'candidate',  -- candidate | approved | rejected
    preview_path  TEXT,
    final_path    TEXT,
    meta          TEXT NOT NULL DEFAULT '{}'
);
"""

JSON_COLS = {"options", "meta"}


def _row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in JSON_COLS & d.keys():
        d[k] = json.loads(d[k] or "{}")
    return d


class Database:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        with self.conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            c = sqlite3.connect(self.path, timeout=30)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys = ON")
            c.execute("PRAGMA journal_mode = WAL")
            try:
                yield c
                c.commit()
            finally:
                c.close()

    # ---- jobs -------------------------------------------------------------
    def create_job(self, job_id: str, source: str, source_type: str, platform: str | None,
                   steps: list[str], options: dict | None = None) -> dict:
        now = time.time()
        with self.conn() as c:
            c.execute(
                "INSERT INTO jobs (id, created_at, source, source_type, platform, status, options)"
                " VALUES (?, ?, ?, ?, ?, 'queued', ?)",
                (job_id, now, source, source_type, platform, json.dumps(options or {})),
            )
            c.executemany(
                "INSERT INTO job_steps (job_id, step, position, status) VALUES (?, ?, ?, 'pending')",
                [(job_id, s, i) for i, s in enumerate(steps)],
            )
        return self.get_job(job_id)  # type: ignore[return-value]

    def get_job(self, job_id: str) -> dict | None:
        with self.conn() as c:
            job = _row(c.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())
            if job:
                job["steps"] = [dict(r) for r in c.execute(
                    "SELECT step, status, progress, message, started_at, finished_at"
                    " FROM job_steps WHERE job_id = ? ORDER BY position", (job_id,))]
        return job

    def list_jobs(self) -> list[dict]:
        with self.conn() as c:
            ids = [r["id"] for r in c.execute("SELECT id FROM jobs ORDER BY created_at DESC")]
        return [j for j in (self.get_job(i) for i in ids) if j]

    def update_job(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        for k in JSON_COLS & fields.keys():
            fields[k] = json.dumps(fields[k])
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE jobs SET {cols} WHERE id = ?", (*fields.values(), job_id))

    def merge_job_meta(self, job_id: str, **meta: Any) -> None:
        job = self.get_job(job_id)
        if job:
            self.update_job(job_id, meta={**job["meta"], **meta})

    def delete_job(self, job_id: str) -> None:
        with self.conn() as c:
            c.execute("DELETE FROM jobs WHERE id = ?", (job_id,))

    # ---- steps ------------------------------------------------------------
    def update_step(self, job_id: str, step: str, **fields: Any) -> None:
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE job_steps SET {cols} WHERE job_id = ? AND step = ?",
                      (*fields.values(), job_id, step))

    def reset_steps_from(self, job_id: str, step: str) -> None:
        """Mark `step` and every later step as pending, so they run again."""
        with self.conn() as c:
            pos = c.execute("SELECT position FROM job_steps WHERE job_id = ? AND step = ?",
                            (job_id, step)).fetchone()
            if pos is None:
                raise KeyError(step)
            c.execute(
                "UPDATE job_steps SET status = 'pending', progress = 0, message = NULL,"
                " started_at = NULL, finished_at = NULL WHERE job_id = ? AND position >= ?",
                (job_id, pos["position"]),
            )

    # ---- clips --------------------------------------------------------------
    def replace_candidates(self, job_id: str, cands: list[dict]) -> None:
        """Replace the job's candidate clips (approved/rejected ones are kept)."""
        with self.conn() as c:
            c.execute("DELETE FROM clips WHERE job_id = ? AND status = 'candidate'", (job_id,))
            c.executemany(
                "INSERT INTO clips (job_id, rank, start_s, end_s, score, reason, title, meta)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(job_id, x["rank"], x["start"], x["end"], x["score"], x["reason"], x["title"],
                  json.dumps({"signals": x["signals"], "peak": x["peak"], "transcript": x.get("transcript", "")}))
                 for x in cands],
            )

    def get_clip(self, clip_id: int) -> dict | None:
        with self.conn() as c:
            return _row(c.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone())

    def update_clip(self, clip_id: int, **fields: Any) -> None:
        if "meta" in fields:
            fields["meta"] = json.dumps(fields["meta"])
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE clips SET {cols} WHERE id = ?", (*fields.values(), clip_id))

    def list_clips(self, job_id: str) -> list[dict]:
        with self.conn() as c:
            return [_row(r) for r in c.execute(  # type: ignore[misc]
                "SELECT * FROM clips WHERE job_id = ? ORDER BY rank", (job_id,))]

    def clip_counts(self) -> dict[str, dict[str, int]]:
        """{job_id: {status: count}} for every job with clips."""
        out: dict[str, dict[str, int]] = {}
        with self.conn() as c:
            for r in c.execute("SELECT job_id, status, COUNT(*) AS n FROM clips GROUP BY job_id, status"):
                out.setdefault(r["job_id"], {})[r["status"]] = r["n"]
        return out

    def list_all_clips(self, status: str | None = None, limit: int = 200) -> list[dict]:
        """Clips across all jobs, with the job's title and platform (for Home, Review, Exports)."""
        sql = ("SELECT clips.*, jobs.title AS job_title, jobs.platform AS job_platform FROM clips"
               " JOIN jobs ON jobs.id = clips.job_id")
        args: list[Any] = []
        if status:
            sql += " WHERE clips.status = ?"
            args.append(status)
        sql += " ORDER BY clips.id DESC LIMIT ?"
        args.append(limit)
        with self.conn() as c:
            return [_row(r) for r in c.execute(sql, args)]  # type: ignore[misc]

    def mark_interrupted(self) -> None:
        """On start-up, anything still 'running' was killed by a restart."""
        with self.conn() as c:
            c.execute("UPDATE job_steps SET status = 'failed', message = 'Interrupted by restart'"
                      " WHERE status = 'running'")
            c.execute("UPDATE jobs SET status = 'failed', error = 'Interrupted by restart'"
                      " WHERE status IN ('running', 'queued')")
