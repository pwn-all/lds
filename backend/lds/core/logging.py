"""structlog setup with secret redaction."""

from __future__ import annotations

import logging
import re
import sys
import threading
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import structlog

_SENSITIVE_KEY = re.compile(r"pass|secret|token|private_key|authorization|cookie|psk|credential", re.I)
_SHARE_URL = re.compile(r"(/s/)[A-Za-z0-9_-]{43}(?=[/\s?\x22\x27]|$)")
_URL_USERINFO = re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*://)[^/@\s:]+:[^/@\s]+@", re.I)


class SecretRedactor:
    """Removes values of sensitive keys and any registered secret value from log events."""

    def __init__(self) -> None:
        self._values: set[str] = set()
        self._lock = threading.Lock()

    def register(self, value: str) -> None:
        if value and len(value) >= 4:
            with self._lock:
                self._values.add(value)

    def scrub(self, text: str) -> str:
        text = _SHARE_URL.sub(r"\1***", text)
        text = _URL_USERINFO.sub(r"\g<scheme>***@", text)
        with self._lock:
            values = list(self._values)
        for v in values:
            if v in text:
                text = text.replace(v, "***")
        return text

    def _clean(self, key: str, value: Any) -> Any:
        if _SENSITIVE_KEY.search(key) and value not in (None, "", False):
            return "***"
        if isinstance(value, str):
            return self.scrub(value)
        if isinstance(value, dict):
            return {k: self._clean(str(k), v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self._clean(key, v) for v in value]
        return value

    def __call__(self, _logger: Any, _name: str, event: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
        for k in list(event.keys()):
            event[k] = self._clean(k, event[k])
        return event


redactor = SecretRedactor()
_TOKEN_QS = re.compile(r"(token=)[^&\s\"']+", re.I)


class _ScrubFilter(logging.Filter):
    """Standard-library records (uvicorn) bypass structlog: scrub tokens and registered secrets here too."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        clean = redactor.scrub(_TOKEN_QS.sub(r"\1***", msg))
        if clean != msg:
            record.msg, record.args = clean, None
        return True


def configure_logging(log_file: Path | None = None, level: str = "INFO") -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file))
    for h in handlers:
        h.addFilter(_ScrubFilter())
    logging.basicConfig(level=level, handlers=handlers, format="%(message)s", force=True)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            redactor,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> Any:
    return structlog.get_logger(name)
