"""Downloads only the video sections around the candidates."""

from __future__ import annotations

from .base import StepContext, StepNotReady


def run(ctx: StepContext) -> None:
    raise StepNotReady("Not built yet: arrives in Phase 4.")
