"""Shared test doubles: a mocked Anthropic transport and a mocked urllib transport."""
import email
import io
import json
import socket
import urllib.request
import urllib.response

import anthropic
import httpx2


def mock_client(payload: dict, captured: list, usage: dict | None = None):
    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        captured.append(body)
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
            "content": [{"type": "text", "text": json.dumps(payload)}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": usage or {"input_tokens": 10, "output_tokens": 10}})
    return anthropic.Anthropic(api_key="test", http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))


def fit(score=80, ineligible=False):
    sub = {"score": score, "reason": "r"}
    return {"ineligible": ineligible, "gate": "", "role_fit": sub, "skills": sub, "eligibility": sub,
            "level": sub, "preferences": sub, "summary": "s", "missing": []}


class FakeHTTP(urllib.request.BaseHandler):
    """Stands in for the socket layer: routes = {url: (status, headers, body)}."""

    def __init__(self, routes: dict):
        self.routes, self.seen = routes, []

    def http_open(self, req):
        self.seen.append(req)
        code, headers, body = self.routes[req.full_url]
        msg = email.message_from_string("".join(f"{k}: {v}\n" for k, v in headers.items()))
        r = urllib.response.addinfourl(io.BytesIO(body), msg, req.full_url, code)
        r.msg = "fake"
        return r

    https_open = http_open


def fake_dns(monkeypatch, table: dict):
    """Resolve hostnames from a table; IP literals resolve to themselves."""
    def getaddrinfo(host, port, *a, **kw):
        ips = table.get(host)
        if ips is None:
            try:
                socket.inet_pton(socket.AF_INET6 if ":" in host else socket.AF_INET, host)
            except OSError:
                raise socket.gaierror(8, "nodename nor servname provided, or not known")
            ips = [host]
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
