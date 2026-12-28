"""An agents run end to end against a scripted model: the lead's team, the limits it cannot talk its way past,
the spend cap, the trace and the daily report."""
import json
import time

import pytest

from agent_team import ANSWERS, Team, agent_of, by_company, called, last, setup
from fakes import fit, reply, results, text, tool_use
from jobhunt import llm, pipeline
from jobhunt.agents import orchestrator, tools
from jobhunt.models import Settings


# --- a full run ----------------------------------------------------------------------------------

def test_full_run_scouts_scores_drafts_and_reports(monkeypatch, store, profile, caplog):
    import logging
    caplog.set_level(logging.DEBUG, logger="jobhunt")
    team = setup(monkeypatch, store, profile, Team(scores={"Acme": 90, "Beta": 60}, gates={"Gamma": "Requires US citizenship"}))
    summary = orchestrator.run_agents(store, "full")
    jobs = by_company(store)
    assert {c: j["status"] for c, j in jobs.items()} == {"Acme": "drafted", "Beta": "review", "Gamma": "ineligible"}
    assert jobs["Acme"]["package"]["pages"] == 1 and jobs["Acme"]["package"]["answers"]["gaps"] == ["Earliest start date?"]
    # The run row keeps the quick pipeline's keys, so the existing UI reads both.
    assert summary["scan"]["scanned"] == 3 and summary["scan"]["new"] == 3
    assert summary["score"] == {"scored": 3, "review": 2, "ineligible": 1, "failed": 0, "capped": 0}
    assert summary["drafted"] == 1 and "capped" not in summary and "error" not in summary and summary["cost"] > 0
    run = store.last_run()
    assert run["mode"] == "agents" and run["finished"] and run["summary"] == summary
    assert not pipeline.progress.running and pipeline.progress.summary["drafted"] == 1
    # Every agent's spend is recorded under its own name, and a role's agents under that role.
    kinds = {r["kind"] for r in store._q("SELECT kind FROM usage")}
    assert kinds == {"agent:lead", "agent:scout", "agent:matcher", "agent:applier", "agent:tracker"}
    assert store.job_cost(jobs["Acme"]["id"])["by_kind"].keys() == {"agent:matcher", "agent:applier"}
    # The lead saw summaries, never a transcript: no posting text and no resume text in its conversation.
    lead_saw = json.dumps([b["messages"] for b in team.of("lead")])
    assert "billing team" not in lead_saw and "Cut latency" not in lead_saw
    # The log file gets ids, counts, model names and error types: no company, posting, resume or answer text.
    logged = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("jobhunt"))
    assert "run 1 finished" in logged and "agent matcher finished" in logged
    for private in ("Acme", "Beta", "Gamma", "billing", "Cut latency", "Workday", "citizenship", "Alex", "I like"):
        assert private not in logged, private


def test_daily_report_has_the_recruit_shape(monkeypatch, store, profile):
    setup(monkeypatch, store, profile, Team(scores={"Acme": 90, "Beta": 60}, gates={"Gamma": "Requires US citizenship"}))
    report = orchestrator.run_agents(store, "full")["report"]
    ids = {j["company"]: j["id"] for j in store.jobs()}
    assert set(report) == {"date", "mode", "scanned", "passed_filters", "new", "scored", "auto_drafted", "review_manually",
                           "ineligible", "below_review_line", "not_drafted", "handoffs", "suggested_sources", "source_errors",
                           "failed_to_score", "errors", "capped", "patterns", "action_needed", "summary"}
    assert (report["scanned"], report["passed_filters"], report["new"], report["scored"]) == (3, 3, 3, 3)
    assert report["auto_drafted"] == [{"job_id": ids["Acme"], "company": "Acme", "role": "Software Engineer Intern", "score": 90}]
    assert report["review_manually"] == [{"job_id": ids["Beta"], "company": "Beta", "role": "Software Engineer Intern", "score": 60}]
    assert report["ineligible"] == [{"job_id": ids["Gamma"], "company": "Gamma", "role": "Software Engineer Intern",
                                     "gate": "Requires US citizenship"}]
    assert report["handoffs"] == [{"job_id": ids["Acme"], "company": "Acme", "role": "Software Engineer Intern",
                                   "items": ["Create a Workday account."]}]
    assert report["patterns"] == ["Most roles came from one listing."] and report["action_needed"] == ["Review the Acme package."]
    assert report["mode"] == "full" and report["capped"] == "" and report["summary"] == "The run is done."
    assert report["date"] == time.strftime("%Y-%m-%d")
    assert store.get_doc("patterns", tools.PatternsNote).lines == ["Most roles came from one listing."]


def test_events_are_written_in_order(monkeypatch, store, profile):
    setup(monkeypatch, store, profile, Team(scores={"Acme": 90}))
    orchestrator.run_agents(store, "full")
    run_id = store.last_run()["id"]
    events = store.events(run_id)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert all(a["ts"] <= b["ts"] for a, b in zip(events, events[1:]))
    assert (events[0]["agent"], events[0]["type"]) == ("lead", "agent_start")
    assert (events[-1]["agent"], events[-1]["type"], events[-1]["summary"]) == ("lead", "agent_finish", "Run finished")
    assert {e["type"] for e in events} == {"agent_start", "tool_call", "tool_result", "note", "agent_finish"}
    counts = store.agent_counts(run_id)
    assert {a: (c["agent_start"], c["agent_finish"]) for a, c in counts.items()} == {
        "lead": (1, 1), "scout": (1, 1), "matcher": (3, 3), "applier": (3, 3), "tracker": (1, 1)}
    order = [e["agent"] for e in events if e["type"] == "agent_start"]
    assert order[:2] == ["lead", "scout"] and order[-1] == "tracker" and order.index("matcher") < order.index("applier")
    for e in events:
        assert (e["job_id"] is not None) == (e["agent"] in ("matcher", "applier")) and len(e["summary"]) <= 300
    acme = [e for e in events if e["agent"] == "matcher" and "Acme" in e["summary"]][0]
    mine = [e for e in events if e["job_id"] == acme["job_id"] and e["agent"] == "matcher"]
    assert [e["type"] for e in mine] == ["agent_start", "tool_call", "tool_result", "agent_finish"]
    assert [e["cost"] for e in mine] == sorted(e["cost"] for e in mine) and mine[-1]["cost"] > 0
    assert store.events(run_id, after=events[-2]["seq"]) == [events[-1]] and store.events(run_id, after=events[-1]["seq"]) == []
    assert [e["id"] for e in store.job_events(acme["job_id"])] == sorted(e["id"] for e in events if e["job_id"] == acme["job_id"])


def test_role_agents_share_one_cached_prefix(monkeypatch, store, profile):
    team = setup(monkeypatch, store, profile, Team(scores={"Acme": 90}))
    orchestrator.run_agents(store, "full")
    for who in ("matcher", "applier"):
        sent = team.of(who)
        prefixes = {json.dumps([b["tools"], b["system"]], sort_keys=True) for b in sent}
        assert len(prefixes) == 1 and len({b["messages"][0]["content"] for b in sent}) == 1    # same bytes for every role
        system = sent[0]["system"]
        assert "<candidate>" in system[-1]["text"] and system[-1]["cache_control"] == {"type": "ephemeral"}
        assert [b.get("cache_control") for b in system[:-1]] == [None]
    assert all(b["tool_choice"] == {"type": "auto"} for b in team.sent)
    assert {agent_of(b) for b in team.sent if "cache_control" in b} == {"applier"}  # only the long agent caches its turns
    assert all(len(b["system"]) == 1 for who in ("lead", "scout", "tracker") for b in team.of(who))


# --- limits live in code -------------------------------------------------------------------------

def _pushy_lead(body):
    """A lead that tries to draft every role it scored, whatever the tools said."""
    done = called(body)
    if done and done[-1] == "run_matcher":
        ids = [r["id"] for r in last(body)["scored"]]
        return reply(*[tool_use("run_applier", {"job_id": i}) for i in ids], tool_use("run_matcher", {"job_ids": ids + ["nope"]}))
    return None


def _errors(team, name="run_applier"):
    body = next(b for b in team.of("lead") if called(b)[-1:] == ["run_matcher"] and called(b).count(name) >= 1 and results(b))
    return [r["content"] for r in results(body) if r.get("is_error")]


def test_auto_draft_off_means_no_packages_whatever_the_lead_asks(monkeypatch, store, profile):
    team = setup(monkeypatch, store, profile, Team(scores={"Acme": 95}, play={"lead": _pushy_lead}), auto_draft=False)
    summary = orchestrator.run_agents(store, "full")
    assert summary["drafted"] == 0 and team.of("applier") == []
    assert {j["status"] for j in store.jobs()} == {"review"}
    refused = _errors(team)
    assert len(refused) == 3 and all("Auto-draft is switched off" in r for r in refused)
    again = json.loads([r for r in results(next(b for b in team.of("lead") if results(b) and called(b)[-1] == "run_matcher"
                                                 and called(b).count("run_matcher") == 2)) if not r.get("is_error")][0]["content"])
    assert again["scored"] == [] and {r["why"] for r in again["refused"]} == {"already handled in this run", "not waiting to be scored"}


def test_only_roles_over_the_threshold_are_drafted(monkeypatch, store, profile):
    team = setup(monkeypatch, store, profile, Team(scores={"Acme": 95, "Beta": 60}, gates={"Gamma": "Needs a clearance"},
                                                   play={"lead": _pushy_lead}))
    summary = orchestrator.run_agents(store, "full")
    assert summary["drafted"] == 1 and {c: j["status"] for c, j in by_company(store).items()} == {
        "Acme": "drafted", "Beta": "review", "Gamma": "ineligible"}
    assert len(_errors(team)) == 2 and all("70 or higher" in r for r in _errors(team))


def test_a_role_below_the_review_line_is_counted_once(monkeypatch, store, profile):
    from fakes import mock_client
    setup(monkeypatch, store, profile, Team(scores={"Acme": 30, "Beta": 30, "Gamma": 90}), auto_draft=False)
    summary = orchestrator.run_agents(store, "full")
    assert summary["score"] == {"scored": 3, "review": 1, "ineligible": 0, "failed": 0, "capped": 0}
    assert summary["report"]["below_review_line"] == 2
    for j in store.jobs():
        store.update_job(j["id"], status="new", score=None)
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(fit(30), []))
    assert pipeline.score_new(store) == {"scored": 3, "review": 0, "ineligible": 0, "failed": 0, "capped": 0}   # quick mode too


def test_scan_mode_never_drafts(monkeypatch, store, profile):
    team = setup(monkeypatch, store, profile, Team(scores={"Acme": 95}, play={"lead": _pushy_lead}))
    summary = orchestrator.run_agents(store, "scan")
    assert "drafted" not in summary and team.of("applier") == [] and summary["score"]["scored"] == 3
    assert all("scan run" in r for r in _errors(team)) and summary["report"]["mode"] == "scan"


def test_score_limit_and_attempts_limit_hold(monkeypatch, store, profile):
    team = setup(monkeypatch, store, profile, companies=[f"Co{i}" for i in range(6)], scan=False)
    store.update_job("j5", score_attempts=pipeline.MAX_SCORE_ATTEMPTS)          # gave up on this one already
    monkeypatch.setattr(orchestrator, "SCORE_LIMIT", 3)
    summary = orchestrator.run_agents(store, "full", do_scan=False)
    assert "scan" not in summary and summary["score"]["scored"] == 3 and len(team.of("scout")) == 0
    assert len(store.jobs(["new"])) == 3 and store.job("j5")["status"] == "new"


def test_apply_mode_drafts_the_one_role(monkeypatch, store, profile):
    team = setup(monkeypatch, store, profile, scan=False, auto_draft=False)
    summary = orchestrator.run_agents(store, "apply", job_id="j1")
    assert summary["kind"] == "apply" and summary["drafted"] == 1 and "score" not in summary and "scan" not in summary
    assert [j["status"] for j in store.jobs()].count("drafted") == 1 and store.job("j1")["status"] == "drafted"
    assert "asked for this package themselves" in team.of("applier")[0]["messages"][0]["content"]
    assert team.of("matcher") == [] and team.of("scout") == []


def test_automatic_drafts_skip_a_position_already_applied_to(monkeypatch, store, profile):
    team = setup(monkeypatch, store, profile, Team(scores={"Acme": 95, "Beta": 40, "Gamma": 40}), scan=False)
    store.insert_job({"id": "old", "company": "Acme Inc.", "title": "Software Engineering Intern"})
    store.update_job("old", status="applied")
    summary = orchestrator.run_agents(store, "full", do_scan=False)
    assert summary["drafted"] == 0 and team.of("applier") == []                 # no model call spent on a duplicate
    assert summary["report"]["not_drafted"][0]["reason"] == "same position as one already applied"


def test_scout_can_only_suggest_boards_it_really_found(monkeypatch, store, profile):
    def scout(body):
        done = called(body)
        if done and done[-1] == "poll_source":
            return reply(tool_use("probe_board", {"job_id": last(body)["new_roles"][0]["id"]}))
        if done and done[-1] == "probe_board":
            return reply(tool_use("finish", {"summary": "Done.", "problems": [], "suggested_sources": [
                {"key": last(body)["key"], "why": "Three roles came from this company."},
                {"key": "greenhouse:made-up", "why": "Trust me."}]}))
    setup(monkeypatch, store, profile, Team(play={"scout": scout}))
    monkeypatch.setattr(tools, "detect_source", lambda url: {"kind": "greenhouse", "board": "acme", "name": "Acme"})
    monkeypatch.setattr(tools, "probe_source", lambda src: 7)
    report = orchestrator.run_agents(store, "scan")["report"]
    assert report["suggested_sources"] == [{"kind": "greenhouse", "name": "Acme", "board": "acme", "repo": "", "url": "",
                                            "open_roles": 7, "company": "Acme", "why": "Three roles came from this company."}]
    assert [s.id for s in store.preferences().sources] == ["s1"]


# --- the spend cap and failures ------------------------------------------------------------------

def test_run_stops_cleanly_at_the_cap_with_no_further_request(monkeypatch, store, profile):
    heavy = {"input_tokens": 100_000, "output_tokens": 0}                       # $0.20 a Matcher turn on Sonnet 5
    team = setup(monkeypatch, store, profile, Team(usage={"matcher": heavy}), companies=[f"Co{i}" for i in range(5)],
                  settings=Settings(api_key="x", spend_cap_usd=1.0, spend_cap_set=True), scan=False)
    monkeypatch.setattr(orchestrator, "WORKERS", 1)                             # one at a time: exact counts
    summary = orchestrator.run_agents(store, "full", do_scan=False)
    # Two roles scored ($0.80), the third stopped between its two turns; nothing was sent after that.
    assert summary["score"] == {"scored": 2, "review": 2, "ineligible": 0, "failed": 0, "capped": 3}
    assert "spend cap" in summary["capped"] and "$1.00 per day" in summary["capped"]
    assert len(team.of("matcher")) == 5 and len(team.of("lead")) == 2 and team.of("tracker") == [] and team.of("applier") == []
    assert len(team.sent) == 7 and store.spent_in_window("day") == pytest.approx(1.0, abs=0.02)
    assert any("spend cap" in e for e in pipeline.progress.errors) and not pipeline.progress.running
    assert len(store.jobs(["new"])) == 3 and all(j["score_attempts"] == 0 for j in store.jobs(["new"]))
    report = summary["report"]
    assert report["capped"] == summary["capped"] and any("spend cap" in a for a in report["action_needed"])
    assert orchestrator.run_view(store)["status"] == "capped"


def test_a_run_started_at_the_cap_sends_nothing(monkeypatch, store, profile):
    team = setup(monkeypatch, store, profile, settings=Settings(api_key="x", spend_cap_usd=1.0, spend_cap_set=True), scan=False)
    store.log_usage(None, "score", "claude-sonnet-5", {"input_tokens": 1, "output_tokens": 1}, 1.25)
    summary = orchestrator.run_agents(store, "full")
    assert team.sent == [] and "spend cap" in summary["capped"] and summary["report"]["scanned"] == 0
    assert store.last_run()["finished"] and not pipeline.progress.running


def test_one_failing_agent_never_crashes_the_run(monkeypatch, store, profile):
    def matcher(body):
        if called(body) and last(body)["company"] == "Beta":
            return reply(text("I can't help with that."), stop="refusal")

    def applier(body):
        if "save_resume" in called(body):
            return reply(tool_use("save_answers", ANSWERS), stop="max_tokens")
    team = setup(monkeypatch, store, profile, Team(scores={"Acme": 90, "Gamma": 90}, play={"matcher": matcher, "applier": applier}))
    summary = orchestrator.run_agents(store, "full")
    jobs = by_company(store)
    assert summary["score"] == {"scored": 2, "review": 2, "ineligible": 0, "failed": 1, "capped": 0} and summary["drafted"] == 0
    assert (jobs["Beta"]["status"], jobs["Beta"]["score_attempts"]) == ("new", 1) and "declined" in jobs["Beta"]["last_error"]
    assert jobs["Acme"]["status"] == "review" and jobs["Acme"]["package"] is None      # a half-built package is never stored
    assert "error" not in summary and len(team.of("tracker")) == 2                      # the run still finished properly
    assert len(summary["report"]["errors"]) == 3 and summary["report"]["failed_to_score"] == 1
    view = orchestrator.run_view(store)
    assert view["status"] == "done" and {a["agent"]: a["failed"] for a in view["agents"]} == {
        "lead": 0, "scout": 0, "matcher": 1, "applier": 2, "tracker": 0}


def test_a_lead_that_fails_still_leaves_a_finished_run(monkeypatch, store, profile):
    team = setup(monkeypatch, store, profile, Team(play={"lead": lambda body: reply(text("No."), stop="refusal")}))
    summary = orchestrator.run_agents(store, "full")
    assert "declined" in summary["error"] and summary["report"]["scanned"] == 0 and len(team.sent) == 1
    assert store.last_run()["finished"] and orchestrator.run_view(store)["status"] == "failed"
    assert not pipeline.progress.running and any("stopped early" in e for e in pipeline.progress.errors)
    team.play.clear()
    assert orchestrator.run_agents(store, "scan")["score"]["scored"] == 3       # the lock was released


def test_only_one_run_at_a_time(monkeypatch, store, profile):
    setup(monkeypatch, store, profile)
    assert pipeline._run_lock.acquire(blocking=False)
    try:
        assert orchestrator.run_agents(store, "full") is None and orchestrator.start(store) is None
        assert store.last_run() is None
    finally:
        pipeline._run_lock.release()


def test_quick_run_without_drafts_leaves_roles_for_review(monkeypatch, store, profile):
    from fakes import mock_client
    setup(monkeypatch, store, profile, scan=False)
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(fit(90), []))
    pipeline.run(store, do_scan=False, do_draft=False)
    summary = store.last_run()["summary"]
    assert summary["score"]["review"] == 3 and "drafted" not in summary and store.last_run()["mode"] == "quick"
    assert {j["status"] for j in store.jobs()} == {"review"}
