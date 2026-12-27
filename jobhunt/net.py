"""Stdlib HTTP helpers: http(s) to public addresses only (re-checked on every redirect), capped body, portable CA bundle."""
from __future__ import annotations

import html
import http.client
import ipaddress
import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (job-hunt-agent; +https://github.com/yih0nk/job-hunt-agent)"
MAX_BODY = 20 * 1024 * 1024   # big boards return every posting in one JSON reply
MAX_REDIRECTS = 5


class BlockedURLError(ValueError):
    """The URL is not plain http(s) to a public internet address."""


class ResponseTooLargeError(ValueError):
    """The response body is over MAX_BODY."""


def ssl_ctx():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


# --- URL safety ---------------------------------------------------------------------

def _ip(addr: str):
    a = ipaddress.ip_address(addr.split("%")[0])   # drop an IPv6 zone id
    return getattr(a, "ipv4_mapped", None) or a      # ::ffff:127.0.0.1 is judged as 127.0.0.1


def _is_public(addr: str) -> bool:
    a = _ip(addr)
    return a.is_global and not (a.is_loopback or a.is_private or a.is_link_local or a.is_multicast
                                or a.is_reserved or a.is_unspecified)


def _resolve(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise urllib.error.URLError(e) from e
    return list(dict.fromkeys(i[4][0] for i in infos))


def public_addresses(host: str, port: int) -> list[str]:
    """Resolve host; refuse it unless every address it maps to is public."""
    ips = _resolve(host, port)
    if not ips or not all(_is_public(ip) for ip in ips):
        raise BlockedURLError(f"Blocked: {host} is not a public internet address.")
    return ips


def _hostport(req: urllib.request.Request) -> tuple[str, int]:
    """Host and port as urllib itself will use them (so the check can't be parsed around)."""
    if req.type not in ("http", "https"):
        raise BlockedURLError("Blocked: only http and https links can be fetched.")
    try:
        loc = urllib.parse.urlsplit("//" + (req.host or ""))
        host, port = loc.hostname, loc.port
    except ValueError:
        host, port = None, None
    if not host:
        raise BlockedURLError("Blocked: that link has no valid host.")
    return host, port or (443 if req.type == "https" else 80)


def _check(req: urllib.request.Request) -> None:
    public_addresses(*_hostport(req))


def check_url(url: str) -> None:
    """Raise BlockedURLError unless url is http(s) to a public host."""
    try:
        req = urllib.request.Request(url)
    except ValueError:
        raise BlockedURLError("Blocked: only http and https links can be fetched.") from None
    _check(req)


def _connect_public(address, timeout, source_address=None):
    """socket.create_connection, but it only dials addresses that passed the check (no DNS rebinding)."""
    host, port = address
    err: OSError = OSError(f"could not connect to {host}")
    for ip in public_addresses(host, port):
        try:
            return socket.create_connection((ip, port), timeout, source_address)
        except OSError as e:
            err = e
    raise err


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._create_connection = _connect_public   # http.client's hook for opening its socket


class _PinnedHTTPS(http.client.HTTPSConnection):   # TLS still verifies the certificate against the hostname
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._create_connection = _connect_public


def _proxied(req: urllib.request.Request) -> bool:
    return req.has_proxy() or bool(getattr(req, "_tunnel_host", None))


class _HTTP(urllib.request.HTTPHandler):
    def http_open(self, req):   # a proxy connection goes to the proxy, which does the resolving
        return self.do_open(http.client.HTTPConnection if _proxied(req) else _PinnedHTTP, req)


class _HTTPS(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(http.client.HTTPSConnection if _proxied(req) else _PinnedHTTPS, req,
                            context=self._context)


class _Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            _check(new)   # every hop gets the same check as the first URL
        return new


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _transport() -> list:
    return [urllib.request.ProxyHandler(), _HTTP(), _HTTPS(context=ssl_ctx())]


def _opener(*handlers) -> urllib.request.OpenerDirector:
    """An opener with only these handlers: no file, ftp or data support at all."""
    o = urllib.request.OpenerDirector()
    for h in (*handlers, urllib.request.HTTPDefaultErrorHandler(), urllib.request.HTTPErrorProcessor()):
        o.add_handler(h)
    return o


def open_url(req: urllib.request.Request, timeout: float = 30):
    """Open a request to the public internet. Use as a context manager."""
    _check(req)
    return _opener(*_transport(), _Redirects()).open(req, timeout=timeout)


def open_local(url: str, data: bytes | None = None, headers: dict | None = None, timeout: float = 30):
    """The one sanctioned non-public call (the local Ollama server): loopback only, no proxy, no redirects."""
    try:
        req = urllib.request.Request(url, data=data, headers=headers or {})
    except ValueError:
        raise BlockedURLError("Blocked: not a valid http address.") from None
    ips = _resolve(*_hostport(req))
    if not ips or not all(_ip(ip).is_loopback for ip in ips):
        raise BlockedURLError(f"Blocked: {req.host} is not this computer.")
    return _opener(urllib.request.HTTPHandler(), urllib.request.HTTPSHandler(context=ssl_ctx()),
                   _NoRedirects()).open(req, timeout=timeout)


def read_body(r) -> bytes:
    """Read a response body, refusing anything over MAX_BODY."""
    data = r.read(MAX_BODY + 1)
    if len(data) > MAX_BODY:
        raise ResponseTooLargeError(f"{_host(r.geturl())} sent more than {MAX_BODY // (1024 * 1024)} MB; refusing to read it.")
    return data


# --- fetch helpers ------------------------------------------------------------------

def fetch(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with open_url(req, timeout) as r:
        return read_body(r).decode("utf-8", "replace")


def _host(url: str) -> str:
    return re.sub(r"^https?://", "", url).split("/")[0]


def _json(text: str, url: str):
    try:
        return json.loads(text)
    except ValueError:
        raise ValueError(f"{_host(url)} returned a web page instead of data — the board name or site is "
                         "probably wrong, or that careers site has moved.") from None


def fetch_json(url: str, timeout: int = 30):
    return _json(fetch(url, timeout), url)


def fetch_json_post(url: str, body: dict, timeout: int = 30):
    """POST a JSON body and parse the JSON reply (Workday's listing API is POST-only)."""
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"User-Agent": UA, "Content-Type": "application/json",
                                          "Accept": "application/json"})
    with open_url(req, timeout) as r:
        return _json(read_body(r).decode("utf-8", "replace"), url)


def final_url(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with open_url(req, timeout) as r:
        return r.geturl()


def html_to_text(s: str) -> str:
    s = re.sub(r"(?is)<(script|style|noscript|svg).*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", s)
    s = re.sub(r"(?i)<li[^>]*>", "- ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s)
    return s.strip()
