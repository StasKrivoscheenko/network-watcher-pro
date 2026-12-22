"""Uptime over the periods in which monitoring actually ran."""

from __future__ import annotations

from dataclasses import dataclass

from app.database.repositories import Repositories
from app.monitoring.outage_detector import FULL_OUTAGES

Interval = tuple[float, float]


def merge(intervals: list[Interval]) -> list[Interval]:
    result: list[Interval] = []
    for start, end in sorted(i for i in intervals if i[1] > i[0]):
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(end, result[-1][1]))
        else:
            result.append((start, end))
    return result


def overlap_seconds(a: list[Interval], b: list[Interval]) -> float:
    return sum(max(0.0, min(e1, e2) - max(s1, s2)) for s1, e1 in merge(a) for s2, e2 in merge(b))


@dataclass(frozen=True)
class UptimeSummary:
    monitored_s: float
    downtime_s: float
    outages: int

    @property
    def uptime_pct(self) -> float | None:
        """None when nothing was monitored: absence of data is not 100% uptime."""
        return 100.0 * (1 - self.downtime_s / self.monitored_s) if self.monitored_s > 0 else None


def internet_uptime(repos: Repositories, start: float, end: float) -> UptimeSummary:
    periods = merge(repos.sessions.periods(start, end))
    full = {s.value for s in FULL_OUTAGES}
    outages = [o for o in repos.outages.between(start, end) if o.kind in full]
    down = [(o.started_at, o.ended_at if o.ended_at is not None else end) for o in outages]
    return UptimeSummary(sum(e - s for s, e in periods), overlap_seconds(periods, down), len(outages))
