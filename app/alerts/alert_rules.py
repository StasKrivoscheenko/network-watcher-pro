"""Alert types, their default rules and their pure conditions."""

from __future__ import annotations

from dataclasses import dataclass

from app.database.models import AlertRule
from app.monitoring.metrics_collector import LiveMetrics

SEVERITIES = ("info", "warning", "critical")


@dataclass(frozen=True)
class AlertType:
    key: str
    title: str
    severity: str
    threshold: float | None = None
    unit: str = ""
    consecutive: int = 1
    uses_consecutive: bool = False
    per_target: bool = False


ALERT_TYPES = {t.key: t for t in (
    AlertType("device_offline", "Device goes offline", "critical", consecutive=3, uses_consecutive=True, per_target=True),
    AlertType("device_online", "Device comes back online", "info", per_target=True),
    AlertType("high_latency", "High latency", "warning", 200, "ms", 3, True, True),
    AlertType("packet_loss", "Packet loss above threshold", "warning", 20, "%", 3, True, True),
    AlertType("high_jitter", "High jitter", "warning", 50, "ms", 3, True, True),
    AlertType("internet_lost", "Internet connection lost", "critical"),
    AlertType("gateway_unavailable", "Gateway unavailable", "critical"),
    AlertType("dns_failure", "DNS failure", "warning"),
    AlertType("new_device", "New device detected", "info"),
    AlertType("device_disappeared", "Device disappeared", "warning"),
    AlertType("target_unstable", "Monitoring target unstable", "warning", 4, "changes / 10 min", per_target=True),
)}


def default_rules() -> list[AlertRule]:
    return [AlertRule(alert_type=t.key, severity=t.severity, threshold=t.threshold, consecutive=t.consecutive,
                      cooldown_seconds=300, is_enabled=True) for t in ALERT_TYPES.values()]


def condition(rule: AlertRule, m: LiveMetrics, name: str) -> str | None:
    """Alert text when the metrics exceed a per-measurement rule, otherwise None."""
    limit = rule.threshold or 0.0
    if rule.alert_type == "device_offline" and m.consecutive_failures >= rule.consecutive:
        return f"{name} does not respond ({m.consecutive_failures} consecutive failures)"
    if rule.alert_type == "high_latency" and m.last_ms is not None and m.last_ms > limit:
        return f"{name}: latency {m.last_ms:.0f} ms exceeds {limit:.0f} ms"
    if rule.alert_type == "packet_loss" and m.samples >= 5 and m.loss_pct is not None and m.loss_pct > limit:
        return f"{name}: packet loss {m.loss_pct:.0f}% exceeds {limit:.0f}% over the last {m.samples} checks"
    if rule.alert_type == "high_jitter" and m.samples >= 5 and m.jitter_ms is not None and m.jitter_ms > limit:
        return f"{name}: jitter {m.jitter_ms:.0f} ms exceeds {limit:.0f} ms"
    if rule.alert_type == "target_unstable" and m.transitions >= max(limit, 1):
        return f"{name} is unstable: {m.transitions} status changes in ten minutes"
    return None
