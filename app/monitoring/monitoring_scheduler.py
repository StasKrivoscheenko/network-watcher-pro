"""Deadline scheduler: decides which targets are due, without threads or I/O."""

from __future__ import annotations

import heapq
import itertools

from app.monitoring.monitoring_target import TargetSpec


class MonitoringScheduler:
    """Keeps a fixed cadence per target and never lets two checks of one target overlap.

    ``now`` is any monotonic clock in seconds. Deadlines missed while a check was running or the
    computer slept are skipped, so there is no burst of catch-up checks.
    """

    def __init__(self) -> None:
        self._specs: dict[int, TargetSpec] = {}
        self._heap: list[tuple[float, int, int, TargetSpec]] = []
        self._running: set[int] = set()
        self._counter = itertools.count()

    def set_targets(self, specs: list[TargetSpec], now: float) -> None:
        wanted = {s.id: s for s in specs}
        added = [s for s in specs if self._specs.get(s.id) != s]
        self._specs = wanted
        for n, spec in enumerate(added):  # spread the first checks to avoid a burst
            offset = min(spec.interval_s, 1.0) * n / max(len(added), 1)
            heapq.heappush(self._heap, (now + offset, next(self._counter), spec.id, spec))

    def due(self, now: float, limit: int) -> list[TargetSpec]:
        """Take up to ``limit`` due targets and mark them as running."""
        ready: list[TargetSpec] = []
        while self._heap and self._heap[0][0] <= now and len(ready) < limit:
            deadline, _, target_id, spec = heapq.heappop(self._heap)
            if self._specs.get(target_id) is not spec:
                continue  # removed, or replaced by a newer configuration
            missed = max(0, int((now - deadline) // spec.interval_s))
            heapq.heappush(self._heap, (deadline + (missed + 1) * spec.interval_s, next(self._counter), target_id, spec))
            if target_id not in self._running:
                self._running.add(target_id)
                ready.append(spec)
        return ready

    def finished(self, target_id: int) -> None:
        self._running.discard(target_id)

    def seconds_until_next(self, now: float, default: float = 1.0) -> float:
        return max(0.0, min(default, self._heap[0][0] - now)) if self._heap else default

    def is_current(self, spec: TargetSpec) -> bool:
        return self._specs.get(spec.id) is spec

    @property
    def specs(self) -> list[TargetSpec]:
        return list(self._specs.values())
