"""Immutable description of what the engine probes, detached from the database."""

from __future__ import annotations

from dataclasses import dataclass

from app.database.models import MonitoringTarget

AUTO_GATEWAY = "auto:gateway"


@dataclass(frozen=True)
class TargetSpec:
    id: int
    name: str
    role: str
    address: str
    method: str
    port: int | None
    interval_s: float
    timeout_ms: int
    retries: int
    device_id: int | None = None
    duration_s: float | None = None
    started_at: float | None = None
    latency_threshold_ms: float | None = None
    loss_threshold_pct: float | None = None

    @classmethod
    def from_row(cls, row: MonitoringTarget) -> TargetSpec:
        return cls(row.id, row.name or row.target_address, row.role, row.target_address, row.monitoring_method, row.port,
                   max(1.0, row.interval_seconds), int(row.timeout_seconds * 1000), row.retry_count, row.device_id,
                   row.duration_seconds, row.started_at, row.latency_threshold_ms, row.loss_threshold_pct)

    @property
    def is_internet(self) -> bool:
        return self.role in ("gateway", "external", "dns")

    def expired(self, now: float) -> bool:
        return self.duration_s is not None and self.started_at is not None and now >= self.started_at + self.duration_s
