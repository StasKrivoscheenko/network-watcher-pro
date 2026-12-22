"""Live per-target metrics and the online/offline/degraded state machine."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum

from app.monitoring.monitoring_target import TargetSpec
from app.monitoring.statistics import jitter, packet_loss


class DeviceState(str, Enum):
    UNKNOWN = "Unknown"  # not measured yet, or a local problem prevents measuring
    ONLINE = "Online"
    DEGRADED = "Degraded"
    OFFLINE = "Offline"


@dataclass(frozen=True)
class Measurement:
    target_id: int
    timestamp: float
    is_online: bool | None
    response_ms: float | None
    sent: int
    received: int
    error: str = ""
    outcome: str = ""

    @property
    def loss_pct(self) -> float | None:
        return packet_loss(self.sent, self.received)


@dataclass(frozen=True)
class StateChange:
    spec: TargetSpec
    old: DeviceState
    new: DeviceState
    timestamp: float
    reason: str


@dataclass(frozen=True)
class LiveMetrics:
    state: DeviceState = DeviceState.UNKNOWN
    reason: str = "No measurement yet"
    last_ms: float | None = None
    avg_ms: float | None = None
    min_ms: float | None = None
    max_ms: float | None = None
    jitter_ms: float | None = None
    loss_pct: float | None = None
    availability_pct: float | None = None
    consecutive_failures: int = 0
    last_success: float | None = None
    last_measurement: float | None = None
    samples: int = 0
    transitions: int = 0  # online/offline changes in the last ten minutes


@dataclass(frozen=True)
class Thresholds:
    offline_after: int = 3
    latency_ms: float = 150.0
    loss_pct: float = 10.0


class _Track:
    def __init__(self, window: int) -> None:
        self.window: deque[Measurement] = deque(maxlen=window)
        self.state = DeviceState.UNKNOWN
        self.reason = "No measurement yet"
        self.failures = 0
        self.last_success: float | None = None
        self.flips: deque[float] = deque(maxlen=100)


class MetricsCollector:
    """Statistics cover the last ``window`` measurements of each target."""

    _MIN_LOSS_SAMPLES = 5

    def __init__(self, thresholds: Thresholds | None = None, window: int = 60) -> None:
        self.thresholds = thresholds or Thresholds()
        self._window = window
        self._tracks: dict[int, _Track] = {}
        self._lock = threading.Lock()

    def add(self, spec: TargetSpec, m: Measurement) -> StateChange | None:
        with self._lock:
            track = self._tracks.setdefault(spec.id, _Track(self._window))
            track.window.append(m)
            if m.is_online:
                track.failures = 0
                track.last_success = m.timestamp
            elif m.is_online is False:
                track.failures += 1
            new, reason = self._evaluate(spec, track, m)
            old, track.state, track.reason = track.state, new, reason
            if new is old:
                return None
            if DeviceState.OFFLINE in (old, new) and DeviceState.UNKNOWN not in (old, new):
                track.flips.append(m.timestamp)
            return StateChange(spec, old, new, m.timestamp, reason)

    def _evaluate(self, spec: TargetSpec, track: _Track, m: Measurement) -> tuple[DeviceState, str]:
        t = self.thresholds
        if m.is_online is None:
            return DeviceState.UNKNOWN, m.error or "The measurement could not be made"
        if m.is_online is False:
            if track.failures >= t.offline_after:
                return DeviceState.OFFLINE, f"No response to {track.failures} consecutive checks ({m.error or 'timeout'})"
            if track.state in (DeviceState.OFFLINE, DeviceState.UNKNOWN):
                return track.state, f"No response yet; {track.failures} of {t.offline_after} failures needed to report offline"
            return DeviceState.DEGRADED, f"{track.failures} missed check(s): {m.error or 'timeout'}"
        recent = [x for x in list(track.window)[-20:] if x.is_online is not None]
        loss = packet_loss(sum(x.sent for x in recent), sum(x.received for x in recent)) or 0.0
        loss_limit = spec.loss_threshold_pct if spec.loss_threshold_pct is not None else t.loss_pct
        if len(recent) >= self._MIN_LOSS_SAMPLES and loss > loss_limit:
            return DeviceState.DEGRADED, f"Packet loss {loss:.0f}% over the last {len(recent)} checks"
        times = [x.response_ms for x in recent[-5:] if x.response_ms is not None]
        limit = spec.latency_threshold_ms or t.latency_ms
        if len(times) >= 3 and sum(times) / len(times) > limit:
            return DeviceState.DEGRADED, f"Average latency {sum(times) / len(times):.0f} ms exceeds {limit:.0f} ms"
        return DeviceState.ONLINE, "Responding normally"

    def metrics(self, target_id: int) -> LiveMetrics:
        with self._lock:
            track = self._tracks.get(target_id)
            if track is None:
                return LiveMetrics()
            window = list(track.window)
            state, reason, failures, success = track.state, track.reason, track.failures, track.last_success
            cutoff = time.time() - 600
            flips = sum(f >= cutoff for f in track.flips)
        times = [m.response_ms for m in window if m.response_ms is not None]
        known = [m for m in window if m.is_online is not None]
        last = window[-1] if window else None
        return LiveMetrics(
            state, reason, last.response_ms if last else None, sum(times) / len(times) if times else None,
            min(times, default=None), max(times, default=None), jitter(times),
            packet_loss(sum(m.sent for m in known), sum(m.received for m in known)),
            100.0 * sum(bool(m.is_online) for m in known) / len(known) if known else None,
            failures, success, last.timestamp if last else None, len(window), flips)

    def forget(self, target_id: int) -> None:
        with self._lock:
            self._tracks.pop(target_id, None)

    def retain(self, target_ids: set[int]) -> None:
        with self._lock:
            for key in self._tracks.keys() - target_ids:
                del self._tracks[key]
