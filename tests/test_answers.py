"""Saving answers the user edited in the review screen."""
import pytest

from jobhunt.store import Store

ANSWERS = {"answers": [{"question": "Why Acme?", "answer": "Drafted answer.", "source": "drafted"},
                       {"question": "Work authorization?", "answer": "US citizen", "source": "learned"}],
           "gaps": ["Expected salary?"]}
PACKAGE = {"created": 1.0, "resolved_url": "", "pdf": "/nowhere/resume.pdf", "pages": 1, "questions_source": "generic",
           "tailored": {"headline": "", "entries": [], "skills": [], "notes": [], "warnings": []}, "answers": ANSWERS}


@pytest.fixture
def drafted(store):
    store.insert_job({"id": "j1", "company": "Acme", "title": "SWE Intern"})
    store.update_job("j1", package=PACKAGE, status="drafted")


def test_edited_answers_round_trip(api, store, drafted, tmp_path):
    edited = {"answers": [{"question": "Why Acme?", "answer": "My own words, with \"quotes\" and a\nline break.", "source": "drafted"}],
              "gaps": []}
    r = api.put("/api/jobs/j1/answers", json=edited)
    assert r.status_code == 200
    assert r.json() == api.get("/api/jobs/j1").json() == store.job("j1")           # same shape as its neighbours
    pkg = r.json()["package"]
    assert pkg["answers"] == edited and r.json()["status"] == "drafted"
    assert {k: v for k, v in pkg.items() if k != "answers"} == {k: v for k, v in PACKAGE.items() if k != "answers"}
    assert Store(store.path).job("j1")["package"]["answers"] == edited              # on disk, not just in memory


def test_fields_the_model_does_not_know_are_dropped(api, drafted):
    r = api.put("/api/jobs/j1/answers", json={**ANSWERS, "pdf": "/etc/passwd", "answers": [{**ANSWERS["answers"][0], "x": 1}]})
    assert r.status_code == 200
    assert r.json()["package"]["answers"] == {"answers": [ANSWERS["answers"][0]], "gaps": ANSWERS["gaps"]}
    assert r.json()["package"]["pdf"] == PACKAGE["pdf"]


def test_unknown_job_or_no_package_is_404(api, store):
    r = api.put("/api/jobs/nope/answers", json=ANSWERS)
    assert r.status_code == 404 and r.json() == {"detail": "No package for this job"}
    store.insert_job({"id": "j2", "company": "Acme", "title": "Not drafted yet"})
    assert api.put("/api/jobs/j2/answers", json=ANSWERS).status_code == 404
    assert store.job("j2")["package"] is None


@pytest.mark.parametrize("body", [
    {"answers": [{"question": "Why?", "answer": "x", "source": "drafted"}]},                       # gaps missing
    {"answers": "all of them", "gaps": []},
    {"answers": [{"question": "Why?", "answer": "x", "source": "made up"}], "gaps": []},          # not a known source
    {"answers": [{"question": "Why?", "source": "drafted"}], "gaps": []},                         # answer missing
    {"answers": [], "gaps": [{"not": "a string"}]},
    ["not", "an", "object"],
])
def test_malformed_body_is_rejected_and_nothing_changes(api, store, drafted, body):
    r = api.put("/api/jobs/j1/answers", json=body)
    assert r.status_code == 422 and isinstance(r.json()["detail"], list)
    assert store.job("j1")["package"]["answers"] == ANSWERS


def test_answers_need_the_token(api, drafted):
    from starlette.testclient import TestClient
    from jobhunt import server
    assert TestClient(server.app, base_url="http://127.0.0.1").put("/api/jobs/j1/answers", json=ANSWERS).status_code == 401
