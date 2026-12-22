"""Evaluates alert rules against live monitoring events."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from app.alerts.alert_rules import ALERT_TYPES, condition, default_rules
from app.core.event_bus import EventBus, Topic
from app.database.models import AlertRecord, AlertRule, NetworkEvent
from app.database.repositories import Repositories
from app.monitoring.metrics_collector import DeviceState, LiveMetrics, Measurement, StateChange
from app.monitoring.monitoring_target import TargetSpec
from app.monitoring.outage_detector import Connectivity

log = logging.getLogger(__name__)
_CONNECTIVITY_ALERTS = {Connectivity.INTERNET_OUTAGE: ("internet_lost",), Connectivity.LOCAL_FAILURE: ("internet_lost",),
                        Connectivity.GATEWAY_FAILURE: ("internet_lost", "gateway_unavailable"),
                        Connectivity.DNS_FAILURE: ("dns_failure",)}


@dataclass(frozen=True)
class AlertNotice:
    id: int
    alert_type: str
    title: str
    severity: str
    message: str
    timestamp: float
    device_id: int | None = None


class AlertEngine:
    """An alert fires once per episode; the cooldown limits repeated episodes."""

    def __init__(self, repos: Repositories, bus: EventBus, metrics: Callable[[int], LiveMetrics],
                 clock: Callable[[], float] = time.time) -> None:
        self._repos = repos
        self._bus = bus
        self._metrics = metrics
        self._clock = clock
        self._lock = threading.RLock()
        self._active: set[tuple[int, object]] = set()
        self._streak: dict[tuple[int, object], int] = {}
        self._last_fired: dict[tuple[int, object], float] = {}
        existing = repos.alert_rules.all()
        for rule in default_rules():
            if not any(r.alert_type == rule.alert_type and r.target_id is None for r in existing):
                repos.alert_rules.add(rule)
        self.reload_rules()
        self._unsubscribe = [bus.subscribe(Topic.MEASUREMENT, self._on_measurement),
                             bus.subscribe(Topic.STATE_CHANGED, self._on_state),
                             bus.subscribe(Topic.OUTAGE, self._on_outage)]

    def close(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()

    def reload_rules(self) -> None:
        with self._lock:
            self._rules = self._repos.alert_rules.all()

    def _rules_for(self, alert_type: str, target_id: int | None) -> list[AlertRule]:
        """A rule for a specific target, even a disabled one, replaces the general rule."""
        with self._lock:
            rules = [r for r in self._rules if r.alert_type == alert_type]
        specific = [r for r in rules if target_id is not None and r.target_id == target_id]
        return [r for r in (specific or [r for r in rules if r.target_id is None]) if r.is_enabled]

    # --- event handlers -----------------------------------------------------------------------

    def _on_measurement(self, payload: tuple[TargetSpec, Measurement]) -> None:
        spec, m = payload
        if m.is_online is None:
            return
        metrics = self._metrics(spec.id)
        for alert_type, info in ALERT_TYPES.items():
            if not info.per_target or alert_type == "device_online":
                continue
            if alert_type == "device_offline" and spec.is_internet:
                continue  # the outage detector judges these targets together
            for rule in self._rules_for(alert_type, spec.id):
                self._evaluate(rule, spec, condition(rule, metrics, spec.name), info.uses_consecutive)

    def _evaluate(self, rule: AlertRule, spec: TargetSpec, text: str | None, uses_consecutive: bool) -> None:
        key = (rule.id, spec.id)
        with self._lock:
            if text is None:
                self._active.discard(key)
                self._streak.pop(key, None)
                return
            self._streak[key] = self._streak.get(key, 0) + 1
            # device_offline already counts consecutive failures in its condition
            needed = rule.consecutive if uses_consecutive and rule.alert_type != "device_offline" else 1
            if key in self._active or self._streak[key] < needed:
                return
            if self._fire(rule, spec.id, text, spec.device_id):
                self._active.add(key)

    def _on_state(self, change: StateChange) -> None:
        if change.old is DeviceState.OFFLINE and change.new in (DeviceState.ONLINE, DeviceState.DEGRADED) and not change.spec.is_internet:
            for rule in self._rules_for("device_online", change.spec.id):
                self._fire(rule, change.spec.id, f"{change.spec.name} is responding again", change.spec.device_id)
        if DeviceState.OFFLINE in (change.old, change.new) and not change.spec.is_internet:
            offline = change.new is DeviceState.OFFLINE
            self.record_event("device_offline" if offline else "device_online", "critical" if offline else "info",
                              f"{change.spec.name}: {change.reason}", change.spec.device_id, change.timestamp)

    def _on_outage(self, event: dict) -> None:
        outage, state = event["outage"], event["state"]
        if event["phase"] == "started":
            self.record_event("outage_started", "critical", f"{outage.kind}: {state.explanation}", None, outage.started_at)
            for alert_type in _CONNECTIVITY_ALERTS.get(state.status, ()):
                for rule in self._rules_for(alert_type, None):
                    self._fire(rule, None, f"{outage.kind}. {state.explanation}")
        else:
            seconds = (outage.ended_at or outage.started_at) - outage.started_at
            self.record_event("outage_ended", "info", f"{outage.kind} ended after {seconds:.0f} s", None, outage.ended_at)

    def device_event(self, alert_type: str, device_id: int, message: str) -> None:
        """Called by discovery for ``new_device`` and ``device_disappeared``."""
        self.record_event(alert_type, ALERT_TYPES[alert_type].severity, message, device_id)
        for rule in self._rules_for(alert_type, None):
            self._fire(rule, device_id, message, device_id)

    # --- output -------------------------------------------------------------------------------

    def record_event(self, event_type: str, severity: str, text: str, device_id: int | None = None,
                     timestamp: float | None = None) -> None:
        if device_id is not None and self._repos.devices.get(device_id) is None:
            device_id = None
        row = self._repos.events.add(NetworkEvent(device_id=device_id, event_type=event_type, severity=severity,
                                                  description=text, timestamp=timestamp or self._clock()))
        self._bus.publish(Topic.NETWORK_EVENT, row)

    def _fire(self, rule: AlertRule, subject: object, message: str, device_id: int | None = None) -> bool:
        """Store and publish unless the cooldown for this rule and subject is still running."""
        now, key = self._clock(), (rule.id, subject)
        with self._lock:
            last = self._last_fired.get(key)
            if last is not None and now - last < rule.cooldown_seconds:
                return False
            self._last_fired[key] = now
        if device_id is not None and self._repos.devices.get(device_id) is None:
            device_id = None
        row = self._repos.alerts.add(AlertRecord(alert_type=rule.alert_type, severity=rule.severity, device_id=device_id,
                                                 message=message, created_at=now))
        log.info("Alert %s: %s", rule.alert_type, message)
        self._bus.publish(Topic.ALERT, AlertNotice(row.id, rule.alert_type, ALERT_TYPES[rule.alert_type].title,
                                                   rule.severity, message, now, device_id))
        return True
