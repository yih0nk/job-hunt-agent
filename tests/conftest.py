import os
import tempfile

import pytest

# Set before anything imports jobhunt.server (it opens its Store on import): tests never use the real data dir.
os.environ["JOBHUNT_HOME"] = tempfile.mkdtemp(prefix="jobhunt-tests-")
os.environ["JOBHUNT_KEYRING"] = "0"

from jobhunt.models import Bullet, Entry, Profile, SkillGroup  # noqa: E402
from jobhunt.store import Store  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_keychain(monkeypatch):
    """Tests never touch the developer's real OS keychain."""
    monkeypatch.setenv("JOBHUNT_KEYRING", "0")
    from jobhunt import keystore
    keystore._cache.clear()


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBHUNT_HOME", str(tmp_path))
    return Store(tmp_path / "t.db")


@pytest.fixture
def profile():
    return Profile(
        name="Alex Rivera", email="a@x.com", work_authorization="US citizen",
        skills=[SkillGroup(name="Languages", items=["Go", "Python"])],
        experience=[Entry(id="e1", kind="work", title="SWE Intern", org="Acme",
                          bullets=[Bullet(id="b1", text="Cut latency 40% with a cache"),
                                   Bullet(id="b2", text="Built a Go billing service")])])
