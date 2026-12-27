"""net.py: only plain http(s) to public addresses, on every hop, with a capped body. No real network."""
import http.server
import json
import socket
import threading
import urllib.error
import urllib.request

import pytest

from fakes import FakeHTTP, fake_dns
from jobhunt import llm, logos, net, pipeline
from jobhunt.models import Preferences, Settings, Source

PUBLIC = "93.184.216.34"
_real_connect = socket.create_connection


@pytest.fixture(autouse=True)
def _direct(monkeypatch):
    """No system proxy, and any attempt to dial a real socket fails the test."""
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: pytest.fail(f"dialed {a[0]}"))


def _serve(monkeypatch, routes):
    fake = FakeHTTP(routes)
    monkeypatch.setattr(net, "_transport", lambda: [fake])
    return fake


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/x", "data:text/plain,hi",
                                 "gopher://example.com/", "example.com/jobs", ""])
def test_only_http_and_https(url):
    for call in (net.fetch, net.fetch_json, net.final_url, lambda u: net.fetch_json_post(u, {})):
        with pytest.raises(ValueError) as e:      # BlockedURLError, or urllib's "unknown url type" for a bare string
            call(url)
        assert isinstance(e.value, net.BlockedURLError) or "unknown url type" in str(e.value)
    with pytest.raises(net.BlockedURLError):
        net.check_url(url)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8000/admin", "http://localhost/", "http://10.0.0.5/", "http://172.16.0.1/",
    "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data/", "http://100.64.0.1/",
    "http://0.0.0.0/", "http://224.0.0.1/", "http://240.0.0.1/", "https://[::1]/", "http://[::]/",
    "http://[fe80::1]/", "http://[fc00::1]/", "http://[ff02::1]/", "http://[::ffff:127.0.0.1]/",
    "http://[::ffff:10.0.0.1]/", "http://2130706433/", "http://127.1/", "http://user@127.0.0.1/"])
def test_non_public_addresses_are_blocked(url):
    for call in (net.fetch, net.fetch_json, net.final_url, lambda u: net.fetch_json_post(u, {})):
        with pytest.raises(net.BlockedURLError):
            call(url)


def test_hostname_that_resolves_to_a_private_address_is_blocked(monkeypatch):
    fake_dns(monkeypatch, {"intranet.example.com": ["10.1.2.3"], "mixed.example.com": [PUBLIC, "127.0.0.1"]})
    for host in ("intranet.example.com", "mixed.example.com"):      # one bad record is enough
        with pytest.raises(net.BlockedURLError):
            net.fetch(f"https://{host}/jobs")


def test_normal_fetch_post_and_final_url(monkeypatch):
    fake_dns(monkeypatch, {"jobs.example.com": [PUBLIC], "ats.example.com": [PUBLIC]})
    fake = _serve(monkeypatch, {
        "https://jobs.example.com/a": (200, {}, b'{"jobs": [1]}'),
        "https://jobs.example.com/go": (302, {"Location": "https://ats.example.com/posting"}, b""),
        "https://ats.example.com/posting": (200, {}, b"<p>hello</p>")})
    assert net.fetch("https://jobs.example.com/a") == '{"jobs": [1]}'
    assert net.fetch_json("https://jobs.example.com/a") == {"jobs": [1]}
    assert net.fetch_json_post("https://jobs.example.com/a", {"offset": 0}) == {"jobs": [1]}
    assert fake.seen[-1].get_method() == "POST" and json.loads(fake.seen[-1].data) == {"offset": 0}
    assert net.final_url("https://jobs.example.com/go") == "https://ats.example.com/posting"
    assert net.fetch("https://jobs.example.com/go") == "<p>hello</p>"


@pytest.mark.parametrize("target", ["http://169.254.169.254/latest/meta-data/", "http://127.0.0.1:11434/api/tags",
                                    "http://intranet.example.com/", "ftp://example.com/x"])
def test_redirect_to_a_blocked_address_is_refused(monkeypatch, target):
    fake_dns(monkeypatch, {"jobs.example.com": [PUBLIC], "intranet.example.com": ["192.168.0.9"]})
    fake = _serve(monkeypatch, {"http://jobs.example.com/go": (302, {"Location": target}, b"")})
    for call in (net.fetch, net.final_url):
        with pytest.raises(net.BlockedURLError):
            call("http://jobs.example.com/go")
    assert [r.full_url for r in fake.seen] == ["http://jobs.example.com/go"] * 2    # the second hop was never opened


def test_redirect_to_a_file_url_is_refused(monkeypatch):
    fake_dns(monkeypatch, {"jobs.example.com": [PUBLIC]})
    _serve(monkeypatch, {"http://jobs.example.com/go": (302, {"Location": "file:///etc/passwd"}, b"")})
    with pytest.raises(urllib.error.HTTPError, match="not allowed"):
        net.fetch("http://jobs.example.com/go")


def test_redirects_are_capped(monkeypatch):
    fake_dns(monkeypatch, {"jobs.example.com": [PUBLIC]})
    hop = lambda i: f"http://jobs.example.com/{i}"
    fake = _serve(monkeypatch, {hop(i): (302, {"Location": hop(i + 1)}, b"") for i in range(20)})
    with pytest.raises(urllib.error.HTTPError):
        net.fetch(hop(0))
    assert len(fake.seen) == net.MAX_REDIRECTS + 1


def test_oversized_body_is_refused(monkeypatch):
    fake_dns(monkeypatch, {"jobs.example.com": [PUBLIC]})
    monkeypatch.setattr(net, "MAX_BODY", 100)
    _serve(monkeypatch, {"http://jobs.example.com/ok": (200, {}, b"x" * 100),
                         "http://jobs.example.com/big": (200, {}, b"x" * 101)})
    assert len(net.fetch("http://jobs.example.com/ok")) == 100
    with pytest.raises(net.ResponseTooLargeError, match="jobs.example.com"):
        net.fetch("http://jobs.example.com/big")
    with pytest.raises(net.ResponseTooLargeError):
        net.fetch_json_post("http://jobs.example.com/big", {})


def test_connection_dials_the_checked_address_not_the_name(monkeypatch):
    fake_dns(monkeypatch, {"jobs.example.com": [PUBLIC]})
    dialed = []

    def refuse(address, *a, **kw):
        dialed.append(address)
        raise ConnectionRefusedError("test stops here")
    monkeypatch.setattr(socket, "create_connection", refuse)
    for scheme, port in (("http", 80), ("https", 443)):
        with pytest.raises(urllib.error.URLError):
            net.fetch(f"{scheme}://jobs.example.com/a")
        assert dialed[-1] == (PUBLIC, port)


def test_dns_rebinding_between_check_and_connect_is_blocked(monkeypatch):
    answers = iter([[PUBLIC], ["127.0.0.1"]])      # public for the URL check, loopback when connecting

    def getaddrinfo(host, port, *a, **kw):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in next(answers)]
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    with pytest.raises(net.BlockedURLError):
        net.fetch("http://rebind.example.com/")      # the autouse fixture fails the test if anything is dialed


def test_with_a_proxy_the_target_is_still_checked_and_the_proxy_is_dialed(monkeypatch):
    fake_dns(monkeypatch, {"jobs.example.com": [PUBLIC], "intranet.example.com": ["10.0.0.7"]})
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": "http://127.0.0.1:3128"})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: False)
    dialed = []

    def refuse(address, *a, **kw):
        dialed.append(address)
        raise ConnectionRefusedError("test stops here")
    monkeypatch.setattr(socket, "create_connection", refuse)
    with pytest.raises(net.BlockedURLError):
        net.fetch("http://intranet.example.com/")
    assert dialed == []
    with pytest.raises(urllib.error.URLError):
        net.fetch("http://jobs.example.com/a")
    assert dialed == [("127.0.0.1", 3128)]           # a local proxy is the user's own choice, not a blocked target


def test_logos_use_the_guarded_opener(monkeypatch):
    fake_dns(monkeypatch, {"acme.com": [PUBLIC]})
    _serve(monkeypatch, {"https://acme.com/": (200, {"content-type": "text/html"}, b"<html></html>")})
    assert logos._get("https://acme.com/")[0] == 200
    assert logos._get("http://169.254.169.254/latest/")[0] == 0     # blocked: reads as a miss, no crash
    assert logos._get("file:///etc/passwd") == (0, b"", "", "file:///etc/passwd")


def test_scan_survives_a_blocked_source(monkeypatch, store):
    fake_dns(monkeypatch, {"acme.com": [PUBLIC]})
    page = b'<script type="application/ld+json">{"@type":"JobPosting","title":"Software Engineer Intern"}</script>'
    _serve(monkeypatch, {"https://acme.com/careers": (200, {}, page)})
    store.put_doc("preferences", Preferences(sources=[
        Source(kind="careers_page", name="Hostile", url="http://127.0.0.1:8000/internal"),
        Source(kind="careers_page", name="Acme", url="https://acme.com/careers")]))
    counts = pipeline.scan(store)
    assert counts["new"] == 1 and len(counts["source_errors"]) == 1
    assert "Hostile" in counts["source_errors"][0] and "Blocked" in counts["source_errors"][0]


# --- the one loopback path: Ollama ----------------------------------------------------

class _Ollama(http.server.BaseHTTPRequestHandler):
    hits: list = []

    def do_GET(self):
        type(self).hits.append(self.path)
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/api/tags")
            self.end_headers()
            return
        body = json.dumps({"models": [{"name": "qwen3:14b"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def ollama(monkeypatch):
    monkeypatch.setattr(socket, "create_connection", _real_connect)   # this path dials a real loopback socket
    _Ollama.hits = []
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Ollama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()


def test_ollama_on_loopback_still_works(ollama):
    assert llm.local_models(Settings(local_url=ollama)) == ["qwen3:14b"]
    assert llm.local_models(Settings(local_url=ollama.replace("127.0.0.1", "localhost") + "/")) == ["qwen3:14b"]


def test_ollama_path_does_not_follow_redirects(ollama):
    with pytest.raises(urllib.error.HTTPError) as e:
        net.open_local(ollama + "/redirect")
    assert e.value.code == 302 and _Ollama.hits == ["/redirect"]


@pytest.mark.parametrize("url", ["http://192.168.1.20:11434", "http://169.254.169.254", "http://8.8.8.8:11434",
                                 "file:///etc/passwd", "localhost:11434", "not a url"])
def test_ollama_path_is_loopback_only(url):
    with pytest.raises(net.BlockedURLError):
        net.open_local(url + "/api/tags")
    with pytest.raises(llm.LLMError, match="this computer"):
        llm.local_models(Settings(local_url=url))


def test_ollama_path_refuses_a_name_that_is_not_loopback(monkeypatch):
    fake_dns(monkeypatch, {"ollama.example.com": [PUBLIC]})
    with pytest.raises(net.BlockedURLError):
        net.open_local("http://ollama.example.com:11434/api/tags")
