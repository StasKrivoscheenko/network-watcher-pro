"""Collects real measurements for the diagnostic rules."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import psutil

from app.core.tasks import CancellationToken
from app.database.repositories import Repositories
from app.diagnostics.diagnostic_rules import DiagnosticInput, Finding, Reading, analyse
from app.monitoring.metrics_collector import DeviceState, LiveMetrics
from app.monitoring.monitoring_engine import MonitoringEngine, probe_target
from app.monitoring.monitoring_target import TargetSpec
from app.network.interface_manager import primary_interface


@dataclass(frozen=True)
class DiagnosticRun:
    timestamp: float
    period_s: float
    mode: str  # "Collected measurements" | "Active check"
    data: DiagnosticInput
    findings: list[Finding]


class DiagnosticEngine:
    def __init__(self, repos: Repositories, engine: MonitoringEngine) -> None:
        self._repos = repos
        self._engine = engine

    def from_history(self, minutes: float = 15) -> DiagnosticRun:
        """Analyse stored measurements of all enabled targets."""
        now = time.time()
        stats = self._repos.results.summaries(now - minutes * 60, now)
        readings = []
        for row in self._repos.targets.all():
            s = stats.get(row.id)
            if s is None or not row.is_enabled:
                continue
            live: LiveMetrics = self._engine.collector.metrics(row.id)
            latest = {DeviceState.OFFLINE: False, DeviceState.ONLINE: True, DeviceState.DEGRADED: True}.get(live.state)
            readings.append(Reading(row.name or row.target_address, row.role, s.sent, s.received, s.avg_ms, latest))
        return self._finish(now, minutes * 60, "Collected measurements", readings)

    def active_check(self, probes: int = 5, token: CancellationToken | None = None) -> DiagnosticRun:
        """Probe the configured internet targets and enabled devices right now."""
        token = token or CancellationToken()
        started = time.time()
        specs = [TargetSpec.from_row(r) for r in self._repos.targets.all() if r.is_enabled]

        def measure(spec: TargetSpec) -> Reading:
            results = []
            for n in range(probes):
                if token.cancelled or (n and token.wait(0.2)):
                    break
                results.append(probe_target(spec))
            valid = [r for r in results if r.is_online is not None]
            times = [r.rtt_ms for r in valid if r.rtt_ms is not None]
            return Reading(spec.name, spec.role, len(valid), sum(r.ok for r in valid),
                           sum(times) / len(times) if times else None, None, "active check")

        with ThreadPoolExecutor(max_workers=16, thread_name_prefix="diagnose") as pool:
            readings = list(pool.map(measure, specs))
        token.raise_if_cancelled()
        return self._finish(started, time.time() - started, "Active check", readings)

    @staticmethod
    def _finish(started: float, period: float, mode: str, readings: list[Reading]) -> DiagnosticRun:
        interface = primary_interface()
        errors = packets = 0
        if interface is not None:
            counters = psutil.net_io_counters(pernic=True).get(interface.name)
            if counters is not None:
                errors = counters.errin + counters.errout + counters.dropin + counters.dropout
                packets = counters.packets_recv + counters.packets_sent
        data = DiagnosticInput(interface is not None, interface.name if interface else "", readings, errors, packets)
        return DiagnosticRun(started, period, mode, data, analyse(data))
