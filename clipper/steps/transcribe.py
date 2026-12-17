"""Fast whisper pass over the whole audio, with word timestamps."""

from __future__ import annotations

from .base import StepContext, StepNotReady


def run(ctx: StepContext) -> None:
    raise StepNotReady("Not built yet: arrives in Phase 2.")
