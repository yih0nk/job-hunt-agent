"""A run as a team: a lead agent starts the Scout, one Matcher per role, the Appliers and the Tracker.

The lead decides the order; the limits are enforced here, in code: how many roles are scored, which
roles may get a package, the spend cap, and that one failing agent never takes the run down.
"""
from __future__ import annotations

import contextvars
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from .. import llm, pipeline
from ..store import Store
from . import team, tools
from .runtime import Ctx, ToolError, run_agent, where

log = logging.getLogger(__name__)

SCORE_LIMIT = 60     # roles scored in one run, as in the quick pipeline
WORKERS = 4          # Matchers and Appliers working at once
AGENTS = ("lead", "scout", "matcher", "applier", "tracker")
MODES = {"full": "full run (Scout, Matcher, Applier for roles that qualify, Tracker)",
         "scan": "scan run (Scout and Matcher only, then Tracker; no packages)",
         "apply": "one role (Applier on the role below, then Tracker)"}

live_run: Optional[int] = None   # the agents run in progress, if any


def _row(job: dict) -> dict:
    return {"id": job["id"], "company": job["company"][:80], "title": job["title"][:120]}


class Run:
    """One run's shared state, and what the lead's tools do. Every method the lead calls returns (payload, summary)."""

    def __init__(self, store: Store, run_id: int, mode: str = "full", do_scan: bool = True, job_id: Optional[str] = None):
        self.store, self.run_id, self.mode, self.job_id = store, run_id, mode, job_id
        self.do_scan = do_scan and mode != "apply"
        self.profile, self.prefs = store.profile(), store.preferences()
        # Built once so every Matcher and Applier sends a byte-identical, cacheable prefix.
        self.candidate = [llm._profile_block(self.profile, self.prefs)]
        self.pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="agent")
        self.lock = threading.Lock()
        self.scan: Optional[dict] = None
        self.suggested: list[dict] = []
        self.scored: dict[str, dict] = {}
        self.score_counts = {"scored": 0, "review": 0, "ineligible": 0, "failed": 0, "capped": 0}
        self.drafted: list[dict] = []
        self.skipped: list[dict] = []
        self.handoffs: list[dict] = []
        self.errors: list[str] = []
        self.capped = ""
        self.summary_text = ""
        self.tracker = None
        self.tracker_ran = False
        self._matching: set[str] = set()
        self._drafting: set[str] = set()
        self._warm: dict[str, threading.Event] = {}

    # --- plumbing -------------------------------------------------------------------
    def _ctx(self, job_id: Optional[str] = None, state: Optional[dict] = None, warmed=None) -> Ctx:
        return Ctx(self.store, self.store.settings(), self.run_id, job_id=job_id, state=state or {}, run=self, warmed=warmed)

    def _cap(self, e: llm.SpendCapError) -> None:
        self.capped = str(e)

    def _stopped(self) -> dict:
        return {"stopped": "The run is stopped: " + self.capped + " Start no more agents; call finish."}

    def _count(self, *keys: str) -> None:
        with self.lock:
            for k in keys:
                if k in self.score_counts:
                    self.score_counts[k] += 1

    def _fail(self, who: str, e: Exception) -> None:
        with self.lock:
            self.errors.append(f"{who}: {e}")
        pipeline.progress.errors.append(f"{who}: {e}")

    def _gate(self, kind: str) -> Optional[threading.Event]:
        """The first agent of a kind runs alone until its first reply, so the rest read its cached prefix."""
        with self.lock:
            ev = self._warm.get(kind)
            if ev is None:
                ev = self._warm[kind] = threading.Event()
                return ev
        ev.wait(timeout=120)
        return None

    @staticmethod
    def _stage(stage: str, message: str, total: int = 0) -> None:
        p = pipeline.progress
        p.stage, p.message, p.total, p.done = stage, message, total, 0

    # --- what the lead can start ------------------------------------------------------
    def scout(self) -> tuple[Any, str]:
        if not self.do_scan:
            raise ToolError("This run does not scan. Call get_queue to see what is waiting.")
        if self.scan is not None:
            raise ToolError("The Scout already ran in this run.")
        self._stage("scan", "The Scout is polling your sources")
        ctx = self._ctx(state=tools.scout_state(self.store))
        self.scan = ctx.state["counts"]          # the live totals, so a Scout that fails part-way still counts
        if self.capped:
            return self._stopped(), "Stopped at the spend cap"
        failed = ""
        try:
            report = run_agent(team.scout(ctx.settings), ctx, "Poll every source that is switched on and report what is new.")
        except llm.SpendCapError as e:
            self._cap(e)
            return self._stopped(), "Stopped at the spend cap"
        except Exception as e:
            self._crash("Scout", e)
            report, failed = None, "The Scout stopped early; what it found before that is kept."
        probes = ctx.state["probes"]
        if report:
            self.suggested = [{**probes[s.key], "why": s.why[:200]} for s in report.suggested_sources if s.key in probes]
        c = self.scan
        return ({"scanned": c["scanned"], "passed_filters": c["scanned"] - sum(c["dropped"].values()), "new": c["new"],
                 "already_tracked": c["already_tracked"], "sources_failed": len(c["source_errors"]),
                 "suggested_sources": [s["name"] for s in self.suggested], "note": failed or (report.summary[:400] if report else ""),
                 "to_score": self._to_score()},
                f"Scout: {c['scanned']} scanned, {c['new']} new")

    def queue(self) -> tuple[Any, str]:
        prefs = self.store.preferences()
        to_score, to_draft = self._to_score(), self._to_draft()
        return ({"to_score": to_score, "to_draft": to_draft, "auto_draft": self.mode == "full" and prefs.auto_draft,
                 "auto_draft_score": prefs.thresholds.auto_draft, "stopped": self.capped},
                f"{len(to_score)} to score, {len(to_draft)} to draft")

    def _to_score(self) -> list[dict]:
        if self.mode == "apply":
            return []
        left = max(0, SCORE_LIMIT - len(self._matching))
        waiting = self.store.scorable(pipeline.MAX_SCORE_ATTEMPTS, SCORE_LIMIT)
        return [_row(j) for j in waiting if j["id"] not in self._matching][:left]

    def _to_draft(self) -> list[dict]:
        if self.mode == "apply":
            job = self.store.job(self.job_id)
            return [_row(job)] if job and job["id"] not in self._drafting else []
        prefs = self.store.preferences()
        if self.mode != "full" or not prefs.auto_draft:
            return []
        return [{**_row(j), "score": j["score"]} for j in self.store.jobs(["review"])
                if (j["score"] or 0) >= prefs.thresholds.auto_draft and j["id"] not in self._drafting]

    def match(self, job_ids: list[str]) -> tuple[Any, str]:
        if self.mode == "apply":
            raise ToolError("This run drafts one role and scores nothing.")
        waiting = {j["id"]: j for j in self.store.scorable(pipeline.MAX_SCORE_ATTEMPTS, SCORE_LIMIT)}
        take, refused = [], []
        with self.lock:
            for jid in dict.fromkeys(job_ids):
                if jid in self._matching:
                    refused.append({"id": jid, "why": "already handled in this run"})
                elif jid not in waiting:
                    refused.append({"id": jid, "why": "not waiting to be scored"})
                elif len(self._matching) >= SCORE_LIMIT:
                    refused.append({"id": jid, "why": f"this run's limit of {SCORE_LIMIT} roles is reached"})
                else:
                    self._matching.add(jid)
                    take.append(waiting[jid])
        self._stage("score", "The Matcher is scoring new roles", len(take))
        futures = [self.pool.submit(contextvars.copy_context().run, self._match_one, j) for j in take]
        results = [f.result() for f in futures]
        scored = [r for r in results if "score" in r]
        ok = lambda status: sum(r["status"] == status for r in scored)
        return ({"scored": scored, "failed": [r for r in results if "failed" in r], "refused": refused[:20],
                 "stopped": self.capped, "to_draft": self._to_draft()},
                f"Matcher: {len(scored)} scored ({ok('review')} worth reviewing, {ok('ineligible')} ineligible)")

    def _match_one(self, job: dict) -> dict:
        """One Matcher on one role, with the quick pipeline's rules for what a failure costs the role."""
        store, who = self.store, job["company"]
        pipeline.progress.message = f"Scoring {job['company']} — {job['title']}"
        warmed = self._gate("matcher")
        try:
            if self.capped:
                self._count("capped")
                return {"id": job["id"], "stopped": "spend cap"}
            ctx = self._ctx(job["id"], {"profile": self.profile}, warmed)
            llm.check_spend(ctx.settings)        # at the cap: skip before fetching anything
            run_agent(team.matcher(ctx.settings), ctx, "Score the role you were given.", self.candidate)
            j = store.job(job["id"])
            row = {**_row(j), "score": j["score"], "status": j["status"], "gate": (j["score_detail"] or {}).get("gate", "")}
            with self.lock:
                self.scored[j["id"]] = row
            self._count("scored", *([j["status"]] if j["status"] != "scored" else []))
            return row
        except llm.SpendCapError as e:           # stays 'new'; scored on a later run
            self._cap(e)
            self._count("capped")
            return {"id": job["id"], "stopped": "spend cap"}
        except llm.BadOutputError as e:          # billed, and likely to fail the same way again
            self._count("failed")
            self._fail(who, e)
            log.warning("scoring job %s failed: %s", job["id"], type(e).__name__)
            pipeline._note_failed_score(store, job, e)
        except llm.LLMError as e:                # setup or network trouble: free, so it may retry
            self._count("failed")
            self._fail(who, e)
            log.warning("scoring job %s failed: %s", job["id"], type(e).__name__)
        except Exception as e:
            self._count("failed")
            self._fail(who, RuntimeError(f"stopped unexpectedly ({type(e).__name__})"))
            log.warning("scoring job %s crashed: %s at %s", job["id"], type(e).__name__, where(e))
            pipeline._note_failed_score(store, job, e)
        finally:
            if warmed is not None:
                warmed.set()
            pipeline.progress.done += 1
        return {"id": job["id"], "failed": True}

    def apply(self, job_id: str) -> tuple[Any, str]:
        job = self.store.job(job_id)
        if not job:
            raise ToolError("There is no role with that id.")
        prefs = self.store.preferences()
        if self.mode == "scan":
            raise ToolError("This is a scan run: no packages are drafted.")
        if self.mode == "apply":
            if job_id != self.job_id:
                raise ToolError("This run drafts one role only, the one you were given.")
        elif not prefs.auto_draft:
            raise ToolError("Auto-draft is switched off in Preferences, so roles wait for the user. Do not draft them.")
        elif job["status"] != "review" or (job["score"] or 0) < prefs.thresholds.auto_draft:
            raise ToolError(f"Only roles scored {prefs.thresholds.auto_draft} or higher and waiting for review get a package.")
        with self.lock:
            if job_id in self._drafting:
                raise ToolError("The Applier already worked on that role in this run.")
            self._drafting.add(job_id)
        self._stage("draft", f"Drafting {job['company']} — {job['title']}")
        out = self.pool.submit(contextvars.copy_context().run, self._apply_one, job).result()
        return out, (f"Applier: package ready for {job['company']}" if out.get("status") == "drafted"
                     else f"Applier: no package for {job['company']}")

    def _apply_one(self, job: dict) -> dict:
        who = f"Draft {job['company']}"
        warmed = self._gate("applier")
        try:
            if self.capped:
                return {"id": job["id"], **self._stopped()}
            if self.mode != "apply":             # an automatic draft never repeats something already drafted or applied to
                same = tools.duplicates(self.store, job)
                if same:
                    row = {**_row(job), "status": "skipped", "reason": f"same position as one already {same[0]['status']}"}
                    with self.lock:
                        self.skipped.append(row)
                    return row
            report, ctx = _applier(self.store, job, self.run_id, requested=self.mode == "apply", run=self,
                                   warmed=warmed, context=self.candidate)
            j = self.store.job(job["id"])
            row = {**_row(j), "status": report.status, "reason": report.reason[:200], "handoff": [h[:200] for h in report.handoff[:5]]}
            if ctx.state.get("committed"):
                pkg = j["package"]
                row.update(status="drafted", pages=pkg["pages"], changed_by_check=len(pkg["tailored"].get("warnings", [])),
                           questions_for_candidate=len(pkg["answers"].get("gaps", [])))
                with self.lock:
                    self.drafted.append({"job_id": j["id"], "company": j["company"], "role": j["title"], "score": j["score"]})
                    if row["handoff"]:
                        self.handoffs.append({"job_id": j["id"], "company": j["company"], "role": j["title"], "items": row["handoff"]})
            else:
                with self.lock:
                    self.skipped.append(row)
            return row
        except llm.SpendCapError as e:
            self._cap(e)
            return {"id": job["id"], **self._stopped()}
        except Exception as e:
            self._crash(who, e)
            return {"id": job["id"], "failed": True}
        finally:
            if warmed is not None:
                warmed.set()

    def track(self) -> tuple[Any, str]:
        if self.tracker_ran:
            raise ToolError("The Tracker already ran in this run.")
        self.tracker_ran = True
        self._stage("report", "The Tracker is writing the daily report")
        if self.capped:
            return self._stopped(), "Stopped at the spend cap"
        try:
            ctx = self._ctx()
            self.tracker = run_agent(team.tracker(ctx.settings), ctx, "Write the daily report for this run.")
        except llm.SpendCapError as e:
            self._cap(e)
            return self._stopped(), "Stopped at the spend cap"
        except Exception as e:
            self._crash("Tracker", e)
            return {"failed": True, "note": "The report will carry the run's numbers without a patterns note."}, "Tracker failed"
        return ({"patterns": self.tracker.patterns[:5], "action_needed": self.tracker.action_needed[:8]},
                "Tracker: daily report written")

    def _crash(self, who: str, e: Exception) -> None:
        """Record an agent that failed; the run carries on."""
        expected = isinstance(e, llm.LLMError)
        self._fail(who, e if expected else RuntimeError(f"stopped unexpectedly ({type(e).__name__})"))
        log.warning("%s agent failed: %s at %s", who.split()[0].lower(), type(e).__name__, where(e))

    # --- the record -------------------------------------------------------------------
    def stats(self) -> dict:
        """This run in numbers and lists: everything in the daily report that code can know."""
        scan = self.scan or {}
        scanned = scan.get("scanned", 0)
        done = {d["job_id"] for d in self.drafted}
        rows = sorted(self.scored.values(), key=lambda r: -(r["score"] or 0))
        role = lambda r: {"job_id": r["id"], "company": r["company"], "role": r["title"], "score": r["score"]}
        return {
            "date": time.strftime("%Y-%m-%d"),
            "mode": self.mode,
            "scanned": scanned,
            "passed_filters": scanned - sum((scan.get("dropped") or {}).values()),
            "new": scan.get("new", 0),
            "scored": self.score_counts["scored"],
            "auto_drafted": list(self.drafted),
            "review_manually": [role(r) for r in rows if r["status"] == "review" and r["id"] not in done],
            "ineligible": [{"job_id": r["id"], "company": r["company"], "role": r["title"], "gate": r["gate"]}
                           for r in rows if r["status"] == "ineligible"],
            "below_review_line": sum(r["status"] == "scored" for r in rows),
            "not_drafted": [{"job_id": r["id"], "company": r["company"], "role": r["title"], "reason": r.get("reason", "")}
                            for r in self.skipped],
            "handoffs": list(self.handoffs),
            "suggested_sources": list(self.suggested),
            "source_errors": len(scan.get("source_errors") or []),
            "failed_to_score": self.score_counts["failed"],
            "errors": self.errors[-20:],
            "capped": self.capped,
        }

    def report(self) -> dict:
        """The daily report: the run's numbers, plus the Tracker's patterns and what the user should do."""
        out = self.stats()
        if self.tracker:
            patterns, actions = self.tracker.patterns[:5], self.tracker.action_needed[:8]
        else:                                    # no Tracker (capped or failed): say the obvious without a model
            patterns, actions = [], []
            if out["auto_drafted"]:
                n = len(out["auto_drafted"])
                actions.append(f"Review and submit {n} drafted package{'s' if n > 1 else ''}.")
            if out["review_manually"]:
                n = len(out["review_manually"])
                actions.append(f"Look over {n} role{'s' if n > 1 else ''} scored for manual review.")
        if self.capped and not any("spend cap" in a.lower() for a in actions):
            actions.append("The run stopped at your spend cap. Raise it under Settings → Spend to keep going.")
        return {**out, "patterns": patterns, "action_needed": actions, "summary": self.summary_text}

    def summary(self) -> dict:
        """The run row's summary, with the quick pipeline's keys so the existing UI reads both."""
        out: dict = {"mode": "agents", "kind": self.mode}
        if self.scan is not None:
            out["scan"] = self.scan
        if self.mode != "apply":
            out["score"] = self.score_counts
        if self.mode != "scan":
            out["drafted"] = len(self.drafted)
        return out

    def brief(self) -> str:
        """The lead's first message: what kind of run this is and its limits."""
        prefs = self.prefs
        lines = [f"Run type: {MODES[self.mode]}."]
        if self.mode == "apply":
            lines.append(f"The role to draft has id {self.job_id}. The candidate asked for this package themselves.")
        else:
            lines.append("Scan: yes, start with the Scout." if self.do_scan else
                         "Scan: no. Do not start the Scout; call get_queue to see what is waiting to be scored.")
            lines.append(f"At most {SCORE_LIMIT} roles are scored in one run.")
            if self.mode == "full" and prefs.auto_draft:
                lines.append(f"Auto-draft is on: a role scored {prefs.thresholds.auto_draft} or higher gets a package.")
            elif self.mode == "full":
                lines.append("Auto-draft is off: no packages in this run. Roles worth a look wait for the candidate.")
        return "\n".join(lines)


def _applier(store: Store, job: dict, run_id: int, requested: bool, run: Any = None, warmed=None,
             context: Optional[list[dict]] = None):
    """Run the Applier on one role. Returns (its report, its context)."""
    settings, profile = store.settings(), (run.profile if run else store.profile())
    if not profile.experience:
        raise llm.LLMError("Your experience bank is empty. Import a resume in Profile first.")
    llm.check_spend(settings)                    # at the cap: stop before fetching anything
    ctx = Ctx(store, settings, run_id, job_id=job["id"], state={**tools.applier_state(store), "profile": profile},
              run=run, warmed=warmed)
    task = ("The candidate asked for this package themselves. Draft it even if it duplicates something already "
            "drafted or applied to, and mention the duplicate in your notes." if requested else
            "This role qualified for a package after scoring. Prepare it, unless it duplicates something already "
            "drafted or applied to.")
    report = run_agent(team.applier(settings), ctx, task,
                       context or [llm._profile_block(profile, store.preferences())])
    return report, ctx


def draft_one(store: Store, job_id: str) -> dict:
    """Draft one role's package with the Applier agent; like pipeline.draft, returns the drafted role."""
    job = store.job(job_id)
    report, ctx = _applier(store, job, 0, requested=True)
    if not ctx.state.get("committed"):     # its reason is in the trace, which never reaches the log file
        why = {"skipped": "it found the same position already drafted or applied to",
               "blocked": "it could not draft this role honestly"}.get(report.status, "it stopped before saving one")
        raise llm.LLMError(f"No package was drafted: {why}. The Applier's notes are under this role's activity.")
    return store.job(job_id)


# --- a run ------------------------------------------------------------------------------

def run_agents(store: Store, mode: str = "full", job_id: Optional[str] = None, do_scan: bool = True,
               run_id: Optional[int] = None) -> Optional[dict]:
    """One multi-agent run: full, scan (no packages) or apply (one role). Returns its summary, or None if a run is already going."""
    global live_run
    progress = pipeline.progress
    if run_id is None:                           # started directly; start() has already taken the lock and made the row
        if not pipeline._run_lock.acquire(blocking=False):
            return None
        run_id = store.start_run("agents")
    try:
        live_run = run_id
        progress.running, progress.errors, progress.summary = True, [], {}
        progress.stage, progress.message, progress.total, progress.done = "plan", "The lead is planning the run", 0, 0
        run, failed = None, ""
        try:
            store.prune_events()
            run = Run(store, run_id, mode, do_scan, job_id)
            settings = store.settings()
            ctx = Ctx(store, settings, run_id, run=run)
            run.summary_text = run_agent(team.lead(settings), ctx, run.brief()).summary[:600]
        except llm.SpendCapError as e:
            if run:
                run._cap(e)
            failed = "" if run else str(e)
        except llm.LLMError as e:
            failed = str(e)
            log.warning("agent run %d: the lead failed: %s", run_id, type(e).__name__)
        except Exception as e:
            failed = f"The run stopped unexpectedly ({type(e).__name__})."
            log.exception("agent run %d crashed", run_id)
        finally:
            if run:
                run.pool.shutdown(wait=True)
        summary = run.summary() if run else {"mode": "agents", "kind": mode}
        if failed:
            summary["error"] = failed
            progress.errors.append(f"The run stopped early: {failed}")
        if run and run.capped:
            summary["capped"] = run.capped
            progress.errors.append(f"Stopped: {run.capped} Unscored roles wait for the next run.")
        if run:
            summary["report"] = run.report()
        progress.summary = summary
        store.finish_run(run_id, summary)
        log.info("run %d finished: %s", run_id, pipeline._numbers(summary))
        return store.run(run_id)["summary"]      # as stored, with the run's cost
    finally:
        live_run = None
        progress.running, progress.stage, progress.message = False, "", ""
        pipeline._run_lock.release()


def start(store: Store, mode: str = "full", job_id: Optional[str] = None, do_scan: bool = True) -> Optional[int]:
    """Start an agents run in the background. Returns its run id, or None if a run is already going."""
    if not pipeline._run_lock.acquire(blocking=False):
        return None
    try:
        run_id = store.start_run("agents")
        pipeline.progress.running = True
        threading.Thread(target=run_agents, args=(store, mode, job_id, do_scan, run_id), daemon=True).start()
    except Exception:
        pipeline.progress.running = False
        pipeline._run_lock.release()
        raise
    return run_id


def run_view(store: Store, run_id: Optional[int] = None) -> Optional[dict]:
    """A run for the UI: status, each agent's status and cost, and the report once it is finished."""
    row = store.run(run_id)
    if row is None:
        return None
    summary = row["summary"] or {}
    latest = store.run()
    going = row["finished"] is None and pipeline.progress.running and latest is not None and latest["id"] == row["id"]
    if going:
        status = "running"
    elif row["finished"] is None:
        status = "interrupted"
    else:
        status = "capped" if summary.get("capped") else "failed" if summary.get("error") else "done"
    counts, costs = store.agent_counts(row["id"]), store.agent_costs(row["started"], row["finished"])
    agents = []
    for name in AGENTS if row["mode"] == "agents" else ():
        c = counts.get(name, {})
        started, done, failed = c.get("agent_start", 0), c.get("agent_finish", 0), c.get("error", 0)
        active = max(0, started - done - failed)
        state = ("idle" if not started else "running" if active and going else "interrupted" if active
                 else "done" if done else "failed")
        agents.append({"agent": name, "status": state, "started": started, "running": active if going else 0,
                       "done": done, "failed": failed, "cost": costs.get(name, 0.0)})
    return {"id": row["id"], "mode": row["mode"], "kind": summary.get("kind", ""), "status": status,
            "started": row["started"], "finished": row["finished"],
            "cost": summary["cost"] if "cost" in summary else round(sum(a["cost"] for a in agents), 4),
            "agents": agents, "report": summary.get("report"), "summary": row["summary"],
            "error": summary.get("error", ""), "capped": summary.get("capped", "")}
