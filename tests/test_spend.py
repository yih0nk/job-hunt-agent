"""Spend protection: one gate before every paid call, honest prices, and no endless paid retries."""
import json
import re
from pathlib import Path

import anthropic
import httpx2
import pytest

from fakes import fit, mock_client
from jobhunt import llm, pipeline
from jobhunt.models import Preferences, Settings

JOB = {"company": "Acme", "title": "SWE Intern", "description": "Go"}
CHEAP = {"input_tokens": 10_000, "output_tokens": 1_000}      # $0.03 on Sonnet 5


def _attach(monkeypatch, store):
    monkeypatch.setattr(llm, "usage_hook", store.log_usage)
    monkeypatch.setattr(llm, "spent_hook", store.spent_in_window)


def _spend(store, usd, model="claude-sonnet-5"):
    store.log_usage(None, "score", model, {"input_tokens": 1, "output_tokens": 1}, usd)


def _no_calls(monkeypatch):
    def handler(request):
        pytest.fail("a paid request was sent")
    client = anthropic.Anthropic(api_key="t", http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
    monkeypatch.setattr(llm, "_client", lambda s: client)


# --- (a) one gate for every paid call -------------------------------------------------

def test_every_paid_call_stops_at_the_cap(monkeypatch, store, profile):
    _attach(monkeypatch, store)
    _no_calls(monkeypatch)
    _spend(store, 5.00)
    s, prefs = Settings(api_key="x"), Preferences()
    calls = {
        "parse": lambda: llm.parse_resume(s, b"resume text", "r.txt"),
        "score": lambda: llm.score(s, profile, prefs, JOB),
        "tailor": lambda: llm.tailor(s, profile, prefs, JOB),
        "answers": lambda: llm.answers(s, profile, prefs, JOB, None),
        "extract": lambda: llm.extract_job(s, "https://x.y", "t", "text"),
        "outreach": lambda: llm.outreach(s, profile, prefs, JOB, applied=False),
        "shorten": lambda: llm.shorten(s, profile, prefs, [{"key": "e1:0", "text": "t", "max_chars": 60}]),
        "roast": lambda: llm.roast(s, {"applied": 3}),
    }
    for name, call in calls.items():
        with pytest.raises(llm.SpendCapError) as e:
            call()
        assert (e.value.cap, e.value.spent, e.value.per) == (5.0, 5.0, "day"), name


def test_spend_counts_toward_the_cap_call_by_call(monkeypatch, store, profile):
    _attach(monkeypatch, store)
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(fit(), [], CHEAP))
    s = Settings(api_key="x", spend_cap_usd=0.05)
    llm.score(s, profile, Preferences(), JOB)          # $0.00 spent before
    llm.score(s, profile, Preferences(), JOB)          # $0.03 spent before
    with pytest.raises(llm.SpendCapError):             # $0.06 spent: stop
        llm.score(s, profile, Preferences(), JOB)
    assert store.usage_summary()["today"] == pytest.approx(0.06)


def test_a_cap_of_zero_means_no_cap(monkeypatch, store, profile):
    _attach(monkeypatch, store)
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(fit(), [], CHEAP))
    _spend(store, 900)
    assert llm.score(Settings(api_key="x", spend_cap_usd=0), profile, Preferences(), JOB).summary == "s"


def test_a_paused_turn_is_checked_again_before_it_continues(monkeypatch, store, profile):
    _attach(monkeypatch, store)
    sent = []

    def handler(request):
        body = json.loads(request.content)
        sent.append(body)
        return httpx2.Response(200, json={
            "id": "m", "type": "message", "role": "assistant", "model": body["model"], "stop_sequence": None,
            "content": [{"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "q"}}],
            "stop_reason": "pause_turn", "usage": {"input_tokens": 1_000_000, "output_tokens": 0}})
    client = anthropic.Anthropic(api_key="t", http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
    monkeypatch.setattr(llm, "_client", lambda s: client)
    with pytest.raises(llm.SpendCapError):             # the first request cost $5 on Opus 5; the cap is $1
        llm.outreach(Settings(api_key="x", spend_cap_usd=1.0), profile, Preferences(), JOB, applied=False)
    assert len(sent) == 1


def test_local_calls_cost_nothing_and_are_never_capped(monkeypatch, store, profile):
    _attach(monkeypatch, store)
    _no_calls(monkeypatch)
    _spend(store, 50)
    monkeypatch.setattr(llm, "_ollama", lambda *a, **kw: {"message": {"content": json.dumps(fit(61))},
                                                          "prompt_eval_count": 900_000, "eval_count": 900_000})
    s = Settings(score_provider="local", local_model="qwen3:14b", spend_cap_usd=1.0)
    assert llm.score(s, profile, Preferences(), JOB).role_fit.score == 61
    assert store.usage_summary()["today"] == 50        # the local call added $0
    llm.preflight(s, "score")                          # free steps pass the pre-check too
    with pytest.raises(llm.SpendCapError):
        llm.preflight(s, "score", "tailor")            # drafting is still on Claude


def test_cap_window_is_today_or_the_latest_run(store):
    import time
    _spend(store, 0.40)                                 # earlier today, before any run
    assert store.spent_in_window("day") == pytest.approx(0.40)
    assert store.spent_in_window("run") == pytest.approx(0.40)   # no run yet today: manual work counts against today
    time.sleep(0.01)
    store.start_run()
    assert store.spent_in_window("run") == 0            # a new run starts a new window
    _spend(store, 0.10)
    assert store.spent_in_window("run") == pytest.approx(0.10) and store.spent_in_window("day") == pytest.approx(0.50)
    store.conn.execute("UPDATE usage SET ts = ts - 86400 * 2")
    store.conn.execute("UPDATE runs SET started = started - 86400 * 2")
    assert store.spent_in_window("day") == 0 and store.spent_in_window("run") == 0   # never reaches back past midnight


# --- (b) the server and the pipeline say why ------------------------------------------

def _ready(store, profile, n=1):
    store.put_doc("profile", profile)
    store.put_settings(Settings(api_key="x", spend_cap_usd=1.0, spend_cap_set=True))
    for i in range(n):
        store.insert_job({"id": f"j{i}", "company": f"C{i}", "title": "SWE Intern"})
        store.update_job(f"j{i}", description="Go and SQL " * 30, status="new")


def test_server_answers_402_with_a_machine_readable_body(monkeypatch, api, store, profile):
    _ready(store, profile)
    _no_calls(monkeypatch)
    _spend(store, 1.25)
    want = {"error": "spend_cap", "cap": 1.0, "spent": 1.25, "per": "day"}
    posts = [("/api/jobs/j0/score", {}), ("/api/jobs/j0/draft", {}), ("/api/jobs/j0/draft?background=true", {}),
             ("/api/jobs/j0/outreach", {}), ("/api/recap/roast", {}), ("/api/jobs/rescore", {"json": {"ids": ["j0"]}}),
             ("/api/profile/import", {"files": {"file": ("r.txt", b"resume", "text/plain")}})]
    for path, kw in posts:
        r = api.post(path, **kw)
        body = r.json()
        assert r.status_code == 402, path
        assert {k: body[k] for k in want} == want and "spend cap" in body["detail"], path
    assert store.job("j0")["status"] == "new"           # nothing was queued or changed
    assert api.get("/api/usage").json()["cap"] == {"usd": 1.0, "per": "day", "spent": 1.25}


def test_run_stops_cleanly_at_the_cap_and_records_why(monkeypatch, store, profile):
    _attach(monkeypatch, store)
    _ready(store, profile, n=5)
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(fit(80), [], {"input_tokens": 200_000, "output_tokens": 0}))
    real = pipeline.score_new
    monkeypatch.setattr(pipeline, "score_new", lambda st: real(st, workers=1))   # one at a time: exact counts
    pipeline.run(store, do_scan=False)                  # each score costs $0.40 against a $1.00 cap
    summary = store.last_run()["summary"]
    assert summary["score"]["scored"] == 3 and summary["score"]["capped"] == 2 and summary["score"]["failed"] == 0
    assert "spend cap" in summary["capped"] and "$1.00 per day" in summary["capped"]
    assert any("spend cap" in e for e in pipeline.progress.errors) and not pipeline.progress.running
    assert len(store.jobs(["new"])) == 2                # untouched, scored on a later run


def test_auto_draft_stops_at_the_cap(monkeypatch, store, profile):
    _attach(monkeypatch, store)
    _ready(store, profile, n=2)
    store.put_doc("preferences", Preferences(auto_draft=True))
    for jid in ("j0", "j1"):
        store.update_job(jid, status="review", score=90)
    _no_calls(monkeypatch)
    _spend(store, 2.00)
    pipeline.run(store, do_scan=False)
    summary = store.last_run()["summary"]
    assert summary["drafted"] == 0 and "spend cap" in summary["capped"]
    assert [j["status"] for j in store.jobs()] == ["review", "review"]


def test_background_draft_records_the_cap_on_the_role(monkeypatch, store, profile, draft_queue):
    _attach(monkeypatch, store)
    _ready(store, profile)
    store.update_job("j0", status="review")
    _no_calls(monkeypatch)
    _spend(store, 3.00)                                 # the cap is reached before the worker gets to it
    pipeline.queue_draft(store, "j0")
    pipeline._drafts.join()
    j = store.job("j0")
    assert j["status"] == "review" and "spend cap" in j["last_error"]


# --- (c) a real default cap -----------------------------------------------------------

def test_new_install_defaults_to_five_dollars_a_day(store):
    s = store.settings()
    assert (s.spend_cap_usd, s.spend_cap_per, s.spend_cap_set) == (5.0, "day", False)


def test_stored_caps_from_before_the_default(store):
    old = {"api_key": "", "model": "claude-opus-5", "spend_cap_usd": 0.0, "spend_cap_per": "run"}
    store.conn.execute("INSERT INTO docs(key, body) VALUES('settings', ?)", (json.dumps(old),))
    assert store.settings().spend_cap_usd == 5.0        # an untouched 0 was the old default, not a choice
    assert store.settings().spend_cap_per == "run"
    store.conn.execute("UPDATE docs SET body=? WHERE key='settings'", (json.dumps({**old, "spend_cap_usd": 2.5}),))
    assert store.settings().spend_cap_usd == 2.5        # a cap the user set is kept


def test_user_can_still_choose_no_cap(monkeypatch, api, store, profile):
    assert api.get("/api/settings").json()["spend_cap_usd"] == 5.0
    assert api.put("/api/settings", json={"spend_cap_usd": 0}).json()["spend_cap_usd"] == 0
    assert store.settings().spend_cap_usd == 0 and store.settings().spend_cap_set     # survives a reload
    _spend(store, 900)
    store.put_settings(store.settings().model_copy(update={"api_key": "x"}))
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(fit(), [], CHEAP))
    llm.score(store.settings(), profile, Preferences(), JOB)                          # not blocked
    assert api.put("/api/settings", json={"effort": "low"}).json()["spend_cap_usd"] == 0   # other edits leave it alone


# --- (d) (e) prices -------------------------------------------------------------------

def test_every_model_the_app_offers_has_a_price():
    web = Path(__file__).resolve().parent.parent / "web" / "src"
    offered = {m.rstrip("-") for f in web.rglob("*.ts*") for m in re.findall(r"claude-[a-z]+-\d[\d-]*", f.read_text())}
    assert offered or not web.exists(), "expected the UI's model picker to list model ids"
    wanted = offered | {Settings().model, Settings().score_model,
                        "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5", "claude-fable-5-2"}
    assert not {m for m in wanted if m not in llm.PRICES}


def test_prices_match_the_published_table():
    assert llm.PRICES["claude-fable-5-2"] == (8.0, 40.0, 0.20)
    assert llm.PRICES["claude-opus-5-6"] == (4.0, 20.0, 0.20)
    assert llm.PRICES["claude-sonnet-5-6"] == (2.0, 10.0, 0.10)
    assert llm.PRICES["claude-opus-5"] == (5.0, 25.0, 0.50) and llm.PRICES["claude-sonnet-5"] == (2.0, 10.0, 0.20)
    u = {"input_tokens": 60_000, "output_tokens": 10_000, "cache_write": 0, "cache_read": 0}
    assert llm.estimate_cost("claude-haiku-5-5", u) == pytest.approx(0.006 + 0.005)
    u["cache_read"] = 50_000                            # a prompt over 100k tokens moves the whole call up a tier
    assert llm.estimate_cost("claude-haiku-5-5", u) == pytest.approx(0.03 + 0.025 + 0.0025)
    assert llm.estimate_cost("claude-haiku-4-5-20251001", u) == llm.estimate_cost("claude-haiku-4-5", u)


def test_unknown_model_is_charged_at_the_dearest_price_and_flagged(monkeypatch, store, profile):
    _attach(monkeypatch, store)
    u = {"input_tokens": 1_000_000, "output_tokens": 0, "cache_write": 0, "cache_read": 0}
    assert llm.FALLBACK_PRICE == (10.0, 50.0, 1.0) == max(llm.PRICES.values())
    assert llm.estimate_cost("claude-next-9", u) == 10.0
    assert not llm.price_known("claude-next-9") and llm.price_known("claude-opus-5") and llm.price_known("local:qwen3:14b")
    store.insert_job({"id": "j1", "company": "A", "title": "T"})
    store.insert_job({"id": "j2", "company": "B", "title": "T"})
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(fit(), [], {"input_tokens": 100_000, "output_tokens": 0}))
    llm.current_job.set("j1")
    llm.score(Settings(api_key="x", score_model="claude-next-9"), profile, Preferences(), JOB)
    llm.current_job.set("j2")
    llm.score(Settings(api_key="x"), profile, Preferences(), JOB)
    assert store.job("j1")["cost"] == {"total": 1.0, "by_kind": {"score": 1.0}, "estimated": True}
    assert store.job("j2")["cost"] == {"total": 0.2, "by_kind": {"score": 0.2}, "estimated": False}
    assert store.usage_summary()["estimated"] is True
    with pytest.raises(llm.SpendCapError):              # and that spend counts toward the cap
        llm.score(Settings(api_key="x", spend_cap_usd=1.0), profile, Preferences(), JOB)


# --- (f) failed scores are not re-billed forever ---------------------------------------

def test_failing_score_is_retried_a_few_times_then_parked(monkeypatch, store, profile):
    _ready(store, profile, n=2)
    tried = []

    def bad_score(settings, prof, prefs, job):
        tried.append(job["id"])
        if job["id"] == "j0":
            raise llm.BadOutputError("The model declined this request.")
        raise llm.LLMError("Rate limited by the Anthropic API. Try again in a minute.")
    monkeypatch.setattr(llm, "score", bad_score)
    for _ in range(5):
        assert pipeline.score_new(store, workers=1)["failed"] >= 1
    assert tried.count("j0") == pipeline.MAX_SCORE_ATTEMPTS == 3     # billed failures stop
    assert tried.count("j1") == 5                                    # a free, passing failure keeps retrying
    j0 = store.job("j0")
    assert j0["status"] == "new" and j0["score_attempts"] == 3
    assert "failed 3 times" in j0["last_error"] and "declined" in j0["last_error"]
    assert store.job("j1")["score_attempts"] == 0
    monkeypatch.undo()                                               # scoring by hand still works
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(fit(75), []))
    j0 = pipeline.score_one(store, "j0")
    assert (j0["status"], j0["score_attempts"], j0["last_error"]) == ("review", 0, "")
