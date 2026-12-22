"""Retention of historical data."""

from __future__ import annotations

import logging
import threading
import time

from app.core.settings import SettingsManager
from app.database.repositories import Repositories

log = logging.getLogger(__name__)


class HistoryService:
    """Applies the retention policy shortly after start and then every hour."""

    def __init__(self, repos: Repositories, settings: SettingsManager, interval_s: float = 3600) -> None:
        self._repos = repos
        self._settings = settings
        self._interval = interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="retention", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def apply_retention(self) -> int:
        s, now, day = self._settings.current, time.time(), 86_400
        removed = self._repos.retention.purge(now - s.retention_results_days * day, now - s.retention_traffic_days * day,
                                              now - s.retention_events_days * day)
        if removed:
            log.info("Retention policy removed %d expired rows", removed)
        return removed

    def _run(self) -> None:
        delay = 60.0
        while not self._stop.wait(delay):
            delay = self._interval
            try:
                self.apply_retention()
            except Exception:
                log.exception("Retention run failed; it will be repeated")
