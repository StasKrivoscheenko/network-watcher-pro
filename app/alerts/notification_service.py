"""Groups alerts and delivers them to the desktop and an optional webhook."""

from __future__ import annotations

import json
import logging
import queue
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime

from app import APP_NAME, __version__
from app.alerts.alert_engine import AlertNotice
from app.core.event_bus import EventBus, Topic
from app.core.secrets import SecretError, unprotect
from app.core.settings import AppSettings
from app.core.validation import ValidationError

log = logging.getLogger(__name__)
_ORDER = {"info": 0, "warning": 1, "critical": 2}


def validate_webhook(url: str) -> str:
    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValidationError("The webhook must be a full http:// or https:// address.")
    return url.strip()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None  # deliver only to the address the user configured


def post_webhook(url: str, notices: list[AlertNotice], timeout: float = 5.0) -> None:
    """Send alerts as JSON. Raises ``RuntimeError`` without exposing the address."""
    body = json.dumps({"source": APP_NAME, "alerts": [
        {"type": n.alert_type, "title": n.title, "severity": n.severity, "message": n.message,
         "timestamp": datetime.fromtimestamp(n.timestamp, UTC).isoformat()} for n in notices]}).encode()
    request = urllib.request.Request(validate_webhook(url), body, {
        "Content-Type": "application/json", "User-Agent": f"NetworkWatcherPro/{__version__}"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout):
            pass
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"The webhook server answered with status {exc.code}") from None
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"The webhook could not be reached ({type(exc).__name__})") from None


class NotificationService:
    """Alerts arriving within ``group_seconds`` become a single notification."""

    def __init__(self, bus: EventBus, settings: Callable[[], AppSettings], group_seconds: float = 2.0) -> None:
        self._settings = settings
        self._group_seconds = group_seconds
        self._queue: queue.Queue[AlertNotice | None] = queue.Queue(maxsize=1000)
        self.desktop: Callable[[str, str, str], None] | None = None  # title, text, severity
        self._unsubscribe = bus.subscribe(Topic.ALERT, self._enqueue)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="notifications", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._unsubscribe()
        self._stop.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass  # the worker is busy and checks the stop flag after its current batch
        self._thread.join(timeout=8)

    def _enqueue(self, notice: AlertNotice) -> None:
        try:
            self._queue.put_nowait(notice)
        except queue.Full:
            log.warning("Notification queue is full; the alert remains in the alert history")

    def _run(self) -> None:
        while not self._stop.is_set():
            first = self._queue.get()
            if first is None:
                return
            self._stop.wait(self._group_seconds)
            batch = [first]
            while not self._queue.empty():
                item = self._queue.get_nowait()
                if item is not None:
                    batch.append(item)
            try:
                self._deliver(batch)
            except Exception:
                log.exception("Notification delivery failed")

    def _deliver(self, batch: list[AlertNotice]) -> None:
        settings = self._settings()
        severity = max((n.severity for n in batch), key=lambda s: _ORDER.get(s, 0))
        if len(batch) == 1:
            title, text = batch[0].title, batch[0].message
        else:
            title = f"{len(batch)} network alerts"
            text = "\n".join(n.message for n in batch[:4]) + (f"\nand {len(batch) - 4} more" if len(batch) > 4 else "")
        if self.desktop is not None:
            self.desktop(title, text, severity)
        if settings.webhook_enabled and settings.webhook_url_protected:
            try:
                post_webhook(unprotect(settings.webhook_url_protected), batch)
            except (RuntimeError, SecretError, ValidationError) as exc:
                log.warning("Webhook delivery failed: %s", exc)
