"""Local-model mode: each action needs only what it uses, so scoring and drafting run with no Anthropic key."""
import json
import time

import pytest

from fakes import fit
from jobhunt import llm, pipeline
from jobhunt.models import Preferences, Settings

TAILORED = {"headline": "", "skills": [], "notes": [],
            "entries": [{"entry_id": "e1", "heading": "", "bullets": ["Cut latency 40% with a cache"], "source_bullet_ids": ["b1"]}]}
REPLIES = {"FitScore": fit(85), "TailoredResume": TAILORED, "AnswerSet": {"answers": [], "gaps": []},
           "ShortBullets": {"bullets": []}}


@pytest.fixture
def ollama(monkeypatch):
    """A fake local provider. Any attempt to reach Claude fails the test."""
    calls = []

    def fake(settings, path, body=None, timeout=600):
        calls.append(body["format"]["title"])
        return {"message": {"content": json.dumps(REPLIES[body["format"]["title"]])}, "prompt_eval_count": 900, "eval_count": 50}
    monkeypatch.setattr(llm, "_ollama", fake)
    monkeypatch.setattr(llm.anthropic, "Anthropic", lambda **kw: pytest.fail("local mode must not build a Claude client"))
    return calls


@pytest.fixture
def role(store, profile):
    store.put_doc("profile", profile)
    store.insert_job({"id": "j1", "company": "Acme", "title": "SWE Intern"})
    store.update_job("j1", description="Go")


def _local(store, **kw):
    store.put_settings(Settings(**{"score_provider": "local", "draft_provider": "local", "local_model": "qwen3:14b", **kw}))


def _wait(check, seconds=10):
    deadline = time.time() + seconds
    while not check() and time.time() < deadline:
        time.sleep(0.02)
    assert check()


def test_missing_names_exactly_what_each_step_needs():
    nothing, key = Settings(), Settings(api_key="x")
    local = Settings(score_provider="local", draft_provider="local", local_model="m")
    mixed = Settings(score_provider="local", local_model="m")                       # drafting still on Claude
    assert llm.missing(nothing, "score") == llm.NO_KEY and llm.missing(key, "score", "tailor", "parse") == ""
    assert llm.missing(local, "score") == "" and llm.missing(local, "tailor", "answers") == ""
    assert llm.missing(local, "parse") == llm.NO_KEY and llm.missing(local, "outreach") == llm.NO_KEY   # always Claude
    assert llm.missing(mixed, "score") == "" and llm.missing(mixed, "tailor", "answers") == llm.NO_KEY
    assert llm.missing(Settings(score_provider="local"), "score") == llm.NO_LOCAL_MODEL
    assert llm.missing(Settings(score_provider="local", api_key="x"), "score") == llm.NO_LOCAL_MODEL


def test_state_tells_local_mode_from_nothing_configured(api, store):
    flags = lambda: {k: api.get("/api/state").json()[k] for k in ("has_key", "can_score", "can_draft")}
    assert flags() == {"has_key": False, "can_score": False, "can_draft": False}
    store.put_settings(Settings(score_provider="local"))                            # chosen, but no model picked yet
    assert flags() == {"has_key": False, "can_score": False, "can_draft": False}
    store.put_settings(Settings(score_provider="local", local_model="qwen3:14b"))
    assert flags() == {"has_key": False, "can_score": True, "can_draft": False}
    _local(store)
    assert flags() == {"has_key": False, "can_score": True, "can_draft": True}
    store.put_settings(Settings(api_key="x"))
    assert flags() == {"has_key": True, "can_score": True, "can_draft": True}


def test_run_scores_with_a_local_model_and_no_key(monkeypatch, api, store, role, ollama):
    monkeypatch.setattr(pipeline, "run_in_background", lambda st, **kw: pipeline.run(st, **kw) or True)
    r = api.post("/api/run", json={"scan": False, "score": True})
    assert r.status_code == 400 and r.json()["detail"] == llm.NO_KEY               # nothing configured
    assert api.post("/api/run", json={"scan": False, "score": False}).status_code == 200   # a scan alone needs nothing
    store.put_settings(Settings(score_provider="local"))
    r = api.post("/api/run", json={"scan": False, "score": True})
    assert r.status_code == 400 and r.json()["detail"] == llm.NO_LOCAL_MODEL
    _local(store)
    assert api.post("/api/run", json={"scan": False, "score": True}).json()["started"] is True
    job = store.job("j1")
    assert job["score"] == 85 and job["status"] == "review" and ollama == ["FitScore"]
    usage = store._q("SELECT model, cost FROM usage")
    assert [(u["model"], u["cost"]) for u in usage] == [("local:qwen3:14b", 0.0)]


def test_scheduled_run_is_due_in_local_mode():
    from jobhunt.server import run_due
    assert run_due(Settings(auto_run_hours=6, score_provider="local", local_model="m"), None, 1e9, running=False)
    assert not run_due(Settings(auto_run_hours=6, score_provider="local"), None, 1e9, running=False)   # no model picked
    assert not run_due(Settings(auto_run_hours=6), None, 1e9, running=False)                           # no key, not local


def test_rescore_and_drafting_work_without_a_key(api, store, role, ollama, draft_queue):
    _local(store)
    assert api.post("/api/jobs/rescore", json={"ids": ["j1"]}).json() == {"started": 1}
    _wait(lambda: store.job("j1")["score"] == 85)
    assert api.post("/api/jobs/j1/score").json()["score"] == 85
    assert api.post("/api/jobs/j1/draft?background=true").json()["status"] == "drafting"
    _wait(lambda: store.job("j1")["status"] != "drafting")
    job = store.job("j1")
    assert job["last_error"] == "" and job["package"]["tailored"]["entries"][0]["bullets"]
    assert api.post("/api/jobs/j1/draft").json()["package"]["pages"] == 1                   # and in the foreground
    assert set(ollama) >= {"FitScore", "TailoredResume", "AnswerSet"}
    assert store.spent_in_window("day") == 0


def test_mixed_mode_asks_for_the_key_only_where_claude_is_needed(monkeypatch, api, store, role, ollama):
    store.put_settings(Settings(score_provider="local", local_model="qwen3:14b"))            # drafting stays on Claude
    assert api.post("/api/jobs/j1/score").json()["score"] == 85
    for call in (lambda: api.post("/api/jobs/j1/draft?background=true"), lambda: api.post("/api/jobs/j1/draft"),
                 lambda: api.post("/api/jobs/j1/outreach"),
                 lambda: api.post("/api/profile/import", files={"file": ("resume.txt", b"Alex Rivera", "text/plain")})):
        r = call()
        assert r.status_code == 400 and r.json()["detail"] == llm.NO_KEY
    assert store.job("j1")["status"] == "review"                                             # not left "drafting"

    store.put_doc("preferences", Preferences(auto_draft=True))
    store.update_job("j1", status="new", score=None)
    pipeline.run(store, do_scan=False)
    assert pipeline.progress.summary["score"]["scored"] == 1 and pipeline.progress.summary["drafted"] == 0
    assert pipeline.progress.errors == [f"Auto-draft skipped: {llm.NO_KEY}"]


def test_local_reply_is_still_checked_for_fabrication(monkeypatch, api, store, role, ollama):
    _local(store)
    invented = {**TAILORED, "entries": [{**TAILORED["entries"][0], "bullets": ["Cut latency 95% with a cache"]}]}
    monkeypatch.setitem(REPLIES, "TailoredResume", invented)
    t = api.post("/api/jobs/j1/draft").json()["package"]["tailored"]
    assert t["entries"][0]["bullets"][0] == "Cut latency 40% with a cache" and "95%" in t["warnings"][0]
