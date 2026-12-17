"""Downloads metadata, audio, chat replay and viewer clips (or reads a local file)."""

from __future__ import annotations

from .base import StepContext, StepNotReady


def run(ctx: StepContext) -> None:
    raise StepNotReady("Not built yet: arrives in Phase 1.")
