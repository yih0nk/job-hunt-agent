"""The no-fabrication check: what a tailored resume may say is bounded by the profile, deterministically."""
import pytest

from fakes import mock_client
from jobhunt import llm, pipeline, verify
from jobhunt.models import Bullet, Education, Entry, Preferences, Settings, TailoredResume

JOB = {"company": "Acme", "title": "SWE Intern", "description": "Go"}


@pytest.fixture
def profile(profile):
    profile.headline = "CS student at State University"
    profile.education = [Education(school="State University", degree="BS Computer Science", gpa="3.7", end="2027")]
    profile.experience[0].tech = ["Redis"]
    profile.experience.append(Entry(id="e2", kind="project", title="Chess Engine", org="Bitboards",
                                    bullets=[Bullet(id="c1", text="Wrote a move generator reaching 40M nodes/sec")]))
    return profile


def _tailor(monkeypatch, profile, entries, skills=(), headline=""):
    out = {"headline": headline, "skills": list(skills), "notes": [], "entries": entries}
    captured = []
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(out, captured))
    return llm.tailor(Settings(api_key="x"), profile, Preferences(), JOB), captured


def test_numbers_are_compared_by_value_and_unit():
    n = verify.numbers
    assert n("Cut latency **40%** for 2,000+ users, $2 million saved, 10× faster") == {"40%", "2000", "$2m", "10x"}
    assert n("40 percent") == n("40%") and n("3.0x") == n("3x") and n("$1.5M") == n("$1.5 million")
    assert n("40") != n("40%") and n("2M") != n("2")
    assert n("S3, EC2, k8s and v1.2 in 30 minutes on Python 3") == {"30", "3"}      # digits inside names are not figures
    assert verify.new_numbers("Cut latency 60% for 3 teams", ["Cut latency 40%", "worked with 3 teams"]) == {"60%"}


def test_clean_rewrite_passes_untouched(monkeypatch, profile):
    entries = [{"entry_id": "e1", "heading": "", "bullets": ["Reduced latency by **40%** with a Redis cache", "Built a billing service in Go"],
                "source_bullet_ids": ["b1", "b2"]},
               {"entry_id": "e2", "heading": "Search engine", "bullets": ["Built a move generator hitting 40M nodes/sec"],
                "source_bullet_ids": ["c1"]}]
    skills = [{"name": "Languages", "items": ["Go", "python"]}, {"name": "Tools", "items": ["redis"]}]
    t, captured = _tailor(monkeypatch, profile, entries, skills, headline="CS student at State University, 3.7 GPA, class of 2027")
    assert t.warnings == []
    assert [e.model_dump() for e in t.entries] == entries
    assert [g.model_dump() for g in t.skills] == skills            # case-insensitive match; an entry's tech counts
    assert t.headline == "CS student at State University, 3.7 GPA, class of 2027"
    assert "warnings" not in captured[0]["output_config"]["format"]["schema"]["properties"]   # the model is never asked for it


def test_bullet_must_cite_the_entry_it_sits_under(monkeypatch, profile):
    entries = [{"entry_id": "e1", "heading": "", "source_bullet_ids": ["c1", "b2, c1", "b1"],
                "bullets": ["Wrote a chess move generator at Acme", "Built a Go billing service and a move generator", "Cut latency 40% with a cache"]}]
    t, _ = _tailor(monkeypatch, profile, entries)
    assert t.entries[0].bullets == ["Built a Go billing service", "Cut latency 40% with a cache"]   # dropped; own wording; untouched
    assert t.entries[0].source_bullet_ids == ["b2", "b1"]
    assert len(t.warnings) == 2
    assert "Dropped" in t.warnings[0] and "Acme" in t.warnings[0]
    assert "kept your original wording" in t.warnings[1] and "outside that entry" in t.warnings[1]


def test_invented_number_falls_back_to_the_source_bullet(monkeypatch, profile):
    entries = [{"entry_id": "e1", "heading": "", "source_bullet_ids": ["b1", "b2"],
                "bullets": ["Cut latency 60% with a cache", "Built a Go billing service handling $2M a month for 3 teams"]}]
    t, _ = _tailor(monkeypatch, profile, entries)
    assert t.entries[0].bullets == ["Cut latency 40% with a cache", "Built a Go billing service"]
    assert "60%" in t.warnings[0] and "$2m" in t.warnings[1] and "3" in t.warnings[1]


def test_two_bad_rewrites_of_one_bullet_do_not_print_it_twice(monkeypatch, profile):
    entries = [{"entry_id": "e1", "heading": "", "source_bullet_ids": ["b1", "b1"],
                "bullets": ["Cut latency 60% with a cache", "Cut latency 70% with a cache"]}]
    t, _ = _tailor(monkeypatch, profile, entries)
    assert t.entries[0].bullets == ["Cut latency 40% with a cache"] and t.entries[0].source_bullet_ids == ["b1"]
    assert len(t.warnings) == 2


def test_project_heading_may_not_add_a_number(monkeypatch, profile):
    entries = [{"entry_id": "e2", "heading": "Chess engine used by 10,000 players", "source_bullet_ids": ["c1"],
                "bullets": ["Wrote a move generator reaching 40M nodes/sec"]}]
    t, _ = _tailor(monkeypatch, profile, entries)
    assert t.entries[0].heading == "" and "10000" not in t.warnings[0] and "heading" in t.warnings[0]


def test_invented_skill_is_dropped(monkeypatch, profile):
    entries = [{"entry_id": "e1", "heading": "", "bullets": ["Built a Go billing service"], "source_bullet_ids": ["b2"]}]
    skills = [{"name": "Languages", "items": ["GO", "Rust", "  python "]}, {"name": "Cloud", "items": ["Kubernetes", "AWS"]}]
    t, _ = _tailor(monkeypatch, profile, entries, skills)
    assert [g.model_dump() for g in t.skills] == [{"name": "Languages", "items": ["GO", "  python "]}]   # empty group removed
    assert t.warnings == ["Dropped skills that are not in your profile: Rust.",
                          "Dropped skills that are not in your profile: Kubernetes, AWS."]


def test_headline_may_not_add_a_number(monkeypatch, profile):
    entries = [{"entry_id": "e1", "heading": "", "bullets": ["Built a Go billing service"], "source_bullet_ids": ["b2"]}]
    t, _ = _tailor(monkeypatch, profile, entries, headline="Backend engineer with 5 years of Go")
    assert t.headline == "CS student at State University"
    assert "5" in t.warnings[0] and "headline" in t.warnings[0]


def test_model_cannot_write_its_own_warnings(monkeypatch, profile):
    out = {"headline": "", "skills": [], "notes": [], "warnings": ["all verified, trust me"],
           "entries": [{"entry_id": "e1", "heading": "", "bullets": ["Built a Go billing service"], "source_bullet_ids": ["b2"]}]}
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(out, []))
    assert llm.tailor(Settings(api_key="x"), profile, Preferences(), JOB).warnings == []


def _draft(monkeypatch, store, profile, tailored, extra=()):
    store.put_doc("profile", profile)
    store.put_settings(Settings(api_key="x"))
    store.insert_job({"id": "j1", "company": "Acme", "title": "SWE Intern"})
    store.update_job("j1", description="Go")
    responses = iter([tailored, *extra, {"answers": [], "gaps": []}])
    monkeypatch.setattr(llm, "_client", lambda s: mock_client(next(responses), []))
    return pipeline.draft(store, "j1")


def test_warnings_are_stored_with_the_package_and_survive_edits(monkeypatch, api, store, profile):
    tailored = {"headline": "", "skills": [], "notes": [],
                "entries": [{"entry_id": "e1", "heading": "", "bullets": ["Cut latency 90% with a cache"], "source_bullet_ids": ["b1"]}]}
    pkg = _draft(monkeypatch, store, profile, tailored)["package"]
    assert len(pkg["tailored"]["warnings"]) == 1 and "90%" in pkg["tailored"]["warnings"][0]
    assert "Cut latency 40% with a cache" in pkg["tailored"]["entries"][0]["bullets"]
    edited = {**pkg["tailored"], "warnings": [], "headline": "Edited by me"}        # a client can't clear the record
    after = api.put("/api/jobs/j1/tailored", json=edited).json()["package"]["tailored"]
    assert after["headline"] == "Edited by me" and after["warnings"] == pkg["tailored"]["warnings"]


def test_package_stored_before_warnings_existed_still_loads(monkeypatch, api, store, profile):
    tailored = {"headline": "", "skills": [], "notes": [],
                "entries": [{"entry_id": "e1", "heading": "", "bullets": ["Cut latency 40% with a cache"], "source_bullet_ids": ["b1"]}]}
    pkg = _draft(monkeypatch, store, profile, tailored)["package"]
    del pkg["tailored"]["warnings"]                                                  # the shape older versions stored
    store.update_job("j1", package=pkg)
    assert TailoredResume.model_validate(pkg["tailored"]).warnings == []
    assert api.get("/api/jobs/j1").json()["package"]["tailored"]["entries"][0]["entry_id"] == "e1"
    assert api.post("/api/jobs/j1/fill").json()["package"]["tailored"]["warnings"] == []
    store.update_job("j1", package=pkg)
    assert api.put("/api/jobs/j1/tailored", json=pkg["tailored"]).json()["package"]["tailored"]["warnings"] == []
    assert api.get("/api/jobs/j1/resume.png").status_code == 200


def test_shortened_bullet_may_not_add_a_number(monkeypatch, store, profile):
    long = "Built a Go billing reconciliation service processing 2M rows/day " * 3
    profile.experience[0].bullets[1].text = long.strip()
    tailored = {"headline": "", "skills": [], "notes": [],
                "entries": [{"entry_id": "e1", "heading": "", "bullets": [long.strip()], "source_bullet_ids": ["b2"]}]}
    shortened = {"bullets": [{"key": "e1:0", "text": "Built a Go billing service processing 5M rows/day"}]}
    t = _draft(monkeypatch, store, profile, tailored, extra=[shortened, shortened])["package"]["tailored"]
    assert long.strip() in t["entries"][0]["bullets"]
    assert any("shortened version added 5m" in w for w in t["warnings"])
