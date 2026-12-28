"""The five agents: which prompt, tools and model each one runs with."""
from __future__ import annotations

import functools

from .. import llm
from ..models import Settings
from ..paths import resource_dir
from . import tools
from .runtime import Agent

APPLIER_SEARCHES = 3   # web searches one Applier may make for company facts (about $0.03)


@functools.lru_cache(maxsize=None)
def prompt(name: str) -> str:
    """An agent's prompt file, bundled with the app."""
    return (resource_dir() / "agents" / "prompts" / f"{name}.md").read_text(encoding="utf-8").strip()


def _cheap(settings: Settings) -> str:
    return settings.score_model or settings.model


def lead(settings: Settings) -> Agent:
    return Agent("lead", prompt("lead"), tools.LEAD_TOOLS, tools.LEAD_FINISH, settings.model, max_turns=20)


def scout(settings: Settings) -> Agent:
    return Agent("scout", prompt("scout"), tools.SCOUT_TOOLS, tools.SCOUT_FINISH, _cheap(settings), max_turns=14, workers=3)


def matcher(settings: Settings) -> Agent:
    # The scoring rubric is the quick pipeline's, word for word, so both modes judge alike.
    system = f"{prompt('matcher')}\n\n## Scoring rules\n{llm.SCORE_SYSTEM}"
    return Agent("matcher", system, tools.MATCHER_TOOLS, tools.MATCHER_FINISH, _cheap(settings), max_turns=6, max_tokens=8000)


def applier(settings: Settings) -> Agent:
    system = (f"{prompt('applier')}\n\n## Tailoring rules\n{llm.TAILOR_SYSTEM}\n\n## Answer rules\n{llm.ANSWER_SYSTEM}")
    return Agent("applier", system, tools.APPLIER_TOOLS, tools.APPLIER_FINISH, settings.model, max_turns=12,
                 server_tools=[llm.web_search_tool(settings.model, APPLIER_SEARCHES)], cache_turns=True)


def tracker(settings: Settings) -> Agent:
    return Agent("tracker", prompt("tracker"), tools.TRACKER_TOOLS, tools.TRACKER_FINISH, _cheap(settings), max_turns=6)
