"""Thread-safe publish/subscribe bus that decouples engines from the UI."""

from __future__ import annotations

import logging
import threading
from collections import defaultdict
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)
Handler = Callable[[Any], None]


class Topic:
    MEASUREMENT = "measurement"  # monitoring.metrics_collector.Measurement
    STATE_CHANGED = "state_changed"  # monitoring.metrics_collector.StateChange
    CONNECTIVITY = "connectivity"  # monitoring.outage_detector.ConnectivityState
    OUTAGE = "outage"  # dict: started / updated / recovered
    TRAFFIC = "traffic"  # dict[str, network.traffic_monitor.TrafficSample]
    ALERT = "alert"  # alerts.alert_engine.AlertNotice
    NETWORK_EVENT = "network_event"  # dict describing a stored network_events row
    DEVICES_CHANGED = "devices_changed"
    TARGETS_CHANGED = "targets_changed"
    SETTINGS_CHANGED = "settings_changed"


class EventBus:
    """Handlers run on the publisher's thread; the UI re-posts to its own thread."""

    def __init__(self) -> None:
        self._handlers: dict[str, list[Handler]] = defaultdict(list)
        self._lock = threading.Lock()

    def subscribe(self, topic: str, handler: Handler) -> Callable[[], None]:
        with self._lock:
            self._handlers[topic].append(handler)

        def unsubscribe() -> None:
            with self._lock:
                if handler in self._handlers[topic]:
                    self._handlers[topic].remove(handler)

        return unsubscribe

    def publish(self, topic: str, payload: Any = None) -> None:
        with self._lock:
            handlers = list(self._handlers[topic])
        for handler in handlers:
            try:
                handler(payload)
            except Exception:  # one faulty subscriber must not stop monitoring
                log.exception("Event handler failed for topic %s", topic)
