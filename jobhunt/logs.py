"""The app's log: a rotating file in the data dir plus stderr, secrets scrubbed. Log ids and counts, never resume or job text."""
from __future__ import annotations

import logging
import re
import sys
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from .paths import data_dir

MAX_BYTES = 1_000_000
BACKUPS = 3
HIDDEN = "[redacted]"

_PATTERNS = [
    (re.compile(r"sk-ant-[\w-]+"), HIDDEN),
    (re.compile(r"""(?i)\b(authorization|x-api-key|x-jobhunt-token|api[_-]?key)(["']?\s*[:=]\s*["']?)(?:(?:bearer|basic)\s+)?[^\s"',;&})]+"""),
     rf"\1\2{HIDDEN}"),
    (re.compile(r"([?&]t=)[^&\s\"']+"), rf"\1{HIDDEN}"),                               # the launch token as a query param
    (re.compile(r"input_value=.*?, input_type=", re.S), f"input_value={HIDDEN}, input_type="),   # pydantic echoes the data
]
_secrets: set[str] = set()
_handlers: list[logging.Handler] = []
_path: Optional[Path] = None


def hide(value: str) -> None:
    """Never let this exact value (the launch token, a stored key) reach the log."""
    if value and len(value) >= 8:
        _secrets.add(value)


def redact(text: str) -> str:
    text = text.replace(str(Path.home()), "~")      # paths in tracebacks would name the OS account
    for secret in _secrets:
        text = text.replace(secret, HIDDEN)
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


def brief(e: BaseException) -> str:
    """An exception as one short line: its type and the start of its message."""
    return f"{type(e).__name__}: {' '.join(str(e).split())[:200]}"


class Redact(logging.Filter):
    """Scrubs the finished message and any traceback, whatever the caller passed in."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg, record.args = redact(record.getMessage()), None
        if record.exc_info and not isinstance(record.exc_info, bool):
            record.exc_text = redact("".join(traceback.format_exception(*record.exc_info)).rstrip())
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True


class _Stderr(logging.StreamHandler):
    """Writes to whatever sys.stderr is right now (it gets swapped under tests and some launchers)."""
    stream = property(lambda self: sys.stderr, lambda self, value: None)


def setup(directory: Optional[Path] = None) -> Path:
    """Log to <data dir>/logs/jobhunt.log and stderr. Calling it again replaces the handlers, never stacks them."""
    global _path
    _path = Path(directory or data_dir()) / "logs" / "jobhunt.log"
    _path.parent.mkdir(parents=True, exist_ok=True)
    _path.parent.chmod(0o700)   # logs name companies and roles; keep them to this user
    logger = logging.getLogger("jobhunt")
    for h in _handlers:
        logger.removeHandler(h)
        h.close()
    _handlers[:] = [RotatingFileHandler(_path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8"), _Stderr()]
    for h in _handlers:
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        h.addFilter(Redact())
        logger.addHandler(h)
    logger.setLevel(logging.INFO)
    return _path


def tail(lines: int = 300) -> list[str]:
    """The last lines of the current log file, scrubbed again on the way out."""
    if not _path or not _path.exists():
        return []
    return [redact(line) for line in _path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]]
