"""Distinguishes local, gateway, DNS, partial and complete internet failures."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum

from app.core.event_bus import EventBus, Topic
from app.database.models import Outage
from app.database.repositories import OutageRepository
from app.monitoring.metrics_collector import LiveMetrics, Measurement
from app.monitoring.monitoring_target import TargetSpec

log = logging.getLogger(__name__)


class Connectivity(str, Enum):
    UNKNOWN = "Unknown"
    ONLINE = "Online"
    DEGRADED = "Degraded"
    PARTIAL = "Partial failure"
    DNS_FAILURE = "DNS failure"
    INTERNET_OUTAGE = "Internet outage"
    GATEWAY_FAILURE = "Gateway failure"
    LOCAL_FAILURE = "Local network failure"


FULL_OUTAGES = {Connectivity.INTERNET_OUTAGE, Connectivity.GATEWAY_FAILURE, Connectivity.LOCAL_FAILURE}
RECORDED = FULL_OUTAGES | {Connectivity.DNS_FAILURE, Connectivity.PARTIAL}


@dataclass(frozen=True)
class TargetStatus:
    name: str
    role: str  # gateway | external | dns
    ok: bool | None  # None: not measured
    response_ms: float | None = None
    loss_pct: float | None = None


@dataclass(frozen=True)
class ConnectivityState:
    status: Connectivity
    explanation: str
    failed: tuple[str, ...] = ()
    timestamp: float = field(default_factory=time.time)
    since: float | None = None


def classify(targets: list[TargetStatus], link_up: bool, latency_limit_ms: float = 200.0,
             loss_limit_pct: float = 10.0) -> ConnectivityState:
    """Decide from independent targets; one failed endpoint is never treated as an outage."""
    if not link_up:
        return ConnectivityState(Connectivity.LOCAL_FAILURE, "No connected network interface has a default gateway. "
                                 "Check the cable, Wi-Fi or adapter.", tuple(t.name for t in targets if t.ok is False))
    gateway = [t for t in targets if t.role == "gateway" and t.ok is not None]
    external = [t for t in targets if t.role == "external" and t.ok is not None]
    dns = [t for t in targets if t.role == "dns" and t.ok is not None]
    failed = tuple(t.name for t in (*gateway, *external, *dns) if t.ok is False)
    external_ok = [t for t in external if t.ok]
    gateway_ok = any(t.ok for t in gateway)

    if external and not external_ok:
        if any(t.ok for t in dns) and len(external) == 1:
            return ConnectivityState(Connectivity.PARTIAL, f"{external[0].name} does not answer, but DNS works. The problem may "
                                     "be limited to that endpoint; add another external target to be certain.", failed)
        certainty = "" if len(external) > 1 else " Only one external target is configured, so this conclusion is uncertain."
        if gateway and not gateway_ok:
            return ConnectivityState(Connectivity.GATEWAY_FAILURE, "Neither the default gateway nor any external target answers. "
                                     "Check the router and the local connection." + certainty, failed)
        where = "The gateway answers, so" if gateway_ok else "The gateway state is unknown;"
        return ConnectivityState(Connectivity.INTERNET_OUTAGE, f"{where} the failure is probably beyond the local network, in the "
                                 "router's upstream link or at the provider." + certainty, failed)
    if dns and not any(t.ok for t in dns):
        if external_ok:
            return ConnectivityState(Connectivity.DNS_FAILURE, "Direct IP connectivity works, but DNS lookups fail. Verify the "
                                     "configured DNS servers.", failed)
        return ConnectivityState(Connectivity.UNKNOWN, "DNS lookups fail and no external target has been measured.", failed)
    if not external_ok:
        return ConnectivityState(Connectivity.UNKNOWN, "No external target has been measured yet.", failed)
    if len(external_ok) < len(external):
        return ConnectivityState(Connectivity.PARTIAL, f"{len(external) - len(external_ok)} of {len(external)} external targets do "
                                 "not answer. Internet access works; the problem is likely specific to those endpoints.", failed)
    if gateway and not gateway_ok:
        return ConnectivityState(Connectivity.ONLINE, "Internet access works. The gateway does not answer its checks, which "
                                 "usually means it ignores ICMP.", failed)
    slow = [t for t in external_ok if t.response_ms is not None and t.response_ms > latency_limit_ms]
    lossy = [t for t in external_ok if t.loss_pct is not None and t.loss_pct > loss_limit_pct]
    if len(slow) == len(external_ok):
        return ConnectivityState(Connectivity.DEGRADED, f"All external targets respond slower than {latency_limit_ms:.0f} ms.", failed)
    if len(lossy) == len(external_ok):
        return ConnectivityState(Connectivity.DEGRADED, f"All external targets lose more than {loss_limit_pct:.0f}% of packets.", failed)
    return ConnectivityState(Connectivity.ONLINE, "All measured targets respond.", failed)


class OutageDetector:
    """Turns measurements of the internet targets into confirmed states and stored outages."""

    def __init__(self, repository: OutageRepository, bus: EventBus, specs: Callable[[], list[TargetSpec]],
                 metrics: Callable[[int], LiveMetrics], link_up: Callable[[], bool], confirm_after: int = 2,
                 latency_limit_ms: float = 200.0, loss_limit_pct: float = 10.0) -> None:
        self._repository = repository
        self._bus = bus
        self._specs = specs
        self._metrics = metrics
        self._link_up = link_up
        self.confirm_after = confirm_after
        self.latency_limit_ms = latency_limit_ms
        self.loss_limit_pct = loss_limit_pct
        self._lock = threading.Lock()
        # Failed checks since the last success, including checks that could not be sent.
        self._first_failure: dict[int, float] = {}
        self._failures: dict[int, int] = {}
        self._outage: Outage | None = None
        self.state = ConnectivityState(Connectivity.UNKNOWN, "Monitoring has not produced a result yet.")
        self._unsubscribe = bus.subscribe(Topic.MEASUREMENT, self._on_measurement)

    def close(self) -> None:
        self._unsubscribe()

    def reset(self) -> None:
        """Monitoring stopped: the state is unknown and the end of an open outage was not observed."""
        with self._lock:
            now = time.time()
            if self._outage is not None:
                self._repository.update(self._outage.id, ended_at=now, end_uncertain=True)
                self._outage = None
            self._first_failure.clear()
            self._failures.clear()
            self.state = ConnectivityState(Connectivity.UNKNOWN, "Monitoring is stopped.")
        self._bus.publish(Topic.CONNECTIVITY, self.state)

    def _on_measurement(self, payload: tuple[TargetSpec, Measurement]) -> None:
        spec, m = payload
        if not spec.is_internet:
            return
        with self._lock:
            if m.is_online:
                self._first_failure.pop(spec.id, None)
                self._failures.pop(spec.id, None)
            else:
                self._first_failure.setdefault(spec.id, m.timestamp)
                self._failures[spec.id] = self._failures.get(spec.id, 0) + 1
            changed, event = self._evaluate(m.timestamp)
            state = self.state
        if changed:
            self._bus.publish(Topic.CONNECTIVITY, state)
        if event is not None:
            self._bus.publish(Topic.OUTAGE, event)

    def _status_of(self, spec: TargetSpec) -> TargetStatus:
        x = self._metrics(spec.id)
        if x.last_measurement is None:
            ok: bool | None = None
        elif spec.id not in self._first_failure:
            ok = True
        elif self._failures.get(spec.id, 0) >= self.confirm_after:
            ok = False
        else:
            ok = None  # failing, but not confirmed yet
        return TargetStatus(spec.name, spec.role, ok, x.avg_ms, x.loss_pct)

    def _evaluate(self, now: float) -> tuple[bool, dict | None]:
        specs = [s for s in self._specs() if s.is_internet]
        statuses = [self._status_of(s) for s in specs]
        link = self._link_up()
        unconfirmed = [s for s, t in zip(specs, statuses, strict=True) if t.ok is None and s.id in self._first_failure]
        if link and unconfirmed and self.state.status is not Connectivity.UNKNOWN:
            return False, None  # wait for confirmation before changing the verdict
        new = classify(statuses, link, self.latency_limit_ms, self.loss_limit_pct)
        old = self.state
        same = new.status is old.status
        since = old.since if same else now
        if not same and new.status in RECORDED:
            failing = [self._first_failure[s.id] for s, t in zip(specs, statuses, strict=True)
                       if t.ok is False and s.id in self._first_failure]
            if failing and old.status not in RECORDED:
                since = min(failing)
        self.state = ConnectivityState(new.status, new.explanation, new.failed, now, since)
        if same:
            if self._outage is not None and new.failed:
                merged = sorted(set(self._outage.failed_targets.split(", ")) - {""} | set(new.failed))
                text = ", ".join(merged)
                if text != self._outage.failed_targets:
                    self._outage.failed_targets = text
                    self._repository.update(self._outage.id, failed_targets=text)
            return new.explanation != old.explanation, None
        return True, self._transition(new, since or now, now)

    def _transition(self, new: ConnectivityState, since: float, now: float) -> dict | None:
        event = None
        if self._outage is not None:
            closed, self._outage = self._outage, None
            closed.ended_at = max(since if new.status in RECORDED else now, closed.started_at)
            self._repository.update(closed.id, ended_at=closed.ended_at)
            event = {"phase": "recovered", "outage": closed, "state": new}
        if new.status in RECORDED:
            self._outage = self._repository.add(Outage(kind=new.status.value, started_at=since, description=new.explanation,
                                                       failed_targets=", ".join(new.failed)))
            event = {"phase": "started", "outage": self._outage, "state": new, "previous": event}
        return event
