"""A scripted model that plays the lead and its four agents, for tests of a whole agents run."""
import json

from fakes import fit, reply, results, scripted_client, text, tool_use
from jobhunt import llm, pipeline
from jobhunt.models import Preferences, Settings, Source

LONG = "Build Go and SQL services for the billing team. " * 8
RESUME = {"headline": "", "skills": [{"name": "Languages", "items": ["Go"]}], "notes": ["Did not claim Kafka."],
          "entries": [{"entry_id": "e1", "heading": "", "bullets": ["Cut latency 40% with a cache"], "source_bullet_ids": ["b1"]}]}
ANSWERS = {"answers": [{"question": "Why are you interested in this company?", "answer": "I like billing systems.", "source": "drafted"}],
           "gaps": ["Earliest start date?"]}
TINY = {"input_tokens": 100, "output_tokens": 10}


def agent_of(body) -> str:
    head = body["system"][0]["text"][:60]
    return next(n for n in ("lead", "Scout", "Matcher", "Applier", "Tracker") if f"You are the {n}" in head).lower()


def called(body) -> list[str]:
    return [b["name"] for m in body["messages"] if m["role"] == "assistant" for b in m["content"] if b["type"] == "tool_use"]


def last(body) -> dict:
    """The first successful tool result in the latest message, parsed."""
    good = [r for r in results(body) if not r.get("is_error")]
    return json.loads(good[0]["content"]) if good else {}


class Team:
    """A scripted model that plays all five agents sensibly; `play` overrides one agent's turns."""

    def __init__(self, scores=None, gates=None, play=None, usage=None):
        self.scores, self.gates, self.play, self.usage = scores or {}, gates or {}, play or {}, usage or {}
        self.sent = []
        self.client = scripted_client(self._respond, self.sent)

    def _respond(self, body):
        who = agent_of(body)
        turn = (self.play[who](body) if who in self.play else None) or getattr(self, who)(body)
        return {**turn, "usage": turn.get("usage") or self.usage.get(who) or TINY}

    def of(self, who):
        return [b for b in self.sent if agent_of(b) == who]

    def lead(self, body):
        done, task = called(body), body["messages"][0]["content"]
        if not done:
            if "The role to draft has id" in task:
                return reply(tool_use("run_applier", {"job_id": task.split("has id ")[1].split(".")[0]}))
            return reply(tool_use("run_scout" if "Scan: yes" in task else "get_queue"))
        if done[-1] in ("run_scout", "get_queue") and last(body).get("to_score"):
            return reply(text("Scoring what is new."), tool_use("run_matcher", {"job_ids": [j["id"] for j in last(body)["to_score"]]}))
        if done[-1] == "run_matcher" and last(body).get("to_draft"):
            return reply(*[tool_use("run_applier", {"job_id": j["id"]}) for j in last(body)["to_draft"]])
        if done[-1] != "run_tracker" and "finish" not in done:
            return reply(tool_use("run_tracker"))
        return reply(tool_use("finish", {"summary": "The run is done."}))

    def scout(self, body):
        done = called(body)
        if not done:
            return reply(tool_use("list_sources"))
        if done[-1] == "list_sources":
            return reply(*[tool_use("poll_source", {"source_id": s["id"]}) for s in last(body)["sources"] if s["enabled"]])
        return reply(tool_use("finish", {"summary": "Polled everything.", "suggested_sources": [], "problems": []}))

    def matcher(self, body):
        if not called(body):
            return reply(tool_use("get_job"))
        company = last(body)["company"]
        gate = self.gates.get(company, "")
        return reply(tool_use("submit_score", {**fit(self.scores.get(company, 80), bool(gate)), "gate": gate}))

    def applier(self, body):
        done = called(body)
        if not done:
            return reply(tool_use("get_job"), tool_use("check_duplicates"), tool_use("get_application_questions"), tool_use("get_learned_answers"))
        if "save_resume" not in done:
            return reply(tool_use("save_resume", RESUME))
        if "save_answers" not in done:
            return reply(tool_use("save_answers", ANSWERS))
        return reply(tool_use("finish", {"status": "drafted", "reason": "", "handoff": ["Create a Workday account."], "notes": "Good fit."}))

    def tracker(self, body):
        if not called(body):
            return reply(tool_use("get_run_stats"), tool_use("get_board"), tool_use("get_application_patterns"))
        return reply(tool_use("write_report", {"patterns": ["Most roles came from one listing."], "action_needed": ["Review the Acme package."]}))


def setup(monkeypatch, store, profile, team=None, companies=("Acme", "Beta", "Gamma"), auto_draft=True, settings=None, scan=True):
    team = team or Team()
    monkeypatch.setattr(llm, "usage_hook", store.log_usage)
    monkeypatch.setattr(llm, "spent_hook", store.spent_in_window)
    monkeypatch.setattr(llm, "_client", lambda s: team.client)
    store.put_doc("profile", profile)
    store.put_settings(settings or Settings(api_key="x", run_mode="agents"))
    store.put_doc("preferences", Preferences(auto_draft=auto_draft, sources=[Source(id="s1", kind="listing_repo", repo="x/y")]))
    rows = [{"company": c, "title": "Software Engineer Intern", "location": "Remote, US", "url": "", "age_days": 1,
             "source_kind": "listing_repo", "description": LONG} for c in companies]
    if scan:
        monkeypatch.setattr(pipeline, "fetch_source", lambda src: rows)
    else:
        for i, c in enumerate(companies):
            store.insert_job({"id": f"j{i}", "company": c, "title": "Software Engineer Intern"})
            store.update_job(f"j{i}", description=LONG)
    return team


def by_company(store):
    return {j["company"]: j for j in store.jobs()}
