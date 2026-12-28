"""Shared test doubles: a mocked Anthropic transport and a mocked urllib transport."""
import email
import io
import itertools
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


# --- a scripted model for the agent loop ----------------------------------------------

_ids = itertools.count(1)


def text(t: str) -> dict:
    return {"type": "text", "text": t}


def tool_use(name: str, input: dict | None = None, id: str | None = None) -> dict:
    return {"type": "tool_use", "id": id or f"toolu_{next(_ids)}", "name": name, "input": input or {}}


def reply(*content: dict, stop: str | None = None, usage: dict | None = None, **extra) -> dict:
    """One model turn. stop defaults to tool_use when the turn calls a tool, else end_turn; extra = other response fields."""
    stop = stop or ("tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn")
    return {"content": list(content), "stop_reason": stop, "usage": usage, "extra": extra}


def scripted_client(script, captured: list, usage: dict | None = None):
    """A client that answers from a script: a list of reply() turns in order, or a function of the request body."""
    turns = iter(script) if isinstance(script, list) else None

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        captured.append(body)
        if turns is None:
            turn = script(body)
        else:
            turn = next(turns, None)
            if turn is None:
                raise AssertionError("the agent sent more requests than the script has turns")
        return httpx2.Response(200, json={
            "id": f"msg_{len(captured)}", "type": "message", "role": "assistant", "model": body["model"],
            "content": turn["content"], "stop_reason": turn["stop_reason"], "stop_sequence": None,
            "usage": turn.get("usage") or usage or {"input_tokens": 10, "output_tokens": 10}, **turn.get("extra", {})})
    return anthropic.Anthropic(api_key="test", max_retries=0,
                               http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))


def results(body: dict) -> list[dict]:
    """The tool_result blocks in a request's last message."""
    last = body["messages"][-1]["content"]
    return [b for b in last if isinstance(b, dict) and b.get("type") == "tool_result"] if isinstance(last, list) else []


def turns_taken(body: dict) -> int:
    """How many turns the model has already taken in this conversation."""
    return sum(m["role"] == "assistant" for m in body["messages"])
