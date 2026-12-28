"""The agent loop: one model, a few typed tools, and a finish tool whose input is the agent's result.

A manual tool-use loop on the Messages API, so every request passes the spend gate and is recorded
(through llm.send). History is append-only and tools run only when the model stopped to use them.
"""
from __future__ import annotations

import contextvars
import json
import logging
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import anthropic
from pydantic import BaseModel, ValidationError

from .. import llm, logs
from ..models import Settings
from ..store import Store

log = logging.getLogger(__name__)

RESUMES = 5          # times one agent may continue a turn that a server tool paused
SUMMARY_CHARS = 300  # an event's summary is one short line


class AgentError(llm.BadOutputError):
    """An agent stopped without a usable result; its requests were billed."""


class TurnCapError(AgentError):
    """An agent used every turn it is allowed without reporting a result."""


class ToolError(Exception):
    """A tool refused or failed in a way the model can act on; the message goes back as an error result."""


class NoInput(BaseModel):
    """A tool that takes no arguments."""


@dataclass
class Ctx:
    """What one running agent's tools can reach: the store, its own role (if any), and its scratch state."""
    store: Store
    settings: Settings
    run_id: int = 0                       # 0 = agent work outside a run
    agent: str = ""
    job_id: Optional[str] = None
    state: dict = field(default_factory=dict)
    run: Any = None                       # the orchestrator's run state, for the lead and the tracker
    warmed: Optional[threading.Event] = None   # set once this agent's first response is back (its prefix is cached)
    cost: float = 0.0
    turns: int = 0

    def emit(self, type: str, summary: str) -> None:
        """Append one event to the trace the UI polls. Never the log file: summaries can name companies and roles."""
        text = " ".join(str(summary).split())
        if len(text) > SUMMARY_CHARS:
            text = text[:SUMMARY_CHARS - 1] + "…"
        try:
            self.store.add_event(self.run_id, self.agent, type, text, self.job_id, round(self.cost, 6))
        except Exception:   # the trace is for show; losing a line must not stop the agent
            log.warning("could not record a %s event for the %s agent", type, self.agent, exc_info=True)


@dataclass(frozen=True)
class Tool:
    """A plain function the model may call. run() returns (payload for the model, one line for the trace)."""
    name: str
    description: str
    input: type[BaseModel]
    run: Callable[[Ctx, Any], tuple[Any, str]]
    say: Optional[Callable[[Ctx, Any], str]] = None    # one line for the trace when the call starts

    def schema(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": strict_schema(self.input),
                "strict": True}


@dataclass
class Agent:
    name: str
    system: str                 # the prompt file's text
    tools: list[Tool]
    finish: Tool                # ends the agent; its input is the structured result, and run() may refuse it
    model: str
    max_turns: int = 12         # requests, counting resumed turns and the reminder
    max_tokens: int = 16000
    server_tools: list[dict] = field(default_factory=list)   # Anthropic-hosted tools (web search)
    workers: int = 4            # tool calls from one turn that may run at once
    cache_turns: bool = False   # also cache the growing conversation; worth it only for long, heavy agents


def strict_schema(model: type[BaseModel]) -> dict:
    """A pydantic model as a strict tool schema: closed objects with every property required."""
    def close(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if node.get("type") == "object":
            node["required"] = list(node.get("properties") or {})
            node["additionalProperties"] = False
        for sub in (node.get("properties") or {}).values():
            close(sub)
        for sub in (node.get("$defs") or {}).values():
            close(sub)
        close(node.get("items"))
        for key in ("anyOf", "allOf"):
            for sub in node.get(key) or []:
                close(sub)
    schema = anthropic.transform_schema(model)
    schema.setdefault("properties", {})
    close(schema)
    return schema


_STOPPED = {
    "refusal": "The model declined this request.",
    "max_tokens": "The model's response was cut off before it finished. Try again.",
    "schema_enforcement_failed": "The model's tool call didn't match the expected format. Try again.",
    "model_context_window_exceeded": "The conversation grew too long for the model.",
}


def run_agent(agent: Agent, ctx: Ctx, task: str, context: Optional[list[dict]] = None) -> BaseModel:
    """Run one agent to its result (the validated input of its finish tool). Raises SpendCapError, AgentError or LLMError."""
    ctx.agent = agent.name
    llm.current_job.set(ctx.job_id)
    system = [{"type": "text", "text": agent.system}, *(context or [])]
    # One breakpoint on the last stable block: the tools, the prompt and the candidate cache together.
    system[-1] = {**system[-1], "cache_control": {"type": "ephemeral"}}
    by_name = {t.name: t for t in (*agent.tools, agent.finish)}
    kwargs: dict = dict(model=agent.model, max_tokens=agent.max_tokens, system=system,
                        tools=[t.schema() for t in by_name.values()] + agent.server_tools,
                        tool_choice={"type": "auto"}, **llm.model_params(ctx.settings, agent.model))
    if agent.cache_turns:
        kwargs["cache_control"] = {"type": "ephemeral"}   # a second, moving breakpoint at the end of the conversation
    messages: list[dict] = [{"role": "user", "content": task}]
    kind = f"agent:{agent.name}"
    nudged, resumes = False, 0
    ctx.emit("agent_start", f"{agent.name.capitalize()} started")
    log.info("agent %s started model=%s job=%s", agent.name, agent.model, ctx.job_id or "-")
    try:
        while ctx.turns < agent.max_turns:
            ctx.turns += 1
            try:
                resp, cost = llm.send(ctx.settings, kind, agent.model,
                                      lambda c: c.beta.messages.create(messages=messages, **kwargs))
            finally:
                if ctx.warmed is not None:
                    ctx.warmed.set()
            ctx.cost += cost
            if getattr(resp, "container", None) is not None:   # a server tool's sandbox: keep using the same one
                kwargs["container"] = resp.container.id
            stop = resp.stop_reason
            if stop == "pause_turn":            # a server tool paused the turn: send it back unchanged to continue
                resumes += 1
                if resumes > RESUMES:
                    raise AgentError(f"The {agent.name} agent's turn stayed paused after {RESUMES} tries.")
                messages.append({"role": "assistant", "content": resp.content})
                continue
            if stop == "tool_use":
                calls = [b for b in resp.content if b.type == "tool_use"]
                if not calls:
                    raise AgentError(f"The {agent.name} agent stopped to use a tool but named none.")
                messages.append({"role": "assistant", "content": resp.content})
                for b in resp.content:
                    if b.type == "text" and b.text.strip():
                        ctx.emit("note", b.text)
                done, results = _run_tools(agent, ctx, calls, by_name)
                if done is not None:
                    log.info("agent %s finished turns=%d cost_usd=%.4f job=%s", agent.name, ctx.turns, ctx.cost, ctx.job_id or "-")
                    return done
                messages.append({"role": "user", "content": results})   # every result in one message
                continue
            if stop in ("end_turn", "stop_sequence"):
                if nudged:
                    raise AgentError(f"The {agent.name} agent ended without reporting a result.")
                nudged = True
                if resp.content:
                    messages.append({"role": "assistant", "content": resp.content})
                name = agent.finish.name
                messages.append({"role": "user", "content": f"You ended your turn without calling `{name}`. "
                                                            f"Call `{name}` now with your result."})
                ctx.emit("note", f"Ended a turn without reporting; reminded to call {name}")
                continue
            # refusal, max_tokens, schema_enforcement_failed or anything new: the content may hold partial calls, so none run.
            raise AgentError(_STOPPED.get(stop or "", f"The {agent.name} agent stopped unexpectedly ({stop})."))
        raise TurnCapError(f"The {agent.name} agent used all {agent.max_turns} of its turns without finishing.")
    except Exception as e:
        ctx.emit("error", str(e) if isinstance(e, llm.LLMError) else f"{agent.name.capitalize()} failed ({type(e).__name__})")
        log.warning("agent %s failed: %s turns=%d cost_usd=%.4f job=%s", agent.name, type(e).__name__, ctx.turns,
                    ctx.cost, ctx.job_id or "-")
        raise


def where(e: BaseException) -> str:
    """file:line of the frame that raised, for a log line that must not carry the message."""
    frames = traceback.extract_tb(e.__traceback__)
    return f"{frames[-1].filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{frames[-1].lineno}" if frames else "?"


def _result(call, content: Any, is_error: bool = False) -> dict:
    out = {"type": "tool_result", "tool_use_id": call.id,
           "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)}
    if is_error:
        out["is_error"] = True
    return out


def _run_tools(agent: Agent, ctx: Ctx, calls: list, by_name: dict[str, Tool]) -> tuple[Optional[BaseModel], list[dict]]:
    """Run one turn's tool calls together. Returns (the agent's result if it finished, a tool_result per call in order)."""
    alone = len(calls) == 1
    finished: list[BaseModel] = []

    def one(call) -> dict:
        tool = by_name.get(call.name)
        if tool is None:
            return _result(call, f"There is no tool named {call.name}.", True)
        if tool is agent.finish and not alone:
            return _result(call, f"Call `{tool.name}` on its own, after you have read the results of your other tools.", True)
        try:
            args = tool.input.model_validate(call.input)
        except ValidationError as e:
            fields = "; ".join(f"{'.'.join(map(str, x['loc'])) or 'input'}: {x['msg']}"
                               for x in e.errors(include_input=False, include_url=False)[:3])
            return _result(call, f"Invalid input for {tool.name} ({fields}).", True)
        if tool is not agent.finish:
            ctx.emit("tool_call", (tool.say(ctx, args) if tool.say else "") or tool.name)
        try:
            payload, summary = tool.run(ctx, args)
        except ToolError as e:
            ctx.emit("tool_result", f"{tool.name} was refused: {e}")
            return _result(call, str(e), True)
        except llm.SpendCapError:
            raise
        except Exception as e:             # type and place only: a message or traceback could quote a resume or posting
            log.warning("tool %s failed in the %s agent: %s at %s", tool.name, agent.name, type(e).__name__, where(e))
            ctx.emit("tool_result", f"{tool.name} failed ({type(e).__name__})")
            return _result(call, f"{tool.name} failed: {logs.brief(e)}. Carry on without it or try once more.", True)
        if tool is agent.finish:
            finished.append(args)
            ctx.emit("agent_finish", summary)
        else:
            ctx.emit("tool_result", summary)
        return _result(call, payload)

    if alone:
        results = [contextvars.copy_context().run(one, calls[0])]
    else:
        with ThreadPoolExecutor(max_workers=max(1, min(len(calls), agent.workers))) as pool:
            futures = [pool.submit(contextvars.copy_context().run, one, c) for c in calls]
            results = [f.result() for f in futures]
    return (finished[0] if finished else None), results
