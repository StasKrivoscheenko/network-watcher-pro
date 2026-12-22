"""Pure statistics over measured round-trip times. ``None`` marks a lost probe."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass


def packet_loss(sent: int, received: int) -> float | None:
    """Loss percentage, or None when nothing was sent."""
    return 100.0 * (sent - received) / sent if sent > 0 else None


def jitter(rtts: Iterable[float | None]) -> float | None:
    """Mean absolute difference between consecutive received replies; needs two replies."""
    values = [r for r in rtts if r is not None]
    if len(values) < 2:
        return None
    return sum(abs(b - a) for a, b in zip(values, values[1:], strict=False)) / (len(values) - 1)


@dataclass(frozen=True)
class PingStats:
    sent: int
    received: int
    min_ms: float | None
    avg_ms: float | None
    max_ms: float | None
    jitter_ms: float | None

    @property
    def lost(self) -> int:
        return self.sent - self.received

    @property
    def loss_pct(self) -> float | None:
        return packet_loss(self.sent, self.received)

    @classmethod
    def from_samples(cls, rtts: Sequence[float | None]) -> PingStats:
        ok = [r for r in rtts if r is not None]
        if not ok:
            return cls(len(rtts), 0, None, None, None, None)
        return cls(len(rtts), len(ok), min(ok), sum(ok) / len(ok), max(ok), jitter(rtts))


def abnormal_threshold(rtts: Iterable[float | None]) -> float | None:
    """Latency above which a reply is unusual: median + max(6 x MAD, 20 ms). Needs 10 replies."""
    values = sorted(r for r in rtts if r is not None)
    if len(values) < 10:
        return None
    median = values[len(values) // 2]
    mad = sorted(abs(v - median) for v in values)[len(values) // 2]
    return median + max(6 * mad, 20.0)
