"""Local HTTP API + static UI. Binds to 127.0.0.1 only.

Every /api request must carry the per-launch token that is injected into index.html, so
other websites open in the user's browser cannot drive the app (or spend their API key)
through localhost.
"""
from __future__ import annotations

import logging
import os
import platform
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, Optional

from fastapi import Body, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__, agents, llm, logos, logs, pipeline
from . import jd
from .jd import resolve
from .agents import orchestrator
from .filters import job_id
from .models import AnswerSet, LearnedAnswer, Preferences, Profile, Settings, Source
from . import keystore
from .models import TailoredResume
from .paths import data_dir, resource_dir
from .resume import build_data, render_pdf, render_png
from . import tracker
from .sources import PRESETS, detect_source, probe_source
from .store import STATUSES, DocError, Store, parse_doc

TOKEN = os.environ.get("JOBHUNT_TOKEN") or secrets.token_urlsafe(24)
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
log = logging.getLogger(__name__)

logs.setup()
logs.hide(TOKEN)
store = Store()
pipeline.attach(store)
log.info("job-hunt-agent %s started (database version %d)", __version__, store.schema_version())


def run_due(s: Settings, last_run: Optional[dict], now: float, running: bool) -> bool:
    if s.auto_run_hours <= 0 or llm.missing(s, "score") or running:
        return False
    return not last_run or now - last_run["started"] >= s.auto_run_hours * 3600


def start_run(scan: bool = True, score: bool = True, draft: bool = True, asked: Optional[str] = None,
              job_id: Optional[str] = None) -> dict:
    """Start a run in the mode in effect: the agent team, or the quick pipeline (always, for local models or a bare scan)."""
    mode = agents.mode(store.settings(), asked) if score or job_id else "quick"
    if mode == "agents":
        kind = "apply" if job_id else "full" if draft else "scan"
        run_id = orchestrator.start(store, kind, job_id, do_scan=scan)
        return {"started": run_id is not None, "mode": mode, "run_id": run_id}
    if job_id:
        return {"started": pipeline.queue_draft(store, job_id)["status"] == "drafting", "mode": mode, "run_id": None}
    started = pipeline.run_in_background(store, do_scan=scan, do_score=score, **({} if draft else {"do_draft": False}))
    return {"started": started, "mode": mode, "run_id": None}


def _at_day_cap(s: Settings) -> bool:
    """True when a per-day spend cap is already used up."""
    if s.spend_cap_per != "day":
        return False
    try:
        llm.check_spend(s)
    except llm.SpendCapError:
        return True
    return False


def _scheduler(stop: threading.Event) -> None:
    """Scan + score every `auto_run_hours` while the app is open."""
    while not stop.wait(60):
        try:
            if run_due(store.settings(), store.last_run(), time.time(), pipeline.progress.running):
                # At a daily cap the lead can't start, so a scheduled run falls back to the free scan.
                start_run(asked="quick" if _at_day_cap(store.settings()) else None)
        except Exception:
            log.exception("scheduled run check failed")


@asynccontextmanager
async def lifespan(_app):
    pipeline.recover_interrupted(store)
    stop = threading.Event()
    threading.Thread(target=_scheduler, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="job-hunt-agent", docs_url=None, redoc_url=None, lifespan=lifespan)


def web_dist() -> Path:
    for p in (resource_dir().parent / "web" / "dist", Path(__file__).resolve().parent.parent / "web" / "dist"):
        if p.exists():
            return p
    return Path("web/dist")


@app.middleware("http")
async def guard(request: Request, call_next):
    host = (request.headers.get("host") or "").split(":")[0]
    if host not in ALLOWED_HOSTS:          # blocks DNS-rebinding
        return JSONResponse({"detail": "forbidden host"}, status_code=403)
    if request.url.path.startswith("/api/") and request.url.path != "/api/health":
        # PDFs are opened in new tabs/iframes, so they may pass the token as a query param.
        tok = request.headers.get("x-jobhunt-token") or request.query_params.get("t")
        if not tok or not secrets.compare_digest(tok, TOKEN):
            return JSONResponse({"detail": "bad token"}, status_code=401)
    return await call_next(request)


@app.exception_handler(llm.SpendCapError)
async def spend_cap_reached(_request: Request, e: llm.SpendCapError):
    return JSONResponse({"error": "spend_cap", "detail": str(e), "cap": e.cap, "spent": round(e.spent, 4),
                         "per": e.per}, status_code=402)


@app.exception_handler(DocError)
async def unreadable_doc(request: Request, e: DocError):
    log.error("%s %s failed: saved %s is unreadable", request.method, request.url.path, e.doc)
    return JSONResponse({"error": "unreadable_doc", "doc": e.doc, "detail": str(e)}, status_code=500)


def _need(*kinds: str) -> None:
    """400 unless these steps are set up: an Anthropic key for Claude steps, a model for local ones."""
    problem = llm.missing(store.settings(), *kinds)
    if problem:
        raise HTTPException(400, problem)


def _llm_errors(fn):
    try:
        return fn()
    except llm.SpendCapError:
        raise                     # answered as 402 by the handler above
    except llm.LLMError as e:
        log.warning("model request failed: %s", logs.brief(e))
        raise HTTPException(400, str(e))


# --- health / state -----------------------------------------------------------------

@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/state")
def state():
    docs, doc_errors = {}, []
    for key, read in (("profile", store.profile), ("settings", store.settings), ("preferences", store.preferences)):
        try:
            docs[key] = read()
        except DocError as e:        # the app still opens, and can say which saved document is the problem
            docs[key] = None
            doc_errors.append({"doc": key, "detail": str(e)})
    profile, settings, prefs = docs["profile"], docs["settings"], docs["preferences"]
    return {
        "has_key": bool(settings and settings.api_key),
        "can_score": bool(settings and not llm.missing(settings, "score")),              # true with a local model and no key
        "can_draft": bool(settings and not llm.missing(settings, "tailor", "answers")),
        "can_agents": bool(settings and agents.can_agents(settings)),                    # Claude for every step
        "run_mode": agents.mode(settings) if settings else "quick",                      # the mode a run would use now
        "has_profile": bool(profile and profile.name and profile.experience),
        "has_sources": bool(prefs and any(s.enabled for s in prefs.sources)),
        "counts": store.counts(),
        "last_run": store.last_run(),
        "progress": pipeline.progress.as_dict(),
        "data_dir": str(data_dir()),
        "doc_errors": doc_errors,
    }


@app.get("/api/diagnostics", response_class=PlainTextResponse)
def diagnostics():
    """A plain-text bundle to read and attach to a bug report: no key, no profile, no job text."""
    try:
        s = store.settings()
        settings = {"anthropic key": "set" if s.api_key else "not set", **s.model_dump(exclude={"api_key"}),
                    "local_url": re.sub(r"//[^/@]*@", "//", s.local_url)}
    except DocError:
        settings = {"settings": "unreadable"}
    rows = store.row_counts()
    lines = ["job-hunt-agent diagnostics",
             f"generated: {time.strftime('%Y-%m-%d %H:%M:%S %z')}",
             f"app version: {__version__}",
             f"python: {platform.python_version()}",
             f"os: {platform.platform()}",
             f"database version: {store.schema_version()}",
             "", "settings",
             *(f"  {k}: {v}" for k, v in settings.items()),
             "", "rows",
             *(f"  {table}: {n}" for table, n in rows.items()),
             f"  jobs by status: {', '.join(f'{k} {v}' for k, v in sorted(store.counts().items())) or 'none'}",
             "", "log (last 300 lines)",
             *logs.tail(300)]
    return logs.redact("\n".join(lines)) + "\n"


# --- profile ------------------------------------------------------------------------

@app.get("/api/profile")
def get_profile() -> Profile:
    return store.profile()


@app.put("/api/profile")
def put_profile(p: Profile) -> Profile:
    store.put_doc("profile", p)
    return p


@app.post("/api/profile/import")
async def import_resume(file: UploadFile = File(...)) -> Profile:
    data = await file.read()
    if len(data) > 15 * 1024 * 1024:
        raise HTTPException(413, "File too large (15 MB max).")
    name = file.filename or "resume.pdf"
    if not name.lower().endswith((".pdf", ".txt", ".md", ".tex")):
        raise HTTPException(400, "Upload a PDF, or paste your resume as .txt/.md.")
    parsed = _llm_errors(lambda: llm.parse_resume(store.settings(), data, name))
    # Keep what the user already set that a resume can't tell us.
    cur = store.profile()
    parsed.work_authorization = cur.work_authorization
    parsed.needs_sponsorship = cur.needs_sponsorship
    parsed.sponsorship_note = cur.sponsorship_note
    parsed.voice = cur.voice
    parsed.learned_answers = cur.learned_answers
    return parsed  # not saved: the UI shows it for review, then PUTs it


@app.get("/api/profile/resume.pdf")
def base_resume():
    out = data_dir() / "base_resume.pdf"
    render_pdf(build_data(store.profile()), out)
    return FileResponse(out, media_type="application/pdf")


# --- preferences / settings ---------------------------------------------------------

@app.get("/api/preferences")
def get_prefs() -> Preferences:
    return store.preferences()


@app.put("/api/preferences")
def put_prefs(p: Preferences) -> Preferences:
    store.put_doc("preferences", p)
    return p


@app.get("/api/presets")
def presets():
    return PRESETS


@app.post("/api/sources/detect")
def sources_detect(body: dict = Body(...)):
    """Paste any careers URL -> a proposed Source. Not saved: the UI shows what was detected
    and the user confirms before it joins their preferences."""
    found = detect_source(str(body.get("text", "")))
    if not found:
        raise HTTPException(404, "Couldn't recognize a job board there. Supported: Greenhouse, Lever, Ashby, "
                                 "Workday, SmartRecruiters, Workable, BambooHR, Recruitee, GitHub listing repos, "
                                 "and any careers page that publishes JobPosting JSON-LD.")
    src = Source(**found, enabled=True)
    count, err = None, ""
    try:
        count = probe_source(src)
    except Exception as e:          # a wrong/retired board: say so instead of adding a dead source
        err = str(e)[:200]
    return {**src.model_dump(), "count": count, "probe_error": err}


# --- tracker import -----------------------------------------------------------------

@app.post("/api/tracker/import")
async def tracker_import(file: UploadFile = File(...)):
    """Parse a tracker file and match it against the store. Writes nothing: the UI shows the
    preview, then POSTs the rows it wants applied. No LLM call; the file never leaves the machine."""
    data = await file.read()
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(413, "File too large (5 MB max).")
    name = file.filename or "tracker.csv"
    if not name.lower().endswith((".csv", ".tsv", ".txt", ".md")):
        raise HTTPException(400, "Export your tracker as CSV or TSV (or a Markdown table) and upload that.")
    rows, mapping = tracker.parse_tracker(data, name)
    if not rows:
        raise HTTPException(400, "Couldn't find company and role columns. Headers like 'Company' and "
                                 "'Role' (or 'Title') are needed.")
    if len(rows) > 5000:
        raise HTTPException(413, "That's more than 5,000 rows; split the file.")
    return {**tracker.preview(store, rows), "mapping": mapping}


@app.get("/api/tracker/export")
def tracker_export(format: str = "csv"):
    """Your applications as CSV or Markdown — headers the importer understands, so it round-trips."""
    rows = tracker.export_rows(store)
    if format == "md":
        return Response(tracker.to_markdown(rows), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="applications.md"'})
    return Response(tracker.to_csv(rows), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="applications.csv"'})


class TrackerApply(BaseModel):
    rows: list[dict]


@app.post("/api/tracker/import/apply")
def tracker_import_apply(body: TrackerApply):
    rows = []
    for r in body.rows:
        if not (r.get("company") and r.get("title")):
            continue
        rows.append({"company": str(r["company"]), "title": str(r["title"]), "location": str(r.get("location") or ""),
                     "url": str(r.get("url") or ""), "status": tracker.norm_status(str(r.get("status") or "")),
                     "applied_at": r.get("applied_at") if isinstance(r.get("applied_at"), (int, float)) else None})
    return tracker.apply(store, rows)


class SettingsView(BaseModel):
    has_key: bool
    key_hint: str
    key_in_keychain: bool
    model: str
    score_model: str
    effort: str
    auto_run_hours: int
    logos: bool
    score_provider: str
    draft_provider: str
    local_url: str
    local_model: str
    spend_cap_usd: float
    spend_cap_per: str
    run_mode: str          # the saved choice; /api/state has the mode in effect


def _settings_view(s: Settings) -> SettingsView:
    return SettingsView(has_key=bool(s.api_key), key_hint=("…" + s.api_key[-4:]) if s.api_key else "",
                        key_in_keychain=bool(s.api_key) and keystore.get() == s.api_key,
                        model=s.model, score_model=s.score_model, effort=s.effort,
                        auto_run_hours=s.auto_run_hours, logos=s.logos, score_provider=s.score_provider,
                        draft_provider=s.draft_provider, local_url=s.local_url, local_model=s.local_model,
                        spend_cap_usd=s.spend_cap_usd, spend_cap_per=s.spend_cap_per, run_mode=s.run_mode)


@app.get("/api/settings")
def get_settings() -> SettingsView:
    return _settings_view(store.settings())


class SettingsIn(BaseModel):
    api_key: Optional[str] = None     # None = keep current
    model: Optional[str] = None
    score_model: Optional[str] = None
    effort: Optional[str] = None
    auto_run_hours: Optional[int] = None
    logos: Optional[bool] = None
    score_provider: Optional[str] = None
    draft_provider: Optional[str] = None
    local_url: Optional[str] = None
    local_model: Optional[str] = None
    spend_cap_usd: Optional[float] = None
    spend_cap_per: Optional[str] = None
    run_mode: Optional[str] = None


@app.put("/api/settings")
def put_settings(body: SettingsIn) -> SettingsView:
    s = store.settings()
    if body.api_key is not None:
        s.api_key = body.api_key.strip()
    if body.model:
        s.model = body.model
    if body.score_model:
        s.score_model = body.score_model
    if body.effort in ("low", "medium", "high"):
        s.effort = body.effort
    if body.auto_run_hours is not None:
        s.auto_run_hours = max(0, min(168, body.auto_run_hours))
    if body.logos is not None:
        s.logos = body.logos
    for f in ("score_provider", "draft_provider"):
        v = getattr(body, f)
        if v in ("claude", "local"):
            setattr(s, f, v)
    if body.local_url:
        s.local_url = body.local_url.strip()
    if body.local_model is not None:
        s.local_model = body.local_model.strip()
    if body.spend_cap_usd is not None:
        s.spend_cap_usd = max(0.0, min(10000.0, float(body.spend_cap_usd)))
        s.spend_cap_set = True       # from here on a 0 is the user's own choice: no cap
    if body.spend_cap_per in ("run", "day"):
        s.spend_cap_per = body.spend_cap_per
    if body.run_mode in ("agents", "quick"):
        s.run_mode = body.run_mode
    store.put_settings(s)
    return _settings_view(s)


@app.get("/api/local/models")
def local_models():
    """Models installed in the local Ollama, for the Settings picker."""
    return _llm_errors(lambda: {"models": llm.local_models(store.settings())})


@app.get("/api/recap")
def recap():
    return store.recap(store.preferences().thresholds.review)


@app.post("/api/recap/roast")
def recap_roast():
    """A fresh mascot roast from the season's counts only (no profile data)."""
    stats = store.recap(store.preferences().thresholds.review)
    return {"roast": _llm_errors(lambda: llm.roast(store.settings(), stats))}


@app.get("/api/usage")
def usage():
    s = store.settings()
    cap = {"usd": s.spend_cap_usd, "per": s.spend_cap_per, "spent": round(store.spent_in_window(s.spend_cap_per), 4)}
    return {**store.usage_summary(), "cap": cap}


@app.post("/api/settings/test")
def test_settings():
    _llm_errors(lambda: llm.check_key(store.settings()))
    return {"ok": True}


# --- pipeline -----------------------------------------------------------------------

class RunIn(BaseModel):
    scan: bool = True
    score: bool = True
    draft: bool = True                                    # false = scan and score only, no packages
    mode: Optional[Literal["agents", "quick"]] = None     # None = the saved run mode
    job_id: Optional[str] = None                          # draft this one role (agents: Applier, then Tracker)


@app.post("/api/run")
def run(body: RunIn):
    if body.job_id:
        if not store.job(body.job_id):
            raise HTTPException(404, "No such job")
        _need("tailor", "answers")
        llm.preflight(store.settings(), "tailor", "answers")
    elif body.score:
        _need("score")
        s = store.settings()
        if agents.mode(s, body.mode) == "agents" and _at_day_cap(s):
            llm.check_spend(s)        # answered as 402: an agents run could not make its first call
    out = start_run(body.scan, body.score, body.draft, body.mode, body.job_id)
    return {**out, "progress": pipeline.progress.as_dict()}


NO_RUN = {"id": None, "mode": "", "kind": "", "status": "none", "started": None, "finished": None, "cost": 0.0,
          "agents": [], "report": None, "summary": None, "error": "", "capped": ""}


@app.get("/api/runs/latest")
def latest_run():
    """The newest run: its status, each agent's status and cost, and the daily report once it is finished."""
    return orchestrator.run_view(store) or NO_RUN


@app.get("/api/runs/{run_id}")
def get_run(run_id: int):
    view = orchestrator.run_view(store, run_id)
    if view is None:
        raise HTTPException(404, "No such run")
    return view


def _events(rows: list[dict], key: str, after: int) -> dict:
    return {"events": rows, "last": rows[-1][key] if rows else after}


@app.get("/api/runs/{run_id}/events")
def run_events(run_id: int, after: int = 0, limit: int = 500):
    """What the agents did in a run, oldest first, from sequence number `after` on. Poll with the returned `last`."""
    row = store.run(run_id)
    if row is None:
        raise HTTPException(404, "No such run")
    out = _events(store.events(run_id, after, max(1, min(limit, 1000))), "seq", after)
    return {"run_id": run_id, **out, "running": row["finished"] is None and orchestrator.live_run == run_id}


@app.get("/api/jobs/{jid}/events")
def job_events(jid: str, after: int = 0, limit: int = 500):
    """What the agents did on one role, in a run or from the Draft button, from event id `after` on."""
    if not store.job(jid):
        raise HTTPException(404, "No such job")
    return {"job_id": jid, **_events(store.job_events(jid, after, max(1, min(limit, 1000))), "id", after)}


@app.get("/api/progress")
def get_progress():
    return pipeline.progress.as_dict()


# --- jobs ---------------------------------------------------------------------------

@app.get("/api/jobs")
def list_jobs(status: str = ""):
    statuses = [s for s in status.split(",") if s] or None
    rows = store.jobs(statuses)
    for r in rows:
        r.pop("description", None)   # keep the list payload small
    return rows


class NewJob(BaseModel):
    company: str
    title: str
    url: str = ""
    location: str = ""
    description: str = ""


@app.post("/api/jobs")
def add_job(j: NewJob):
    """Manually add a role (e.g. a link a friend sent)."""
    jid = job_id(j.company, j.title, j.location)
    store.insert_job({"id": jid, "company": j.company, "title": j.title, "url": j.url,
                      "location": j.location, "source": "manual"})
    if j.description:
        store.update_job(jid, description=j.description, resolved_url=resolve(j.url))
    return store.job(jid)


class FromUrl(BaseModel):
    url: str


@app.post("/api/jobs/from-url")
def add_job_from_url(body: FromUrl):
    """Paste any job link: resolve it, fetch the posting, fill in company/title/location."""
    url = body.url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    resolved = resolve(url)
    posting = jd.fetch_posting(resolved)
    if not posting["text"] and posting.get("error"):
        log.warning("add by link failed: %s", posting["error"])
        raise HTTPException(400, "Couldn't open that link. Check the URL, or add the role by hand.")
    company, title, location = posting["company"], posting["title"], posting["location"]
    if not (company and title):
        meta = _llm_errors(lambda: llm.extract_job(store.settings(), resolved, posting.get("page_title", ""), posting["text"]))
        company, title, location = company or meta.company, title or meta.title, location or meta.location
    if not (company and title):
        raise HTTPException(400, "Couldn't tell which company and role that link is for. Add it by hand instead.")
    jid = job_id(company, title, location)
    store.insert_job({"id": jid, "company": company, "title": title, "url": url, "location": location, "source": "link"})
    store.update_job(jid, description=posting["text"], resolved_url=resolved)
    return store.job(jid)


@app.post("/api/jobs/refetch-descriptions")
def refetch_descriptions():
    """Free backfill of empty job descriptions; lists scored roles worth re-scoring."""
    return pipeline.backfill_descriptions(store)


@app.post("/api/jobs/rescore")
def rescore(body: dict = Body(...)):
    """Re-score the given roles in the background (e.g. ones first scored without a description)."""
    ids = [i for i in body.get("ids", []) if store.job(i)]
    _need("score")
    llm.preflight(store.settings(), "score")
    def work():
        for i in ids:
            try:
                pipeline.score_one(store, i)
            except llm.SpendCapError as e:
                store.update_job(i, last_error=str(e))
                break
            except Exception as e:
                log.warning("re-scoring job %s failed: %s", i, logs.brief(e), exc_info=not isinstance(e, llm.LLMError))
    threading.Thread(target=work, daemon=True).start()
    return {"started": len(ids)}


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    j = store.job(jid)
    if not j:
        raise HTTPException(404, "No such job")
    return j


class JobPatch(BaseModel):
    status: Optional[str] = None
    notes: Optional[str] = None


@app.patch("/api/jobs/{jid}")
def patch_job(jid: str, body: JobPatch):
    if not store.job(jid):
        raise HTTPException(404, "No such job")
    fields = {}
    if body.status:
        if body.status not in STATUSES:
            raise HTTPException(400, "Unknown status")
        fields["status"] = body.status
        if body.status == "applied":
            import time
            fields["applied_at"] = time.time()
    if body.notes is not None:
        fields["notes"] = body.notes
    store.update_job(jid, **fields)
    return store.job(jid)


@app.post("/api/jobs/{jid}/score")
def score_job(jid: str):
    if not store.job(jid):
        raise HTTPException(404, "No such job")
    return _llm_errors(lambda: pipeline.score_one(store, jid))


@app.post("/api/jobs/{jid}/draft")
def draft_job(jid: str, background: bool = False):
    if not store.job(jid):
        raise HTTPException(404, "No such job")
    team = agents.mode(store.settings()) == "agents"     # the Applier agent drafts it; otherwise the quick pipeline
    if background:
        _need("tailor", "answers")
        llm.preflight(store.settings(), "tailor", "answers")
        return pipeline.queue_draft(store, jid, orchestrator.draft_one if team else None)
    return _llm_errors(lambda: (orchestrator.draft_one if team else pipeline.draft)(store, jid))


@app.post("/api/jobs/{jid}/outreach")
def outreach_job(jid: str):
    if not store.job(jid):
        raise HTTPException(404, "No such job")
    return _llm_errors(lambda: pipeline.outreach(store, jid))


@app.post("/api/jobs/{jid}/fill")
def fill_job(jid: str):
    j = store.job(jid)
    if not j or not j.get("package"):
        raise HTTPException(404, "No package for this job")
    return pipeline.refill(store, jid)


@app.put("/api/jobs/{jid}/tailored")
def edit_tailored(jid: str, tailored: dict = Body(...)):
    j = store.job(jid)
    if not j or not j.get("package"):
        raise HTTPException(404, "No package for this job")
    return pipeline.rerender(store, jid, tailored)


@app.put("/api/jobs/{jid}/answers")
def edit_answers(jid: str, answers: AnswerSet):
    """User edited the drafted answers in the UI: keep their version in the package."""
    j = store.job(jid)
    if not j or not j.get("package"):
        raise HTTPException(404, "No package for this job")
    store.update_job(jid, package={**j["package"], "answers": answers.model_dump()})
    return store.job(jid)


@app.get("/api/jobs/{jid}/resume.pdf")
def job_pdf(jid: str):
    j = store.job(jid)
    if not j or not j.get("package"):
        raise HTTPException(404, "No package for this job")
    return FileResponse(j["package"]["pdf"], media_type="application/pdf",
                        filename=Path(j["package"]["pdf"]).name, content_disposition_type="inline")


def _png(pages: list[bytes], page: int) -> Response:
    if not 0 <= page < len(pages):
        raise HTTPException(404, "No such page")
    return Response(pages[page], media_type="image/png", headers={"x-page-count": str(len(pages))})


@app.get("/api/jobs/{jid}/resume.png")
def job_png(jid: str, page: int = 0):
    j = store.job(jid)
    if not j or not j.get("package"):
        raise HTTPException(404, "No package for this job")
    t = parse_doc(TailoredResume, j["package"]["tailored"], "tailored resume")
    return _png(render_png(build_data(store.profile(), t)), page)


@app.get("/api/profile/resume.png")
def base_png(page: int = 0):
    return _png(render_png(build_data(store.profile())), page)


@app.get("/api/logo")
def logo(company: str, url: str = ""):
    """Company logo PNG, cached on disk; 404 means 'use the letter avatar'."""
    if not store.settings().logos:
        raise HTTPException(404)
    found = logos.logo(company, url)
    if not found:
        raise HTTPException(404, headers={"Cache-Control": "max-age=3600"})
    img, media_type = found
    # SVGs come from third-party sites: never let one run script if opened directly.
    return Response(img, media_type=media_type, headers={
        "Cache-Control": "max-age=604800", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        "X-Content-Type-Options": "nosniff"})


@app.post("/api/learned")
def learn(a: LearnedAnswer):
    """Save an approved answer so future drafts reuse it verbatim."""
    p = store.profile()
    key = a.question.strip().lower()
    p.learned_answers = [x for x in p.learned_answers if x.question.strip().lower() != key] + [a]
    store.put_doc("profile", p)
    return p.learned_answers


# --- UI -----------------------------------------------------------------------------

def _index() -> HTMLResponse:
    idx = web_dist() / "index.html"
    if not idx.exists():
        return HTMLResponse("<p>UI not built. Run <code>npm run build</code> in web/.</p>")
    html = idx.read_text().replace("</head>", f'<meta name="jobhunt-token" content="{TOKEN}"></head>', 1)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/")
def index():
    return _index()


if (web_dist() / "assets").exists():
    app.mount("/assets", StaticFiles(directory=web_dist() / "assets"), name="assets")


@app.get("/{path:path}")
def spa(path: str):
    if path.startswith("api/"):
        raise HTTPException(404)
    f = web_dist() / path
    if path and f.is_file() and web_dist() in f.resolve().parents:
        return FileResponse(f)
    return _index()
