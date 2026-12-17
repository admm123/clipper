"""Combines chat, viewer clips, audio energy and the LLM into ranked candidates."""

from __future__ import annotations

from .base import StepContext, StepNotReady


def run(ctx: StepContext) -> None:
    raise StepNotReady("Not built yet: arrives in Phase 3.")
