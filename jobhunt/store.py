"""SQLite storage. Documents (profile/preferences/settings) are JSON blobs; jobs are rows."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, TypeVar

from pydantic import BaseModel, ValidationError

from . import keystore
from .llm import price_known
from .models import DEFAULT_SPEND_CAP_USD, Preferences, Profile, Settings
from .paths import db_path

T = TypeVar("T", bound=BaseModel)
log = logging.getLogger(__name__)

# The first schema. Frozen: every later change is a migration below.
SCHEMA = """
CREATE TABLE IF NOT EXISTS docs (
  key TEXT PRIMARY KEY,
  body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,               -- stable hash of company|title|location
  company TEXT NOT NULL,
  title TEXT NOT NULL,
  location TEXT DEFAULT '',
  url TEXT DEFAULT '',
  source TEXT DEFAULT '',
  age_days REAL,
  first_seen REAL NOT NULL,
  description TEXT DEFAULT '',       -- fetched JD text
  resolved_url TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'new',
  score INTEGER,                     -- weighted 0-100 total
  score_detail TEXT,                 -- FitScore JSON
  package TEXT,                      -- package JSON (tailored resume + answers)
  notes TEXT DEFAULT '',
  applied_at REAL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  job_id TEXT,                       -- NULL for calls not tied to a role (resume import)
  kind TEXT NOT NULL,                -- parse | score | tailor | answers
  model TEXT NOT NULL,
  input_tokens INTEGER NOT NULL,
  output_tokens INTEGER NOT NULL,
  cache_write INTEGER NOT NULL DEFAULT 0,
  cache_read INTEGER NOT NULL DEFAULT 0,
  cost REAL                          -- USD estimate (NULL only in rows from before unknown models were priced)
);
CREATE INDEX IF NOT EXISTS usage_job ON usage(job_id);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started REAL NOT NULL,
  finished REAL,
  summary TEXT
);
"""

# Status lifecycle. "applied" and later are only ever set by the user.
STATUSES = ["new", "scored", "review", "ineligible", "drafting", "drafted", "applied",
            "interviewing", "offer", "rejected", "archived"]

_lock = threading.RLock()   # one connection shared across worker threads


def _add_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    """ADD COLUMN, skipped if it is already there (databases from before versioning added some ad hoc)."""
    if column not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


# What each agent did during a run, in order, for the UI to show live. run_id 0 is agent work outside a run.
EVENTS = """
CREATE TABLE IF NOT EXISTS run_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL,
  seq INTEGER NOT NULL,              -- 1, 2, 3... within the run
  ts REAL NOT NULL,
  agent TEXT NOT NULL,               -- lead | scout | matcher | applier | tracker
  job_id TEXT,                       -- the role the agent is working on, if any
  type TEXT NOT NULL,                -- agent_start | tool_call | tool_result | note | agent_finish | error
  summary TEXT NOT NULL DEFAULT '',  -- one short line for a person
  cost REAL NOT NULL DEFAULT 0       -- USD this agent has spent so far
);
CREATE UNIQUE INDEX IF NOT EXISTS run_events_seq ON run_events(run_id, seq);
CREATE INDEX IF NOT EXISTS run_events_job ON run_events(job_id);
"""

# Append only, never edit or reorder: PRAGMA user_version counts how many a database has had. Each must be safe to rerun.
MIGRATIONS = [
    lambda c: c.executescript(SCHEMA),
    lambda c: _add_column(c, "jobs", "last_error", "TEXT DEFAULT ''"),
    lambda c: _add_column(c, "jobs", "outreach", "TEXT"),                        # contacts + drafted messages (JSON)
    lambda c: _add_column(c, "jobs", "score_attempts", "INTEGER NOT NULL DEFAULT 0"),  # failed scoring tries
    lambda c: c.executescript(EVENTS),                                           # the agent trace
    lambda c: _add_column(c, "runs", "mode", "TEXT NOT NULL DEFAULT 'quick'"),   # quick | agents
]
BACKUPS_KEPT = 5
EVENT_RUNS_KEPT = 30


class SchemaTooNewError(RuntimeError):
    """The database was written by a newer version of the app; it is left untouched."""


class DocError(RuntimeError):
    """A stored document can't be read by this version of the app; the stored data is left untouched."""

    def __init__(self, doc: str, problems: str):
        self.doc = doc
        super().__init__(f"Your saved {doc} can't be read by this version of the app ({problems}). "
                         "Nothing was changed or deleted. Update the app, or restore a backup.")


def parse_doc(model: type[T], data: Any, doc: str) -> T:
    """Validate stored JSON (text or dict). Unknown fields are ignored; anything else unreadable is a DocError."""
    try:
        return model.model_validate_json(data) if isinstance(data, (str, bytes)) else model.model_validate(data)
    except ValidationError as e:
        # Field paths and reasons only: the values are personal and never go in an error or a log.
        problems = "; ".join(f"{'.'.join(map(str, x['loc'])) or 'document'}: {x['msg']}"
                             for x in e.errors(include_input=False, include_url=False)[:3])
        log.error("stored %s failed validation: %s", doc, problems)
        raise DocError(doc, problems) from None


class Store:
    def __init__(self, path: Optional[str] = None):
        self.path = str(path or db_path())
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._migrate()
        try:
            os.chmod(self.path, 0o600)   # personal details (and the API key if no keychain)
        except OSError:
            pass

    # --- schema -----------------------------------------------------------------
    def schema_version(self) -> int:
        return self._q("PRAGMA user_version")[0][0]

    def _migrate(self) -> None:
        version = self.schema_version()
        if version > len(MIGRATIONS):
            self.conn.close()
            raise SchemaTooNewError(
                f"{self.path} was written by a newer version of job-hunt-agent (database version {version}; this "
                f"version understands up to {len(MIGRATIONS)}). Nothing was changed. Update the app, or put back a "
                f"backup from {Path(self.path).parent / 'backups'}.")
        if version == len(MIGRATIONS):
            return
        existing = bool(self._q("SELECT COUNT(*) FROM sqlite_master")[0][0])
        if existing:
            self._backup(version)        # keep a copy before touching it
        for n in range(version, len(MIGRATIONS)):
            MIGRATIONS[n](self.conn)
            self.conn.execute(f"PRAGMA user_version = {n + 1}")
            self.conn.commit()
        log.info("database %s version %d", f"upgraded from version {version} to" if existing else "created at", len(MIGRATIONS))

    def _backup(self, version: int) -> Path:
        """Copy the whole database into backups/ next to it, then keep only the newest few."""
        folder = Path(self.path).parent / "backups"
        folder.mkdir(exist_ok=True)
        dest = folder / f"jobhunt-{datetime.now():%Y%m%d-%H%M%S-%f}-v{version}.db"
        copy = sqlite3.connect(dest)
        try:
            self.conn.backup(copy)
        finally:
            copy.close()
        os.chmod(dest, 0o600)
        for old in sorted(folder.glob("jobhunt-*.db"))[:-BACKUPS_KEPT]:
            old.unlink()
        return dest

    # --- documents --------------------------------------------------------------
    def get_doc(self, key: str, model: type[T]) -> T:
        rows = self._q("SELECT body FROM docs WHERE key=?", (key,))
        if not rows:
            return model()
        try:
            return parse_doc(model, rows[0]["body"], key)
        except DocError:
            with _lock:   # keep the raw text under a second key, so saving a new doc can't lose it
                self.conn.execute("INSERT INTO docs(key, body) VALUES(?, ?) ON CONFLICT(key) DO UPDATE "
                                  "SET body=excluded.body WHERE body != excluded.body",
                                  (key + ".unreadable", rows[0]["body"]))
                self.conn.commit()
            raise

    def put_doc(self, key: str, doc: BaseModel) -> None:
        with _lock:
            self.conn.execute("INSERT INTO docs(key, body) VALUES(?, ?) "
                              "ON CONFLICT(key) DO UPDATE SET body=excluded.body",
                              (key, doc.model_dump_json()))
            self.conn.commit()

    def profile(self) -> Profile:
        return self.get_doc("profile", Profile)

    def preferences(self) -> Preferences:
        return self.get_doc("preferences", Preferences)

    def settings(self) -> Settings:
        s = self.get_doc("settings", Settings)
        key = keystore.get()
        if key:
            s.api_key = key
        elif s.api_key and keystore.put(s.api_key):
            # A key saved before keychain support: move it out of the database.
            self.put_doc("settings", s.model_copy(update={"api_key": ""}))
        if not s.spend_cap_set and s.spend_cap_usd <= 0:
            s.spend_cap_usd = DEFAULT_SPEND_CAP_USD   # a 0 stored before caps had a default was never a choice
        return s

    def put_settings(self, s: Settings) -> None:
        stored = keystore.put(s.api_key)
        self.put_doc("settings", s.model_copy(update={"api_key": ""}) if stored else s)

    # --- jobs -------------------------------------------------------------------
    def _q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with _lock:
            return self.conn.execute(sql, args).fetchall()

    def has_job(self, job_id: str) -> bool:
        return bool(self._q("SELECT 1 FROM jobs WHERE id=?", (job_id,)))

    def insert_job(self, row: dict) -> None:
        now = time.time()
        with _lock:
            self.conn.execute(
                "INSERT OR IGNORE INTO jobs(id, company, title, location, url, source, age_days, "
                "first_seen, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (row["id"], row["company"], row["title"], row.get("location", ""),
                 row.get("url", ""), row.get("source", ""), row.get("age_days"), now, now))
            self.conn.commit()

    def update_job(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        for k in ("score_detail", "package", "outreach"):
            if k in fields and not isinstance(fields[k], (str, type(None))):
                fields[k] = json.dumps(fields[k])
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        with _lock:
            self.conn.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))
            self.conn.commit()

    def job(self, job_id: str) -> Optional[dict]:
        rows = self._q("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not rows:
            return None
        d = _row(rows[0])
        d["cost"] = self.job_cost(job_id)
        return d

    def jobs(self, statuses: Optional[list[str]] = None, limit: int = 500) -> list[dict]:
        q, args = "SELECT * FROM jobs", []
        if statuses:
            q += f" WHERE status IN ({','.join('?' * len(statuses))})"
            args = statuses
        q += " ORDER BY COALESCE(score, -1) DESC, first_seen DESC LIMIT ?"
        return [_row(r) for r in self._q(q, (*args, limit))]

    def scorable(self, max_attempts: int, limit: int = 60) -> list[dict]:
        """New roles that have not used up their scoring attempts, newest first."""
        return [_row(r) for r in self._q("SELECT * FROM jobs WHERE status='new' AND score_attempts < ? "
                                         "ORDER BY first_seen DESC LIMIT ?", (max_attempts, limit))]

    def tracked_pairs(self) -> list[tuple[str, str]]:
        """(company, title) of everything already drafted or applied — used for dedup."""
        rows = self._q("SELECT company, title FROM jobs WHERE status IN "
                       "('drafting','drafted','applied','interviewing','offer','rejected')")
        return [(r["company"], r["title"]) for r in rows]

    def counts(self) -> dict[str, int]:
        return {r["status"]: r["n"] for r in self._q("SELECT status, COUNT(*) n FROM jobs GROUP BY status")}

    def row_counts(self) -> dict[str, int]:
        return {t: self._q(f"SELECT COUNT(*) FROM {t}")[0][0] for t in ("jobs", "runs", "usage", "docs")}

    def recap(self, review_threshold: int) -> dict:
        """Season stats for the shareable recap card."""
        q = lambda sql, *a: self._q(sql, a)[0][0]
        best = self._q("SELECT company, title, score FROM jobs WHERE score IS NOT NULL ORDER BY score DESC LIMIT 1")
        applied = [r["company"] for r in self._q(
            "SELECT DISTINCT company FROM jobs WHERE applied_at IS NOT NULL OR status IN "
            "('applied','interviewing','offer','rejected') ORDER BY COALESCE(applied_at, updated_at)")]
        return {
            "since": q("SELECT MIN(first_seen) FROM jobs"),
            "roles_found": q("SELECT COUNT(*) FROM jobs"),
            "scored": q("SELECT COUNT(*) FROM jobs WHERE score IS NOT NULL"),
            "good_fits": q("SELECT COUNT(*) FROM jobs WHERE score >= ?", review_threshold),
            "packages": q("SELECT COUNT(*) FROM jobs WHERE package IS NOT NULL"),
            "applied": len(applied),
            "interviews": q("SELECT COUNT(*) FROM jobs WHERE status IN ('interviewing','offer')"),
            "offers": q("SELECT COUNT(*) FROM jobs WHERE status = 'offer'"),
            "spend": round(self.spend_since(0), 2),
            "best": dict(best[0]) if best else None,
            "companies_applied": applied,
        }

    # --- usage ------------------------------------------------------------------
    def log_usage(self, job_id: Optional[str], kind: str, model: str, u: dict,
                  cost: Optional[float]) -> None:
        with _lock:
            self.conn.execute(
                "INSERT INTO usage(ts, job_id, kind, model, input_tokens, output_tokens, cache_write, "
                "cache_read, cost) VALUES(?,?,?,?,?,?,?,?,?)",
                (time.time(), job_id, kind, model, u.get("input_tokens", 0), u.get("output_tokens", 0),
                 u.get("cache_write", 0), u.get("cache_read", 0), cost))
            self.conn.commit()

    def spend_since(self, ts: float) -> float:
        return self._q("SELECT COALESCE(SUM(cost), 0) c FROM usage WHERE ts >= ?", (ts,))[0]["c"]

    def cap_window_start(self, per: str) -> float:
        """Where the spend-cap window begins: local midnight, or the latest run's start if that is later."""
        start = local_midnight()
        if per == "run":
            start = max(start, self._q("SELECT COALESCE(MAX(started), 0) s FROM runs")[0]["s"])
        return start

    def spent_in_window(self, per: str) -> float:
        return self.spend_since(self.cap_window_start(per))

    def _estimated(self, where: str = "1", args: tuple = ()) -> bool:
        """True if any of these calls used a model with no listed price (so its cost is a guess)."""
        return any(not price_known(r["model"]) for r in self._q(f"SELECT DISTINCT model FROM usage WHERE {where}", args))

    def job_cost(self, job_id: str) -> dict:
        rows = self._q("SELECT kind, COALESCE(SUM(cost), 0) c FROM usage WHERE job_id=? GROUP BY kind", (job_id,))
        by = {r["kind"]: round(r["c"], 4) for r in rows}
        return {"total": round(sum(by.values()), 4), "by_kind": by, "estimated": self._estimated("job_id=?", (job_id,))}

    def usage_summary(self) -> dict:
        now = time.time()
        rows = self._q("SELECT kind, COUNT(*) n, COALESCE(SUM(cost), 0) c FROM usage "
                       "WHERE ts >= ? GROUP BY kind", (now - 30 * 86400,))
        return {
            "today": round(self.spend_since(local_midnight(now)), 4),
            "last_30_days": round(self.spend_since(now - 30 * 86400), 4),
            "all_time": round(self.spend_since(0), 4),
            "by_kind_30d": {r["kind"]: {"calls": r["n"], "cost": round(r["c"], 4)} for r in rows},
            "estimated": self._estimated(),
        }

    # --- runs -------------------------------------------------------------------
    def start_run(self, mode: str = "quick") -> int:
        with _lock:
            cur = self.conn.execute("INSERT INTO runs(started, mode) VALUES(?, ?)", (time.time(), mode))
            self.conn.commit()
            return cur.lastrowid

    def finish_run(self, run_id: int, summary: dict) -> None:
        started = self._q("SELECT started FROM runs WHERE id=?", (run_id,))[0]["started"]
        summary = {**summary, "cost": round(self.spend_since(started), 4)}
        with _lock:
            self.conn.execute("UPDATE runs SET finished=?, summary=? WHERE id=?",
                              (time.time(), json.dumps(summary), run_id))
            self.conn.commit()

    def last_run(self) -> Optional[dict]:
        return self.run()

    def run(self, run_id: Optional[int] = None) -> Optional[dict]:
        """One run by id, or the latest."""
        rows = (self._q("SELECT * FROM runs WHERE id=?", (run_id,)) if run_id is not None
                else self._q("SELECT * FROM runs ORDER BY id DESC LIMIT 1"))
        if not rows:
            return None
        d = dict(rows[0])
        d["summary"] = json.loads(d["summary"]) if d["summary"] else None
        return d

    # --- agent trace ------------------------------------------------------------
    def add_event(self, run_id: int, agent: str, type: str, summary: str, job_id: Optional[str] = None,
                  cost: float = 0.0) -> int:
        """Append one event; returns its sequence number within the run."""
        with _lock:
            seq = self.conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM run_events WHERE run_id=?", (run_id,)).fetchone()[0]
            self.conn.execute("INSERT INTO run_events(run_id, seq, ts, agent, job_id, type, summary, cost) "
                              "VALUES(?,?,?,?,?,?,?,?)", (run_id, seq, time.time(), agent, job_id, type, summary, cost))
            self.conn.commit()
            return seq

    def events(self, run_id: int, after: int = 0, limit: int = 500) -> list[dict]:
        """A run's events with seq > after, oldest first."""
        return [dict(r) for r in self._q("SELECT * FROM run_events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
                                         (run_id, after, limit))]

    def job_events(self, job_id: str, after: int = 0, limit: int = 500) -> list[dict]:
        """Every event about one role, in or out of a run, with id > after, oldest first."""
        return [dict(r) for r in self._q("SELECT * FROM run_events WHERE job_id=? AND id>? ORDER BY id LIMIT ?",
                                         (job_id, after, limit))]

    def agent_counts(self, run_id: int) -> dict[str, dict[str, int]]:
        """{agent: {event type: count}} for a run."""
        out: dict[str, dict[str, int]] = {}
        for r in self._q("SELECT agent, type, COUNT(*) n FROM run_events WHERE run_id=? GROUP BY agent, type", (run_id,)):
            out.setdefault(r["agent"], {})[r["type"]] = r["n"]
        return out

    def agent_costs(self, start: float, end: Optional[float] = None) -> dict[str, float]:
        """{agent: USD} spent by agent calls in a time window."""
        rows = self._q("SELECT kind, COALESCE(SUM(cost), 0) c FROM usage WHERE kind LIKE 'agent:%' AND ts >= ? AND ts <= ? "
                       "GROUP BY kind", (start, end if end is not None else time.time() + 1))
        return {r["kind"].split(":", 1)[1]: round(r["c"], 4) for r in rows}

    def prune_events(self) -> None:
        """Keep the trace of the newest runs, and a month of agent work done outside runs."""
        with _lock:
            self.conn.execute("DELETE FROM run_events WHERE run_id > 0 AND run_id <= "
                              "(SELECT COALESCE(MAX(id), 0) FROM runs) - ?", (EVENT_RUNS_KEPT,))
            self.conn.execute("DELETE FROM run_events WHERE run_id = 0 AND ts < ?", (time.time() - 30 * 86400,))
            self.conn.commit()

    def positions(self) -> list[dict]:
        """id, company, title and status of every role, for duplicate checks."""
        return [dict(r) for r in self._q("SELECT id, company, title, status FROM jobs")]


def local_midnight(now: Optional[float] = None) -> float:
    return time.mktime(time.localtime(time.time() if now is None else now)[:3] + (0, 0, 0, 0, 0, -1))


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    for k in ("score_detail", "package", "outreach"):
        if d.get(k):
            d[k] = json.loads(d[k])
    return d
