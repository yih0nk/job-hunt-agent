"""The agent loop: tools run only when the model stopped to use them, every result goes back in one message,
and every way a turn can end without a result is a clean failure."""
import json
import threading
import time

import pytest
from pydantic import BaseModel

from fakes import reply, results, scripted_client, text, tool_use
from jobhunt import llm
from jobhunt.agents.runtime import Agent, AgentError, Ctx, NoInput, Tool, ToolError, TurnCapError, run_agent, strict_schema
from jobhunt.models import FitScore, Settings

CHEAP = {"input_tokens": 10_000, "output_tokens": 1_000}      # $0.03 on Sonnet 5


class Word(BaseModel):
    word: str


class Done(BaseModel):
    answer: str


def _agent(calls=None, **kw):
    calls = calls if calls is not None else []

    def echo(ctx, a):
        calls.append(a.word)
        return {"echo": a.word}, f"Echoed {a.word}"

    def broken(ctx, a):
        raise ValueError("disk on fire")

    def refuse(ctx, a):
        raise ToolError("Not allowed. Try echo instead.")

    def finish(ctx, a):
        if a.answer == "bad":
            raise ToolError("That answer is not acceptable. Send another.")
        return {"ok": True}, f"Finished with {a.answer}"

    tools = [Tool("echo", "Echo a word.", Word, echo, lambda ctx, a: f"Echoing {a.word}"),
             Tool("broken", "Always fails.", NoInput, broken), Tool("refuse", "Always refuses.", NoInput, refuse)]
    return Agent("tester", "You are a test agent.", tools, Tool("finish", "Report the answer.", Done, finish),
                 kw.pop("model", "claude-sonnet-5"), **kw)


def _run(monkeypatch, store, script, agent=None, settings=None, captured=None, usage=None, **kw):
    captured = captured if captured is not None else []
    monkeypatch.setattr(llm, "usage_hook", store.log_usage)
    monkeypatch.setattr(llm, "spent_hook", store.spent_in_window)
    client = scripted_client(script, captured, usage)
    monkeypatch.setattr(llm, "_client", lambda s: client)
    ctx = Ctx(store, settings or Settings(api_key="x"), **kw)
    return run_agent(agent or _agent(), ctx, "Do the thing."), ctx, captured


def _types(store, run_id=0):
    return [e["type"] for e in store.events(run_id)]


def test_one_tool_then_finish(monkeypatch, store):
    calls = []
    out, ctx, sent = _run(monkeypatch, store, [reply(text("Let me echo."), tool_use("echo", {"word": "hi"}, "t1")),
                                               reply(tool_use("finish", {"answer": "hi"}))], _agent(calls))
    assert out == Done(answer="hi") and calls == ["hi"] and ctx.turns == 2
    first, second = sent
    assert first["messages"] == [{"role": "user", "content": "Do the thing."}]
    assert first["tool_choice"] == {"type": "auto"}
    assert [m["role"] for m in second["messages"]] == ["user", "assistant", "user"]      # append-only history
    assert second["messages"][1]["content"][0] == {"type": "text", "text": "Let me echo."}   # the turn goes back unchanged
    assert second["messages"][1]["content"][1]["id"] == "t1"
    assert results(second) == [{"type": "tool_result", "tool_use_id": "t1", "content": json.dumps({"echo": "hi"})}]
    assert _types(store) == ["agent_start", "note", "tool_call", "tool_result", "agent_finish"]


def test_thinking_blocks_go_back_unchanged(monkeypatch, store):
    thought = {"type": "thinking", "thinking": "", "signature": "sig-abc"}
    script = [reply(thought, tool_use("echo", {"word": "hi"}, "t1")), reply(tool_use("finish", {"answer": "hi"}))]
    out, ctx, sent = _run(monkeypatch, store, script)
    assert sent[1]["messages"][1]["content"][0] == thought and sent[1]["messages"][1]["content"][1]["type"] == "tool_use"


def test_tools_are_strict_and_the_stable_prefix_is_cached(monkeypatch, store):
    context = [{"type": "text", "text": "<candidate>Alex</candidate>"}]
    monkeypatch.setattr(llm, "usage_hook", store.log_usage)
    sent = []
    client = scripted_client([reply(tool_use("finish", {"answer": "x"}))], sent)
    monkeypatch.setattr(llm, "_client", lambda s: client)
    run_agent(_agent(), Ctx(store, Settings(api_key="x"), run_id=7, job_id="j1"), "Do the thing.", context)
    body = sent[0]
    for tool in body["tools"]:
        assert tool["strict"] is True and tool["input_schema"]["additionalProperties"] is False
        assert tool["input_schema"]["required"] == list(tool["input_schema"]["properties"])
    assert [b.get("cache_control") for b in body["system"]] == [None, {"type": "ephemeral"}]   # one breakpoint, on the last stable block
    assert "cache_control" not in body                    # short agents skip the moving breakpoint...
    assert body["thinking"] == {"type": "adaptive"} and body["output_config"] == {"effort": "medium"}
    prefix = json.dumps([body["tools"], body["system"]])
    assert "j1" not in prefix and str(time.gmtime().tm_year) not in prefix      # no ids or dates before the breakpoint
    sent.clear()
    client2 = scripted_client([reply(tool_use("finish", {"answer": "x"}))], sent)
    monkeypatch.setattr(llm, "_client", lambda s: client2)
    run_agent(_agent(cache_turns=True), Ctx(store, Settings(api_key="x")), "Do the thing.")
    assert sent[0]["cache_control"] == {"type": "ephemeral"}                    # ...long ones cache the conversation too


def test_strict_schema_closes_every_object():
    schema = strict_schema(FitScore)
    sub = schema["$defs"]["SubScore"]
    assert schema["additionalProperties"] is False and sub["additionalProperties"] is False
    assert sub["required"] == ["score", "reason"] and "missing" in schema["required"]
    assert strict_schema(NoInput) == {"type": "object", "title": "NoInput", "description": "A tool that takes no arguments.",
                                      "properties": {}, "required": [], "additionalProperties": False}


def test_parallel_tools_run_together_and_answer_in_one_message(monkeypatch, store):
    gate, calls = threading.Barrier(3, timeout=5), []

    def slow(ctx, a):
        gate.wait()                      # passes only if all three calls are running at once
        calls.append(a.word)
        return a.word.upper(), f"Did {a.word}"

    agent = _agent()
    agent.tools[0] = Tool("echo", "Echo a word.", Word, slow)
    script = [reply(tool_use("echo", {"word": "a"}, "t1"), tool_use("echo", {"word": "b"}, "t2"), tool_use("echo", {"word": "c"}, "t3")),
              reply(tool_use("finish", {"answer": "abc"}))]
    out, ctx, sent = _run(monkeypatch, store, script, agent)
    assert sorted(calls) == ["a", "b", "c"] and out.answer == "abc"
    assert len(sent) == 2 and len(sent[1]["messages"]) == 3
    assert [(r["tool_use_id"], r["content"]) for r in results(sent[1])] == [("t1", "A"), ("t2", "B"), ("t3", "C")]


def test_a_failing_tool_is_reported_to_the_model_not_raised(monkeypatch, store):
    script = [reply(tool_use("broken", {}, "t1"), tool_use("refuse", {}, "t2"), tool_use("nope", {}, "t3"),
                    tool_use("echo", {"word": 5}, "t4"), tool_use("echo", {"word": "ok"}, "t5")),
              reply(tool_use("finish", {"answer": "ok"}))]
    out, ctx, sent = _run(monkeypatch, store, script)
    got = {r["tool_use_id"]: r for r in results(sent[1])}
    assert out.answer == "ok" and len(got) == 5
    assert got["t1"]["is_error"] is True and "disk on fire" in got["t1"]["content"]
    assert got["t2"] == {"type": "tool_result", "tool_use_id": "t2", "content": "Not allowed. Try echo instead.", "is_error": True}
    assert got["t3"]["is_error"] is True and "no tool named nope" in got["t3"]["content"]
    assert got["t4"]["is_error"] is True and "word" in got["t4"]["content"]
    assert "is_error" not in got["t5"]


def test_finish_runs_alone_and_can_be_refused(monkeypatch, store):
    calls = []
    script = [reply(tool_use("echo", {"word": "a"}, "t1"), tool_use("finish", {"answer": "early"}, "t2")),
              reply(tool_use("finish", {"answer": "bad"}, "t3")),
              reply(tool_use("finish", {"answer": "good"}, "t4"))]
    out, ctx, sent = _run(monkeypatch, store, script, _agent(calls))
    assert out.answer == "good" and calls == ["a"]
    early = {r["tool_use_id"]: r for r in results(sent[1])}
    assert early["t2"]["is_error"] is True and "on its own" in early["t2"]["content"] and "is_error" not in early["t1"]
    assert results(sent[2])[0]["is_error"] is True and "not acceptable" in results(sent[2])[0]["content"]
    assert _types(store).count("agent_finish") == 1


def test_a_paused_turn_is_resumed_unchanged(monkeypatch, store):
    search = {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {"query": "acme"}}
    script = [reply(text("Searching."), search, stop="pause_turn", container={"id": "cntr_1", "expires_at": "2027-01-01T00:00:00Z"}),
              reply(tool_use("finish", {"answer": "found"}))]
    out, ctx, sent = _run(monkeypatch, store, script)
    assert out.answer == "found" and len(sent) == 2
    assert "container" not in sent[0] and sent[1]["container"] == "cntr_1"               # the same sandbox carries on
    assert [m["role"] for m in sent[1]["messages"]] == ["user", "assistant"]             # no user turn added
    assert [b["type"] for b in sent[1]["messages"][1]["content"]] == ["text", "server_tool_use"]


def test_a_turn_that_stays_paused_fails(monkeypatch, store):
    paused = lambda body: reply(text("..."), stop="pause_turn")
    with pytest.raises(AgentError, match="stayed paused"):
        _run(monkeypatch, store, paused, _agent(max_turns=50))


@pytest.mark.parametrize("stop, says", [("refusal", "declined"), ("max_tokens", "cut off"),
                                        ("schema_enforcement_failed", "expected format"),
                                        ("model_context_window_exceeded", "too long"), ("something_new", "something_new")])
def test_other_stops_fail_cleanly_and_run_no_partial_call(monkeypatch, store, stop, says):
    calls = []
    with pytest.raises(AgentError, match=says) as e:
        _run(monkeypatch, store, [reply(tool_use("echo", {"word": "half"}), stop=stop)], _agent(calls))
    assert calls == [] and isinstance(e.value, llm.BadOutputError)
    assert _types(store) == ["agent_start", "error"]
    assert store._q("SELECT COUNT(*) n FROM usage")[0]["n"] == 1        # the failed turn was still billed and recorded


def test_missing_finish_gets_one_reminder_then_fails(monkeypatch, store):
    out, ctx, sent = _run(monkeypatch, store, [reply(text("All done!")), reply(tool_use("finish", {"answer": "ok"}))])
    assert out.answer == "ok"
    assert sent[1]["messages"][1] == {"role": "assistant", "content": [{"type": "text", "text": "All done!"}]}
    assert sent[1]["messages"][2]["role"] == "user" and "`finish`" in sent[1]["messages"][2]["content"]
    sent = []
    with pytest.raises(AgentError, match="without reporting a result"):
        _run(monkeypatch, store, [reply(text("Done.")), reply(text("Really done."))], captured=sent)
    assert len(sent) == 2                               # one reminder, never a second


def test_turn_cap_stops_a_looping_agent(monkeypatch, store):
    calls, sent = [], []
    loop = lambda body: reply(tool_use("echo", {"word": "again"}))
    with pytest.raises(TurnCapError, match="all 3 of its turns"):
        _run(monkeypatch, store, loop, _agent(calls, max_turns=3), captured=sent)
    assert len(sent) == 3 and len(calls) == 3


def test_usage_is_recorded_per_agent_and_per_job(monkeypatch, store):
    store.insert_job({"id": "j1", "company": "Acme", "title": "SWE"})
    script = [reply(tool_use("echo", {"word": "a"})), reply(tool_use("finish", {"answer": "a"}))]
    out, ctx, sent = _run(monkeypatch, store, script, usage=CHEAP, run_id=3, job_id="j1")
    rows = store._q("SELECT job_id, kind, model, cost FROM usage")
    assert [(r["job_id"], r["kind"], r["model"]) for r in rows] == [("j1", "agent:tester", "claude-sonnet-5")] * 2
    assert ctx.cost == pytest.approx(0.06) and store.job_cost("j1")["by_kind"] == {"agent:tester": 0.06}
    assert store.agent_costs(0) == {"tester": 0.06}
    assert [e["cost"] for e in store.events(3)] == [0.0, 0.03, 0.03, 0.06]     # the agent's spend so far, on each event


def test_spend_cap_mid_agent_sends_no_further_request(monkeypatch, store):
    calls, sent = [], []
    settings = Settings(api_key="x", spend_cap_usd=0.05, spend_cap_set=True)
    loop = lambda body: reply(tool_use("echo", {"word": "again"}))
    with pytest.raises(llm.SpendCapError):
        _run(monkeypatch, store, loop, _agent(calls), settings, sent, usage=CHEAP)
    assert len(sent) == 2 and len(calls) == 2           # $0.03, $0.06: the third request was never sent
    assert _types(store)[-1] == "error" and "spend cap" in store.events(0)[-1]["summary"]


def test_api_errors_use_the_shared_wording(monkeypatch, store):
    import anthropic
    import httpx2
    client = anthropic.Anthropic(api_key="t", max_retries=0, http_client=anthropic.DefaultHttpxClient(
        transport=httpx2.MockTransport(lambda r: httpx2.Response(401, json={"type": "error", "error": {"type": "authentication_error", "message": "bad"}}))))
    monkeypatch.setattr(llm, "_client", lambda s: client)
    with pytest.raises(llm.LLMError, match="API key was rejected"):
        run_agent(_agent(), Ctx(store, Settings(api_key="x")), "Do the thing.")


def test_model_family_parameters_follow_the_quick_pipeline(monkeypatch, store):
    for model, betas in (("claude-haiku-4-5", False), ("claude-opus-5", True)):
        sent = []
        client = scripted_client([reply(tool_use("finish", {"answer": "x"}))], sent)
        monkeypatch.setattr(llm, "_client", lambda s, client=client: client)
        run_agent(_agent(model=model), Ctx(store, Settings(api_key="x", effort="high")), "Do the thing.")
        body = sent[0]
        assert body["model"] == model
        assert ("thinking" in body, "output_config" in body) == ((False, False) if "haiku" in model else (True, True))
        assert (body.get("fallbacks") == "default") is betas


def test_the_log_file_never_carries_trace_text(monkeypatch, store, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    _run(monkeypatch, store, [reply(text("Acme Corp looks great"), tool_use("echo", {"word": "SECRETWORD"})),
                              reply(tool_use("finish", {"answer": "SECRETANSWER"}))])
    logged = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("jobhunt"))   # what the app's log file gets
    assert "agent tester finished" in logged
    assert "SECRET" not in logged and "Acme" not in logged
