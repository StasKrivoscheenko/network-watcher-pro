"""Interface counters and throughput, sampled in a background thread."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass

import psutil

from app.core.event_bus import EventBus, Topic
from app.database.repositories import TrafficRepository
from app.network.interface_manager import list_interfaces

log = logging.getLogger(__name__)
_FIELDS = ("bytes_recv", "bytes_sent", "packets_recv", "packets_sent", "errin", "errout", "dropin", "dropout")


@dataclass(frozen=True)
class TrafficSample:
    timestamp: float
    rx_bps: float  # bytes per second
    tx_bps: float
    bytes_received: int  # cumulative counters since the interface came up
    bytes_sent: int
    packets_received: int
    packets_sent: int
    errors: int
    dropped: int


def counter_delta(previous, current) -> dict[str, int]:
    """Increase of each counter; a counter that went backwards was reset and restarts at zero."""
    return {name: (new - old if (new := getattr(current, name)) >= (old := getattr(previous, name)) else new)
            for name in _FIELDS}


class TrafficMonitor:
    def __init__(self, repository: TrafficRepository, bus: EventBus, interval_s: float = 1.0, store_every_s: int = 10) -> None:
        self._repository = repository
        self._bus = bus
        self._interval = interval_s
        self.store_every_s = store_every_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._previous: dict = {}
        self._previous_time = 0.0
        self._accumulated: dict[str, dict[str, int]] = {}
        self._period_start = time.monotonic()
        self._ids: dict[str, int] = {}
        self.history: dict[str, deque[TrafficSample]] = {}

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="traffic", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.sample()
            except Exception:
                log.exception("Traffic sampling failed; retrying")
            self._stop.wait(self._interval)
        try:
            self.flush()
        except Exception:
            log.exception("Final traffic samples could not be stored")

    def sample(self) -> dict[str, TrafficSample]:
        now, wall = time.monotonic(), time.time()
        counters = psutil.net_io_counters(pernic=True)
        elapsed = now - self._previous_time
        samples: dict[str, TrafficSample] = {}
        if self._previous and elapsed > 0:
            for name, current in counters.items():
                previous = self._previous.get(name)
                if previous is None:
                    continue
                delta = counter_delta(previous, current)
                total = self._accumulated.setdefault(name, dict.fromkeys(_FIELDS, 0))
                for key, value in delta.items():
                    total[key] += value
                samples[name] = TrafficSample(
                    wall, delta["bytes_recv"] / elapsed, delta["bytes_sent"] / elapsed, current.bytes_recv,
                    current.bytes_sent, current.packets_recv, current.packets_sent,
                    current.errin + current.errout, current.dropin + current.dropout)
                self.history.setdefault(name, deque(maxlen=3600)).append(samples[name])
        self._previous, self._previous_time = counters, now
        if samples:
            self._bus.publish(Topic.TRAFFIC, samples)
        if now - self._period_start >= self.store_every_s:
            self.flush()
        return samples

    def flush(self) -> None:
        """Store accumulated deltas; idle interfaces are skipped to keep the database small."""
        now = time.monotonic()
        period = now - self._period_start
        pending, self._accumulated, self._period_start = self._accumulated, {}, now
        rows = []
        for name, d in pending.items():
            if any(d.values()):
                rows.append({"interface_id": self._interface_id(name), "timestamp": time.time(), "period_s": period,
                             "bytes_received": d["bytes_recv"], "bytes_sent": d["bytes_sent"],
                             "packets_received": d["packets_recv"], "packets_sent": d["packets_sent"],
                             "errors": d["errin"] + d["errout"], "dropped": d["dropin"] + d["dropout"]})
        self._repository.bulk_insert(rows)

    def _interface_id(self, name: str) -> int:
        if name not in self._ids:
            info = next((i for i in list_interfaces() if i.name == name), None)
            self._ids[name] = self._repository.interface_id(
                name, info.mac if info else "", info.ipv4[0][0] if info and info.ipv4 else "",
                info.interface_type if info else "Unknown")
        return self._ids[name]
