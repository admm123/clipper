"""What every pipeline step gets and can raise."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from ..config import Config
    from ..db import Database
    from ..system import SystemInfo


class StepError(Exception):
    """A step failed for a reason the user should see (shown as-is in the UI)."""


class StepNotReady(Exception):
    """The step is not implemented yet (or a dependency is missing). The job is
    paused as 'blocked' and can be resumed later without redoing earlier steps."""


class Cancelled(Exception):
    pass


@dataclass
class JobPaths:
    """Fixed file layout inside jobs/<job-id>/. Each step reads the files
    written by earlier steps, so any step can be rerun on its own."""

    root: Path

    @property
    def source_video(self) -> Path: return self.root / "source.mp4"        # full video (local file / optional)
    @property
    def audio(self) -> Path: return self.root / "audio.wav"                # 16 kHz mono, for whisper + loudness
    @property
    def chat(self) -> Path: return self.root / "chat.json"                 # [{t, user, text}]
    @property
    def viewer_clips(self) -> Path: return self.root / "viewer_clips.json"  # Twitch clips viewers made
    @property
    def transcript(self) -> Path: return self.root / "transcript.json"     # fast pass, whole VOD
    @property
    def candidates(self) -> Path: return self.root / "candidates.json"
    @property
    def segments_dir(self) -> Path: return self.root / "segments"          # video only around candidates
    @property
    def clips_dir(self) -> Path: return self.root / "clips"                # rendered previews / finals
    @property
    def log(self) -> Path: return self.root / "job.log"


@dataclass
class StepContext:
    job_id: str
    job: dict                      # row from the DB at the time the step started
    paths: JobPaths
    config: "Config"
    system: "SystemInfo"
    db: "Database"
    _progress: Callable[[float, str | None], None]
    _cancel: threading.Event

    def progress(self, fraction: float, message: str | None = None) -> None:
        """Report 0..1 progress for this step; also checks for cancellation."""
        self.check_cancelled()
        self._progress(max(0.0, min(1.0, fraction)), message)

    def check_cancelled(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()

    def log(self, msg: str) -> None:
        with self.paths.log.open("a", encoding="utf-8") as f:
            f.write(msg.rstrip() + "\n")

    def save_meta(self, **meta: Any) -> None:
        self.db.merge_job_meta(self.job_id, **meta)

    @staticmethod
    def write_json(path: Path, data: Any) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)  # atomic: a crash never leaves a half-written file

    @staticmethod
    def read_json(path: Path) -> Any:
        return json.loads(path.read_text(encoding="utf-8"))
