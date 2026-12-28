"""Agents mode: a run done by a lead agent and four role agents (Scout, Matcher, Applier, Tracker).

The same roles as the Claude Code mode in agents/*.md and skills/recruit, on the app's own tools.
Needs Claude for every step; with a local model or no key the app uses the quick pipeline instead.
"""
from __future__ import annotations

from typing import Optional

from ..models import Settings


def can_agents(settings: Settings) -> bool:
    """Agents run on Claude only: a key is set and neither step is handed to a local model."""
    return bool(settings.api_key) and settings.score_provider == "claude" and settings.draft_provider == "claude"


def mode(settings: Settings, asked: Optional[str] = None) -> str:
    """The run mode in effect: what was asked for (else the saved choice), or quick when agents can't run."""
    return "agents" if (asked or settings.run_mode) == "agents" and can_agents(settings) else "quick"
