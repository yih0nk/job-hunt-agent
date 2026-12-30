"""Agents mode over the HTTP API: picking the mode, following a run by polling, and the Draft button."""
import time

import pytest

from agent_team import Team, agent_of, called, setup
from fakes import fit, reply, tool_use
from jobhunt import llm, pipeline
from jobhunt.agents import orchestrator
from jobhunt.models import Settings


def _wait(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


def test_state_and_settings_carry_the_run_mode(api, store):
    state = lambda: {k: api.get("/api/state").json()[k] for k in ("can_agents", "run_mode")}
    assert state() == {"can_agents": False, "run_mode": "quick"}                # no key yet
    store.put_settings(Settings(api_key="x"))
    assert state() == {"can_agents": True, "run_mode": "quick"}                 # quick is the default
    assert api.get("/api/settings").json()["run_mode"] == "quick"
    assert api.put("/api/settings", json={"run_mode": "agents"}).json()["run_mode"] == "agents"
    assert state() == {"can_agents": True, "run_mode": "agents"}
    assert api.put("/api/settings", json={"run_mode": "turbo"}).json()["run_mode"] == "agents"     # unknown values are ignored
    for local in ({"score_provider": "local"}, {"draft_provider": "local"}):
        store.put_settings(Settings(api_key="x", local_model="qwen3:14b", **local))
        assert state() == {"can_agents": False, "run_mode": "quick"}            # any local step: the quick pipeline


def test_run_endpoint_picks_the_mode(monkeypatch, api, store):
    started, quick = [], []
    monkeypatch.setattr(orchestrator, "start", lambda st, kind="full", job_id=None, do_scan=True: started.append((kind, job_id, do_scan)) or 9)
    monkeypatch.setattr(pipeline, "run_in_background", lambda st, **kw: quick.append(kw) or True)
    store.put_settings(Settings(api_key="x", run_mode="agents"))
    post = lambda **body: {k: v for k, v in api.post("/api/run", json=body).json().items() if k != "progress"}
    assert post() == {"started": True, "mode": "agents", "run_id": 9}
    assert post(scan=False, draft=False) == {"started": True, "mode": "agents", "run_id": 9}
    assert post(mode="quick") == {"started": True, "mode": "quick", "run_id": None}
    assert post(score=False) == {"started": True, "mode": "quick", "run_id": None}          # a bare scan needs no model
    assert post(mode="quick", draft=False)["mode"] == "quick"
    store.put_settings(Settings(api_key="x"))                                   # the default is quick
    assert post()["mode"] == "quick" and post(mode="agents")["mode"] == "agents"
    store.put_settings(Settings(api_key="x", score_provider="local", local_model="m"))
    assert post(mode="agents")["mode"] == "quick"                               # local models never run agents
    assert started == [("full", None, True), ("scan", None, False), ("full", None, True)]
    assert quick == [{"do_scan": True, "do_score": True}, {"do_scan": True, "do_score": False},
                     {"do_scan": True, "do_score": True, "do_draft": False}, {"do_scan": True, "do_score": True},
                     {"do_scan": True, "do_score": True}]
    assert api.post("/api/run", json={"mode": "fast"}).status_code == 422


def test_a_run_over_the_api_can_be_followed_by_polling(monkeypatch, api, store, profile):
    setup(monkeypatch, store, profile, Team(scores={"Acme": 90, "Beta": 60, "Gamma": 60}))
    assert api.get("/api/runs/latest").json()["status"] == "none"
    r = api.post("/api/run", json={}).json()
    assert r["started"] is True and r["mode"] == "agents" and r["run_id"] == 1
    assert api.post("/api/run", json={}).json()["started"] is False             # one run at a time
    _wait(lambda: api.get("/api/runs/latest").json()["status"] == "done")
    view = api.get("/api/runs/latest").json()
    assert (view["id"], view["mode"], view["kind"], view["error"], view["capped"]) == (1, "agents", "full", "", "")
    assert [a["agent"] for a in view["agents"]] == ["lead", "scout", "matcher", "applier", "tracker"]
    assert all(a["status"] == "done" and a["cost"] > 0 and a["running"] == 0 for a in view["agents"])
    assert view["agents"][2]["started"] == 3 and view["cost"] == pytest.approx(sum(a["cost"] for a in view["agents"]), abs=1e-3)
    assert view["report"]["auto_drafted"][0]["company"] == "Acme" and view["summary"]["drafted"] == 1
    assert api.get("/api/runs/1").json() == view and api.get("/api/runs/99").status_code == 404
    page = api.get("/api/runs/1/events").json()
    assert page["run_id"] == 1 and page["running"] is False and page["last"] == page["events"][-1]["seq"] == len(page["events"])
    assert set(page["events"][0]) == {"id", "run_id", "seq", "ts", "agent", "job_id", "type", "summary", "cost"}
    rest = api.get("/api/runs/1/events", params={"after": page["last"] - 2}).json()
    assert [e["seq"] for e in rest["events"]] == [page["last"] - 1, page["last"]]
    assert api.get("/api/runs/1/events", params={"after": page["last"]}).json() == {"run_id": 1, "events": [], "last": page["last"], "running": False}
    assert api.get("/api/runs/99/events").status_code == 404
    state = api.get("/api/state").json()
    assert state["last_run"]["summary"]["drafted"] == 1 and state["progress"]["running"] is False
    acme = view["report"]["auto_drafted"][0]["job_id"]
    mine = api.get(f"/api/jobs/{acme}/events").json()
    assert {e["agent"] for e in mine["events"]} == {"matcher", "applier"} and mine["last"] == mine["events"][-1]["id"]
    assert api.get("/api/jobs/nope/events").status_code == 404


def test_draft_button_uses_the_applier_in_agents_mode(monkeypatch, api, store, profile, draft_queue):
    team = setup(monkeypatch, store, profile, scan=False)
    job = api.post("/api/jobs/j0/draft").json()
    assert job["status"] == "drafted" and job["package"]["questions_source"] == "generic"
    assert {agent_of(b) for b in team.sent} == {"applier"} and store.last_run() is None        # no run row: the cap window is untouched
    events = api.get("/api/jobs/j0/events").json()["events"]
    assert {e["run_id"] for e in events} == {0} and events[-1]["type"] == "agent_finish"
    assert events[-1]["summary"] == "Package ready for Acme — Software Engineer Intern. For you: Create a Workday account."
    assert {r["kind"] for r in store._q("SELECT kind FROM usage WHERE job_id='j0'")} == {"agent:applier"}
    assert api.post("/api/jobs/j1/draft?background=true").json()["status"] == "drafting"
    _wait(lambda: store.job("j1")["status"] == "drafted")
    # Quick mode: the fixed pipeline, as before.
    store.put_settings(Settings(api_key="x", run_mode="quick"))
    used = []
    monkeypatch.setattr(pipeline, "draft", lambda st, jid: used.append(jid) or st.job(jid))
    api.post("/api/jobs/j2/draft")
    assert used == ["j2"] and len({agent_of(b) for b in team.sent}) == 1


def test_a_refused_draft_explains_itself_without_quoting_the_agent(monkeypatch, api, store, profile):
    def applier(body):
        if called(body):
            return reply(tool_use("finish", {"status": "blocked", "reason": "SECRET posting detail", "handoff": [], "notes": ""}))
    setup(monkeypatch, store, profile, Team(play={"applier": applier}), scan=False)
    r = api.post("/api/jobs/j0/draft")
    assert r.status_code == 400 and "could not draft this role honestly" in r.json()["detail"] and "SECRET" not in r.text
    assert store.job("j0")["status"] == "new" and "SECRET" in store.job_events("j0")[-1]["summary"]


def test_latest_run_describes_a_quick_run_too(monkeypatch, api, store, profile):
    from fakes import mock_client
    setup(monkeypatch, store, profile, scan=False)
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(fit(90), []))
    pipeline.run(store, do_scan=False)
    view = api.get("/api/runs/latest").json()
    assert (view["mode"], view["status"], view["agents"], view["report"]) == ("quick", "done", [], None)
    assert view["summary"]["score"]["scored"] == 3
    store.start_run("agents")                                                   # a run the app quit in the middle of
    assert api.get("/api/runs/latest").json()["status"] == "interrupted"


def test_an_agents_run_is_refused_when_the_daily_cap_is_already_spent(monkeypatch, api, store, profile):
    setup(monkeypatch, store, profile, settings=Settings(api_key="x", run_mode="agents", spend_cap_usd=1.0, spend_cap_set=True))
    store.log_usage(None, "score", "claude-sonnet-5", {"input_tokens": 0, "output_tokens": 0}, 2.0)
    r = api.post("/api/run", json={})
    assert r.status_code == 402 and r.json()["error"] == "spend_cap"
    assert api.get("/api/runs/latest").json()["status"] == "none"              # no empty run was recorded
    assert api.post("/api/run", json={"mode": "quick"}).json()["mode"] == "quick"   # the free scan still runs
    _wait(lambda: api.get("/api/state").json()["progress"]["running"] is False)


def test_the_lead_names_the_role_when_it_starts_an_applier(monkeypatch, api, store, profile):
    setup(monkeypatch, store, profile, Team(scores={"Acme": 90, "Beta": 60, "Gamma": 60}))
    api.post("/api/run", json={})
    _wait(lambda: api.get("/api/runs/latest").json()["status"] == "done")
    lines = [e["summary"] for e in api.get("/api/runs/1/events").json()["events"] if e["agent"] == "lead" and e["type"] == "tool_call"]
    assert "Starting the Applier on Acme — Software Engineer Intern" in lines
