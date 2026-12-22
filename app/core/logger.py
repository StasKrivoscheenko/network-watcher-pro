"""Rotating file log with redaction of anything that looks like a secret."""

from __future__ import annotations

import logging
import re
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

_SECRET = re.compile(
    r"(?i)\b(community|password|passwd|secret|token|auth_?key|priv_?key|webhook_url)\b(['\"]?\s*[=:]\s*)"
    r"('[^']*'|\"[^\"]*\"|[^\s,;)}]+)"
)


def redact(text: str) -> str:
    return _SECRET.sub(r"\1\2***", text)


class RedactingFormatter(logging.Formatter):
    """Redacts the final text, so tracebacks are covered as well as messages."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logging(directory: Path, level: str = "INFO") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "network_watcher.log"
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_nwp", False):
            root.removeHandler(handler)
            handler.close()
    fmt = RedactingFormatter("%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s")
    handlers: list[logging.Handler] = [
        RotatingFileHandler(path, maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    ]
    if sys.stderr is not None:
        console = logging.StreamHandler()
        console.setLevel(logging.WARNING)
        handlers.append(console)
    for handler in handlers:
        handler.setFormatter(fmt)
        handler._nwp = True  # type: ignore[attr-defined]
        root.addHandler(handler)
    root.setLevel(level)
    for noisy in ("paramiko", "pysnmp", "scapy", "scapy.runtime", "pyasn1"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    def on_exception(kind, value, tb) -> None:
        logging.getLogger("unhandled").critical("Unhandled exception", exc_info=(kind, value, tb))

    sys.excepthook = on_exception
    threading.excepthook = lambda a: on_exception(a.exc_type, a.exc_value, a.exc_traceback)
    return path
