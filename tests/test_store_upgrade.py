"""The database's upgrade path: versioned migrations, a backup first, and stored docs that outlive a version."""
import json
import sqlite3

import pytest

from jobhunt import store as store_mod
from jobhunt.models import Preferences, Profile, TailoredResume
from jobhunt.store import SCHEMA, DocError, SchemaTooNewError, Store, parse_doc

LATEST = len(store_mod.MIGRATIONS)


def _columns(path, table="jobs"):
    with sqlite3.connect(path) as c:
        return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}


def _version(path):
    with sqlite3.connect(path) as c:
        return c.execute("PRAGMA user_version").fetchone()[0]


def _legacy(path, extra_columns=()):
    """A database as written before versioning: the first schema, some ad hoc columns, user_version 0, one job."""
    c = sqlite3.connect(path)
    c.executescript(SCHEMA)
    for col in extra_columns:
        c.execute(f"ALTER TABLE jobs ADD COLUMN {col}")
    c.execute("INSERT INTO jobs(id, company, title, first_seen, updated_at) VALUES('j1', 'Acme', 'SWE', 1, 1)")
    c.execute("INSERT INTO docs(key, body) VALUES('profile', ?)", (json.dumps({"name": "Alex Rivera"}),))
    c.commit()
    c.close()


def _backups(tmp_path):
    return sorted((tmp_path / "backups").glob("jobhunt-*.db")) if (tmp_path / "backups").exists() else []


def test_fresh_database_is_created_at_the_latest_version(tmp_path):
    st = Store(tmp_path / "new.db")
    assert st.schema_version() == LATEST == _version(tmp_path / "new.db")
    assert {"last_error", "outreach", "score_attempts"} <= _columns(tmp_path / "new.db")
    assert _backups(tmp_path) == []                       # nothing to lose yet, so no backup
    st.conn.close()
    Store(tmp_path / "new.db")                            # opening again changes nothing
    assert _version(tmp_path / "new.db") == LATEST and _backups(tmp_path) == []


@pytest.mark.parametrize("had", [(), ("last_error TEXT DEFAULT ''",),
                                 ("last_error TEXT DEFAULT ''", "outreach TEXT"),
                                 ("last_error TEXT DEFAULT ''", "outreach TEXT", "score_attempts INTEGER NOT NULL DEFAULT 0")])
def test_unversioned_database_upgrades_cleanly(tmp_path, had):
    path = tmp_path / "old.db"
    _legacy(path, had)
    st = Store(path)
    assert st.schema_version() == LATEST
    assert {"last_error", "outreach", "score_attempts"} <= _columns(path)
    job = st.job("j1")
    assert (job["company"], job["last_error"], job["outreach"], job["score_attempts"]) == ("Acme", "", None, 0)
    assert st.profile().name == "Alex Rivera"
    backups = _backups(tmp_path)
    assert len(backups) == 1 and backups[0].name.endswith("-v0.db")
    assert "score_attempts" in _columns(backups[0]) if len(had) == 3 else "score_attempts" not in _columns(backups[0])
    assert _version(backups[0]) == 0                      # the copy is the database as it was
    st.conn.close()
    Store(path)                                           # idempotent: a second open neither migrates nor backs up
    assert len(_backups(tmp_path)) == 1


def test_interrupted_upgrade_resumes(tmp_path):
    path = tmp_path / "half.db"
    _legacy(path, ("last_error TEXT DEFAULT ''",))
    with sqlite3.connect(path) as c:
        c.execute("PRAGMA user_version = 1")              # stopped after the first step; the column from step 2 exists
    assert Store(path).schema_version() == LATEST
    assert _backups(tmp_path)[0].name.endswith("-v1.db")


def test_last_release_gains_the_agent_trace(tmp_path):
    """Version 4, the schema before agents: its runs and jobs survive, and the trace table and run mode appear."""
    path = tmp_path / "v4.db"
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    for step in store_mod.MIGRATIONS[:4]:
        step(c)
    c.execute("PRAGMA user_version = 4")
    c.execute("INSERT INTO jobs(id, company, title, first_seen, updated_at) VALUES('j1', 'Acme', 'SWE', 1, 1)")
    c.execute("INSERT INTO runs(started, finished, summary) VALUES(1, 2, ?)", (json.dumps({"drafted": 1, "cost": 0.5}),))
    c.execute("INSERT INTO docs(key, body) VALUES('settings', ?)", (json.dumps({"model": "claude-opus-5", "spend_cap_usd": 3.0}),))
    c.commit()
    c.close()
    assert "mode" not in _columns(path, "runs") and _columns(path, "run_events") == set()
    st = Store(path)
    assert st.schema_version() == LATEST == 6
    assert _columns(path, "run_events") == {"id", "run_id", "seq", "ts", "agent", "job_id", "type", "summary", "cost"}
    run = st.last_run()
    assert (run["mode"], run["summary"]) == ("quick", {"drafted": 1, "cost": 0.5}) and st.job("j1")["company"] == "Acme"
    assert st.settings().run_mode == "agents" and st.settings().spend_cap_usd == 3.0     # the new setting takes its default
    assert st.add_event(run["id"], "lead", "agent_start", "Lead started") == 1
    assert st.add_event(run["id"], "matcher", "tool_call", "Reading the posting", "j1", 0.01) == 2
    assert st.add_event(0, "applier", "agent_start", "Applier started", "j1") == 1       # each run counts from 1
    assert [(e["seq"], e["agent"], e["job_id"]) for e in st.events(run["id"])] == [(1, "lead", None), (2, "matcher", "j1")]
    assert st.start_run("agents") == 2 and st.last_run()["mode"] == "agents"
    backups = _backups(tmp_path)
    assert len(backups) == 1 and backups[0].name.endswith("-v4.db") and "mode" not in _columns(backups[0], "runs")
    st.conn.close()
    assert Store(path).schema_version() == LATEST and len(_backups(tmp_path)) == 1       # a second open changes nothing


def test_old_traces_are_pruned(store):
    for n in range(store_mod.EVENT_RUNS_KEPT + 2):
        store.add_event(store.start_run("agents"), "lead", "agent_start", "Lead started")
    store.add_event(0, "applier", "agent_start", "Applier started", "j1")
    store.prune_events()
    kept = {r["run_id"] for r in store._q("SELECT DISTINCT run_id FROM run_events")}
    assert kept == {0, *range(3, store_mod.EVENT_RUNS_KEPT + 3)}                         # the newest runs, and work outside runs


def test_newer_database_is_refused_and_left_alone(tmp_path):
    path = tmp_path / "future.db"
    _legacy(path)
    with sqlite3.connect(path) as c:
        c.execute(f"PRAGMA user_version = {LATEST + 1}")
        c.execute("ALTER TABLE jobs ADD COLUMN from_the_future TEXT")
    before = path.read_bytes()
    with pytest.raises(SchemaTooNewError, match="newer version of job-hunt-agent"):
        Store(path)
    assert path.read_bytes() == before and _backups(tmp_path) == []


def test_backups_keep_the_newest_five(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    _legacy(path)
    steps = list(store_mod.MIGRATIONS)
    for n in range(8):                                    # eight upgrades, one new migration each
        steps.append(lambda c, n=n: store_mod._add_column(c, "jobs", f"extra_{n}", "TEXT"))
        monkeypatch.setattr(store_mod, "MIGRATIONS", list(steps))
        Store(path).conn.close()
    names = [b.name for b in _backups(tmp_path)]
    assert len(names) == store_mod.BACKUPS_KEPT == 5
    assert [n.rsplit("-v", 1)[1] for n in names] == [f"{LATEST + i}.db" for i in range(3, 8)]   # the five most recent
    assert all((b.stat().st_mode & 0o777) == 0o600 for b in _backups(tmp_path))


def test_main_exits_with_one_clear_line_on_a_newer_database(tmp_path, monkeypatch, capsys):
    import sys
    from jobhunt import __main__ as main
    _legacy(tmp_path / "jobhunt.db")
    with sqlite3.connect(tmp_path / "jobhunt.db") as c:
        c.execute(f"PRAGMA user_version = {LATEST + 5}")
    monkeypatch.setenv("JOBHUNT_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["jobhunt", "--no-browser", "--port", "1"])
    monkeypatch.delitem(sys.modules, "jobhunt.server", raising=False)   # so starting up opens the database again
    with pytest.raises(SystemExit) as e:
        main.main()
    err = capsys.readouterr().err
    assert e.value.code == 3 and err.startswith("Job Hunt Agent can't start: ") and "Traceback" not in err


# --- stored documents -----------------------------------------------------------------

def _put_raw(st, key, doc):
    st.conn.execute("INSERT INTO docs(key, body) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET body=excluded.body",
                    (key, json.dumps(doc)))
    st.conn.commit()


def test_docs_with_fields_from_another_version_still_load(store):
    _put_raw(store, "profile", {"name": "Alex", "pronouns": "they/them", "experience": [
        {"id": "e1", "title": "SWE", "seniority": "junior", "bullets": [{"id": "b1", "text": "Did work", "score": 3}]}]})
    _put_raw(store, "preferences", {"level": "new_grad", "salary_floor": 90000, "weights": {"role_fit": 40, "culture": 5}})
    _put_raw(store, "settings", {"model": "claude-opus-5", "theme": "dark", "spend_cap_usd": 3.0})
    assert store.profile().experience[0].bullets[0].text == "Did work"
    assert store.preferences().level == "new_grad" and store.preferences().weights.role_fit == 40
    assert store.settings().spend_cap_usd == 3.0
    t = parse_doc(TailoredResume, {"headline": "", "entries": [], "skills": [], "notes": [], "tone": "bold"}, "tailored resume")
    assert t.entries == []


def test_unreadable_doc_raises_a_clear_error_and_keeps_the_data(store, caplog):
    raw = {"name": "Alex Rivera", "experience": "worked at Acme for 3 years"}     # wrong shape for this version
    _put_raw(store, "profile", raw)
    with pytest.raises(DocError, match="saved profile can't be read") as e:
        store.profile()
    assert e.value.doc == "profile" and "experience" in str(e.value)
    assert "Acme" not in str(e.value) and "Acme" not in caplog.text and "Alex" not in caplog.text   # no personal text leaks
    assert "stored profile failed validation" in caplog.text
    body = lambda key: store._q("SELECT body FROM docs WHERE key=?", (key,))[0]["body"]
    assert json.loads(body("profile")) == raw                                     # untouched
    store.put_doc("profile", Profile(name="Re-entered"))                          # even after the user starts over...
    assert json.loads(body("profile.unreadable")) == raw                          # ...the original text is still there
    assert store.profile().name == "Re-entered"


def test_app_opens_and_names_the_unreadable_doc(api, store):
    _put_raw(store, "preferences", {"sources": [{"kind": "a_board_from_the_future", "board": "x"}]})
    state = api.get("/api/state")
    assert state.status_code == 200
    body = state.json()
    assert body["has_sources"] is False and [d["doc"] for d in body["doc_errors"]] == ["preferences"]
    assert "can't be read by this version" in body["doc_errors"][0]["detail"]
    r = api.get("/api/preferences")
    assert r.status_code == 500 and r.json()["error"] == "unreadable_doc" and r.json()["doc"] == "preferences"
    assert api.get("/api/profile").status_code == 200                             # the rest of the app still works
    assert api.put("/api/preferences", json=Preferences().model_dump()).status_code == 200   # and it can be replaced
    assert api.get("/api/state").json()["doc_errors"] == []


def test_unreadable_stored_package_is_a_clear_error(api, store):
    store.insert_job({"id": "j1", "company": "Acme", "title": "SWE"})
    store.update_job("j1", package={"pdf": "x.pdf", "tailored": {"headline": "", "entries": "oops"}})
    for r in (api.get("/api/jobs/j1/resume.png"), api.post("/api/jobs/j1/fill")):
        assert r.status_code == 500 and r.json()["error"] == "unreadable_doc" and r.json()["doc"] == "tailored resume"
    assert api.get("/api/jobs/j1").status_code == 200
