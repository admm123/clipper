"""The pipeline: an ordered list of steps. Each step reads the previous steps'
files from the job folder, so a failed step can be rerun on its own."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from . import fetch, fetch_video, render, score, transcribe
from .base import StepContext


@dataclass(frozen=True)
class Step:
    name: str
    label: str
    run: Callable[[StepContext], None]


# Order matters. Video is fetched only after scoring, and only around the
# candidate moments, so a 3-hour VOD never has to be downloaded in full.
PIPELINE: list[Step] = [
    Step("fetch", "Download audio, chat & viewer clips", fetch.run),
    Step("transcribe", "Transcribe (fast pass)", transcribe.run),
    Step("score", "Find highlights", score.run),
    Step("fetch_video", "Download clip video", fetch_video.run),
    Step("render", "Render previews", render.run),
]

STEP_NAMES = [s.name for s in PIPELINE]
STEPS_BY_NAME = {s.name: s for s in PIPELINE}
