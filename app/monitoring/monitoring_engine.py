"""Background monitoring engine. It has no dependency on the user interface."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from app.core.event_bus import EventBus, Topic
from app.database.models import MonitoringSession
from app.database.repositories import Repositories
from app.monitoring.metrics_collector import Measurement, MetricsCollector, Thresholds
from app.monitoring.monitoring_scheduler import MonitoringScheduler
from app.monitoring.monitoring_target import AUTO_GATEWAY, TargetSpec
from app.network.dns_resolver import dns_query
from app.network.icmp_monitor import Outcome, ProbeResult, ping_once
from app.network.interface_manager import default_gateway
from app.network.tcp_monitor import tcp_probe

log = logging.getLogger(__name__)


def probe_target(spec: TargetSpec) -> ProbeResult:
    """One probe with the target's configured method."""
    address = spec.address
    if address == AUTO_GATEWAY:
        gateway = default_gateway()
        if gateway is None:
            return ProbeResult(time.time(), "", Outcome.LOCAL_ERROR, message="No connected interface has a default gateway")
        address = gateway
    if spec.method == "tcp":
        return tcp_probe(address, spec.port or 80, spec.timeout_ms)
    if spec.method == "dns":
        reply = dns_query(address, "A", None, spec.timeout_ms)
        if reply.status in ("OK", "No records"):
            return ProbeResult(reply.timestamp, reply.server, Outcome.REPLY, reply.response_ms, reply.server)
        outcome = Outcome.LOCAL_ERROR if reply.server == "system" else Outcome.TIMEOUT
        return ProbeResult(reply.timestamp, reply.server, outcome, message=f"DNS {reply.status}: {reply.error}")
    return ping_once(address, spec.timeout_ms)


class MonitoringEngine:
    """Scheduler thread, bounded worker pool and batched database writer."""

    _FLUSH_SECONDS = 2.0
    _HEARTBEAT_SECONDS = 5.0

    def __init__(self, repos: Repositories, bus: EventBus, concurrency: int = 32, thresholds: Thresholds | None = None,
                 probe: Callable[[TargetSpec], ProbeResult] = probe_target) -> None:
        self._repos = repos
        self._bus = bus
        self._probe = probe
        self._concurrency = concurrency
        self.collector = MetricsCollector(thresholds)
        self._scheduler = MonitoringScheduler()
        self._lock = threading.Lock()  # guards scheduler and _active
        self._active = 0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._reload = threading.Event()
        self._thread: threading.Thread | None = None
        self._pool: ThreadPoolExecutor | None = None
        self._buffer: list[dict] = []
        self._buffer_lock = threading.Lock()
        self._session_id: int | None = None
        self._stop_lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def specs(self) -> list[TargetSpec]:
        with self._lock:
            return self._scheduler.specs

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._scheduler = MonitoringScheduler()
        self._active = 0
        now = time.time()
        self._session_id = self._repos.sessions.add(MonitoringSession(started_at=now, last_active_at=now)).id
        self._load_targets()
        self._pool = ThreadPoolExecutor(max_workers=self._concurrency, thread_name_prefix="monitor")
        self._thread = threading.Thread(target=self._run, name="monitor-scheduler", daemon=True)
        self._thread.start()
        log.info("Monitoring started with %d targets", len(self.specs))

    def stop(self) -> None:
        """Stop, wait for running probes (bounded by their timeouts) and store everything measured."""
        with self._stop_lock:
            if self._thread is None:
                return
            self._stop.set()
            self._wake.set()
            self._thread.join(timeout=10)
            if self._pool is not None:
                self._pool.shutdown(wait=True, cancel_futures=True)
            self._thread = None
            self._flush()
            self._heartbeat()
            log.info("Monitoring stopped")

    def reload(self) -> None:
        """Apply target changes from the database soon, without blocking the caller."""
        self._reload.set()
        self._wake.set()

    def _load_targets(self) -> None:
        now = time.time()
        specs = []
        for row in self._repos.targets.all():
            if not row.is_enabled:
                continue
            spec = TargetSpec.from_row(row)
            if spec.expired(now):
                self._repos.targets.update(row.id, is_enabled=False)
            else:
                specs.append(spec)
        with self._lock:
            old = {s.id: s for s in self._scheduler.specs}
            # Equal specs keep their identity, so that running checks remain valid.
            specs = [old[s.id] if old.get(s.id) == s else s for s in specs]
            self._scheduler.set_targets(specs, time.monotonic())
        self.collector.retain({s.id for s in specs})

    def _run(self) -> None:
        last_flush = last_beat = time.monotonic()
        while not self._stop.is_set():
            try:
                if self._reload.is_set():
                    self._reload.clear()
                    self._load_targets()
                now = time.monotonic()
                with self._lock:
                    specs = self._scheduler.due(now, self._concurrency - self._active)
                    self._active += len(specs)
                assert self._pool is not None
                for spec in specs:
                    self._pool.submit(self._check, spec)
                if any(s.expired(time.time()) for s in specs):
                    self._reload.set()
                if now - last_flush >= self._FLUSH_SECONDS:
                    self._flush()
                    last_flush = now
                if now - last_beat >= self._HEARTBEAT_SECONDS:
                    self._heartbeat(now - last_beat)
                    last_beat = now
                with self._lock:
                    full = self._active >= self._concurrency
                    delay = 1.0 if full else self._scheduler.seconds_until_next(time.monotonic(), 0.5)
                self._wake.wait(max(delay, 0.01))
                self._wake.clear()
            except Exception:
                log.exception("Monitoring loop error; continuing")
                self._stop.wait(1.0)

    def _heartbeat(self, elapsed: float = 0.0) -> None:
        """Extend the current session, or open a new one after a gap such as system sleep."""
        now = time.time()
        if self._session_id is None:
            return
        if elapsed > self._HEARTBEAT_SECONDS * 4:
            self._session_id = self._repos.sessions.add(MonitoringSession(started_at=now, last_active_at=now)).id
        else:
            self._repos.sessions.update(self._session_id, last_active_at=now)

    def _check(self, spec: TargetSpec) -> None:
        try:
            m = self.measure(spec)
            with self._lock:
                current = self._scheduler.is_current(spec)
            if m is None or not current:
                return
            with self._buffer_lock:
                self._buffer.append({
                    "target_id": m.target_id, "timestamp": m.timestamp, "is_online": m.is_online,
                    "response_time_ms": m.response_ms, "sent": m.sent, "received": m.received,
                    "packet_loss": m.loss_pct, "error_message": m.error or None})
            change = self.collector.add(spec, m)
            self._bus.publish(Topic.MEASUREMENT, (spec, m))
            if change is not None:
                self._bus.publish(Topic.STATE_CHANGED, change)
        except Exception:
            log.exception("Check of target %d failed", spec.id)
        finally:
            with self._lock:
                self._active -= 1
                self._scheduler.finished(spec.id)
            self._wake.set()

    def measure(self, spec: TargetSpec) -> Measurement | None:
        """Probe until a reply arrives or the retries are used; every probe counts towards loss."""
        sent = 0
        for _ in range(spec.retries + 1):
            if self._stop.is_set():
                return None
            result = self._probe(spec)
            if result.is_online is None:  # not sent: neither a success nor a loss
                return Measurement(spec.id, result.timestamp, None, None, 0, 0, result.message, result.outcome.value)
            sent += 1
            if result.ok:
                return Measurement(spec.id, result.timestamp, True, result.rtt_ms, sent, 1, "", result.outcome.value)
        return Measurement(spec.id, result.timestamp, False, None, sent, 0, result.message, result.outcome.value)

    def _flush(self) -> None:
        with self._buffer_lock:
            rows, self._buffer = self._buffer, []
        if not rows:
            return
        try:
            self._repos.results.bulk_insert(rows)
        except Exception:
            log.exception("Could not store %d measurements; will retry", len(rows))
            with self._buffer_lock:
                self._buffer = (rows + self._buffer)[-50_000:]
