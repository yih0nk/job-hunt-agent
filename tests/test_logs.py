"""Logging and the diagnostics bundle: useful to a maintainer, with no secrets and no personal text."""
import logging
import logging.handlers
import threading
import time

import pytest

from fakes import fit, mock_client
from jobhunt import llm, logs, pipeline
from jobhunt.models import Preferences, Settings, Source

KEY = "sk-ant-api03-AbCdEf0123456789_-xyz"


@pytest.fixture
def logfile(tmp_path):
    path = logs.setup(tmp_path)
    yield path
    logs.setup()                                      # back to the session's own data dir


def _text(path):
    for h in logging.getLogger("jobhunt").handlers:
        h.flush()
    return path.read_text()


def test_log_file_lives_in_the_data_dir_and_rotates(logfile, tmp_path):
    assert logfile == tmp_path / "logs" / "jobhunt.log"
    handlers = logging.getLogger("jobhunt").handlers
    files = [h for h in handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
    assert len(files) == 1 and files[0].maxBytes == logs.MAX_BYTES and files[0].backupCount == logs.BACKUPS
    logs.setup(tmp_path)                              # set up twice: still one file handler and one stderr handler
    assert len(logging.getLogger("jobhunt").handlers) == len(handlers) == 2
    logging.getLogger("jobhunt.x").info("hello")
    assert _text(logfile).count("hello") == 1


def test_secrets_never_reach_the_log(logfile, capsys):
    logs.hide("launch-token-1234567890")
    log = logging.getLogger("jobhunt.test")
    log.info("key %s", KEY)
    log.warning("headers {'Authorization': 'Bearer abc.def.ghi', 'x-api-key': 'plainkey123', 'X-Jobhunt-Token': 'tok999'}")
    log.info("GET /api/jobs/j1/resume.pdf?t=launch-token-1234567890&page=2 and x-jobhunt-token=another-token")
    log.info("api_key=%s authorization: Basic dXNlcjpwYXNz", "not-an-sk-key-000")
    try:
        raise RuntimeError(f"upstream said x-api-key: {KEY}")
    except RuntimeError:
        log.exception("call failed with %s", "launch-token-1234567890")
    for out in (_text(logfile), capsys.readouterr().err):          # the file and stderr get the same scrubbing
        for secret in (KEY, "sk-ant", "abc.def.ghi", "plainkey123", "tok999", "launch-token-1234567890",
                       "another-token", "not-an-sk-key-000", "dXNlcjpwYXNz"):
            assert secret not in out
        assert out.count(logs.HIDDEN) >= 9 and "page=2" in out and "RuntimeError" in out and "Traceback" in out


def test_validation_errors_do_not_echo_the_data(logfile):
    from jobhunt.models import Profile
    doc = {"name": "Alex Rivera", "experience": "I worked at Acme for 3 years"}
    try:
        Profile.model_validate(doc)
    except Exception as e:
        logging.getLogger("jobhunt.test").warning("bad doc: %s", e, exc_info=True)
    out = _text(logfile)
    assert "experience" in out and "Acme" not in out and "worked" not in out


def test_one_line_per_llm_call_without_any_text(logfile, monkeypatch, store, profile):
    store.put_doc("profile", profile)
    store.put_settings(Settings(api_key=KEY))
    store.insert_job({"id": "j1", "company": "Acme", "title": "SWE Intern"})
    store.update_job("j1", description="We need a Go engineer who loves billing systems")
    pipeline.attach(store)
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(fit(80), [], usage={"input_tokens": 1200, "output_tokens": 300}))
    pipeline.score_one(store, "j1")
    lines = [l for l in _text(logfile).splitlines() if "llm call" in l]
    assert len(lines) == 1
    assert "kind=score" in lines[0] and "model=claude-sonnet-5" in lines[0] and "input=1200" in lines[0]
    assert "output=300" in lines[0] and "cost_usd=0.0054" in lines[0]            # 1200 x $2 + 300 x $10 per MTok
    out = _text(logfile)
    for private in ("Alex", "Rivera", "a@x.com", "Cut latency", "billing", "Go engineer", "Acme", KEY):
        assert private not in out


def test_unknown_model_cost_is_marked_as_an_estimate_in_the_log(logfile):
    llm._note("score", "claude-next-9", {"input_tokens": 1, "output_tokens": 1, "cache_write": 0, "cache_read": 0}, 0.1)
    llm._note("score", "local:qwen3", {"input_tokens": 1, "output_tokens": 1, "cache_write": 0, "cache_read": 0}, 0.0)
    out = _text(logfile).splitlines()
    assert "(estimate: unknown model)" in out[0] and "estimate" not in out[1] and "cost_usd=0.0000" in out[1]


def test_a_failing_usage_hook_is_logged_not_hidden(logfile, monkeypatch):
    monkeypatch.setattr(llm, "usage_hook", lambda *a: 1 / 0)
    llm._note("score", "claude-sonnet-5", {"input_tokens": 1, "output_tokens": 1, "cache_write": 0, "cache_read": 0}, 0.1)
    out = _text(logfile)
    assert "could not record usage for a score call" in out and "ZeroDivisionError" in out


def test_one_line_per_run_with_counts_only(logfile, monkeypatch, store, profile):
    store.put_doc("profile", profile)
    store.put_settings(Settings(api_key=KEY))
    store.put_doc("preferences", Preferences(sources=[Source(kind="greenhouse", board="acme", name="Acme Corp"),
                                                      Source(kind="lever", board="globex", name="Globex")]))
    def fetch(src):
        if src.board == "globex":
            raise OSError("connection reset")
        return [{"company": "Acme Corp", "title": "Software Engineer Intern", "url": "https://x.test/1", "location": "Remote"}]
    monkeypatch.setattr(pipeline, "fetch_source", fetch)
    monkeypatch.setattr(pipeline.jd, "fetch_posting", lambda *a, **k: {"text": "", "url": ""})
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(fit(80), []))
    pipeline.attach(store)
    pipeline.run(store)
    out = _text(logfile)
    runs = [l for l in out.splitlines() if "finished" in l and "run " in l]
    assert len(runs) == 1 and "'scanned': 1" in runs[0] and "'source_errors': 1" in runs[0] and "'scored'" in runs[0]
    assert "source failed kind=lever name=Globex: OSError: connection reset" in out
    assert "Software Engineer Intern" not in out and "Alex" not in out


def test_scheduler_and_rescore_failures_are_logged(logfile, monkeypatch, api, store):
    from jobhunt import server

    class Once:                                        # lets the scheduler loop run exactly one tick
        n = 0
        def wait(self, _seconds):
            self.n += 1
            return self.n > 1
    monkeypatch.setattr(server, "run_due", lambda *a: 1 / 0)
    server._scheduler(Once())
    assert "scheduled run check failed" in _text(logfile) and "ZeroDivisionError" in _text(logfile)

    store.put_settings(Settings(api_key=KEY))
    store.insert_job({"id": "j1", "company": "Acme", "title": "SWE"})
    done = threading.Event()
    def boom(_store, jid):
        done.set()
        raise KeyError("fit")
    monkeypatch.setattr(pipeline, "score_one", boom)
    assert api.post("/api/jobs/rescore", json={"ids": ["j1"]}).json() == {"started": 1}
    assert done.wait(5)
    deadline = time.time() + 5
    while "re-scoring job j1 failed" not in _text(logfile) and time.time() < deadline:
        time.sleep(0.01)
    assert "re-scoring job j1 failed: KeyError" in _text(logfile)


def test_diagnostics_needs_the_token(api):
    from starlette.testclient import TestClient
    from jobhunt import server
    bare = TestClient(server.app, base_url="http://127.0.0.1")
    assert bare.get("/api/diagnostics").status_code == 401


def test_diagnostics_bundle_has_no_key_and_no_profile_text(logfile, monkeypatch, api, store, profile):
    from jobhunt import __version__, server
    profile.email, profile.phone = "alex@example.com", "555-0100"
    store.put_doc("profile", profile)
    store.put_settings(Settings(api_key=KEY, local_url="http://me:hunter2@localhost:11434"))
    store.insert_job({"id": "j1", "company": "Acme", "title": "SWE Intern"})
    store.update_job("j1", description="We need a Go engineer who loves billing systems")
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(fit(80), []))
    pipeline.score_one(store, "j1")
    logging.getLogger("jobhunt.test").error("request with x-api-key: %s and token %s failed", KEY, server.TOKEN)
    r = api.get("/api/diagnostics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    body = r.text
    assert f"app version: {__version__}" in body and "python: 3." in body and "os: " in body
    assert f"database version: {store.schema_version()}" in body
    assert "anthropic key: set" in body and "spend_cap_usd: 5.0" in body and "model: claude-opus-5" in body
    assert "jobs: 1" in body and "usage: 1" in body and "jobs by status: review 1" in body
    assert "llm call kind=score" in body and "request with x-api-key: [redacted]" in body
    for private in (KEY, "sk-ant", server.TOKEN, "hunter2", "Alex", "Rivera", "alex@example.com", "555-0100",
                    "Cut latency", "billing", "Go engineer", "Acme"):
        assert private not in body
    store.put_settings(Settings())
    assert "anthropic key: not set" in api.get("/api/diagnostics").text


def test_diagnostics_keeps_only_the_last_300_log_lines(logfile, api):
    for n in range(400):
        logging.getLogger("jobhunt.test").info("line %03d", n)
    body = api.get("/api/diagnostics").text
    assert "line 399" in body and "line 100" in body and "line 099" not in body
