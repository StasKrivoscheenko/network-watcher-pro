"""Device inventory: merging discovery results, editing and monitoring configuration."""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass
from typing import Any

from app.alerts.alert_engine import AlertEngine
from app.core.event_bus import EventBus, Topic
from app.core.settings import SettingsManager
from app.core.validation import ScanRange, ValidationError, normalize_mac, validate_host
from app.database.models import DEVICE_TYPES, Device, MonitoringTarget
from app.database.repositories import Repositories
from app.monitoring.monitoring_engine import MonitoringEngine
from app.network.network_discovery import DiscoveryResult
from app.network.vendor_lookup import lookup_vendor

log = logging.getLogger(__name__)
METHODS = ("icmp", "tcp")


@dataclass(frozen=True)
class MonitorConfig:
    method: str = "icmp"
    port: int | None = None
    interval_s: float = 10
    timeout_s: float = 1
    retries: int = 1
    duration_s: float | None = None
    latency_threshold_ms: float | None = None
    loss_threshold_pct: float | None = None

    def validate(self) -> None:
        if self.method not in METHODS:
            raise ValidationError("Choose ICMP or TCP monitoring.")
        if self.method == "tcp" and not (self.port and 1 <= self.port <= 65535):
            raise ValidationError("TCP monitoring needs a port between 1 and 65535.")
        if not 1 <= self.interval_s <= 86_400:
            raise ValidationError("The interval must be between 1 second and 1 day.")
        if not 0.1 <= self.timeout_s <= 30:
            raise ValidationError("The timeout must be between 0.1 and 30 seconds.")
        if not 0 <= self.retries <= 5:
            raise ValidationError("Retries must be between 0 and 5.")


@dataclass(frozen=True)
class MergeSummary:
    new: int
    updated: int
    disappeared: int


class DeviceService:
    def __init__(self, repos: Repositories, bus: EventBus, engine: MonitoringEngine, alerts: AlertEngine,
                 settings: SettingsManager) -> None:
        self._repos = repos
        self._bus = bus
        self._engine = engine
        self._alerts = alerts
        self._settings = settings

    # --- inventory ----------------------------------------------------------------------------

    def _clean(self, values: dict[str, Any]) -> dict[str, Any]:
        clean = dict(values)
        if "ip_address" in clean:
            clean["ip_address"] = validate_host(clean["ip_address"])
        if "mac_address" in clean:
            clean["mac_address"] = normalize_mac(clean["mac_address"])
            if not clean.get("vendor"):
                clean["vendor"] = lookup_vendor(clean["mac_address"])
        if clean.get("device_type", "Unknown") not in DEVICE_TYPES:
            raise ValidationError("Unknown device type.")
        if "tags" in clean:
            clean["tags"] = ", ".join(dict.fromkeys(t.strip() for t in clean["tags"].split(",") if t.strip()))
        return clean

    def add(self, **values: Any) -> Device:
        clean = self._clean(values)
        if self._repos.devices.by_ip(clean["ip_address"]):
            raise ValidationError(f"A device with the address {clean['ip_address']} already exists.")
        device = self._repos.devices.add(Device(detection_method="Manual", **clean))
        self._bus.publish(Topic.DEVICES_CHANGED)
        return device

    def edit(self, device_id: int, **values: Any) -> None:
        clean = self._clean(values)
        if "ip_address" in clean:
            other = self._repos.devices.by_ip(clean["ip_address"])
            if other is not None and other.id != device_id:
                raise ValidationError(f"A device with the address {clean['ip_address']} already exists.")
        self._repos.devices.update(device_id, **clean)
        target = self._repos.targets.for_device(device_id)
        device = self._repos.devices.get(device_id)
        if target is not None and device is not None:
            self._repos.targets.update(target.id, target_address=device.ip_address, name=device.label)
            self._engine.reload()
        self._bus.publish(Topic.DEVICES_CHANGED)

    def delete(self, device_ids: list[int]) -> None:
        for device_id in device_ids:
            self._repos.devices.delete(device_id)
            self._repos.topology.remove_node(f"device:{device_id}")
        self._engine.reload()
        self._bus.publish(Topic.DEVICES_CHANGED)

    # --- monitoring ---------------------------------------------------------------------------

    def default_config(self) -> MonitorConfig:
        s = self._settings.current
        return MonitorConfig(interval_s=s.default_interval_s, timeout_s=s.default_timeout_ms / 1000, retries=s.default_retries)

    def config_of(self, device_id: int) -> MonitorConfig:
        t = self._repos.targets.for_device(device_id)
        if t is None:
            return self.default_config()
        return MonitorConfig(t.monitoring_method, t.port, t.interval_seconds, t.timeout_seconds, t.retry_count,
                             t.duration_seconds, t.latency_threshold_ms, t.loss_threshold_pct)

    def monitor(self, device_ids: list[int], enabled: bool, config: MonitorConfig | None = None) -> None:
        """Enable or disable monitoring. History is kept when monitoring is disabled."""
        if config is not None:
            config.validate()
        for device_id in device_ids:
            device = self._repos.devices.get(device_id)
            if device is None:
                continue
            target = self._repos.targets.for_device(device_id)
            if enabled:
                c = config or self.config_of(device_id)
                values = dict(name=device.label, target_address=device.ip_address, monitoring_method=c.method, port=c.port,
                              interval_seconds=c.interval_s, timeout_seconds=c.timeout_s, retry_count=c.retries,
                              duration_seconds=c.duration_s, started_at=time.time(), latency_threshold_ms=c.latency_threshold_ms,
                              loss_threshold_pct=c.loss_threshold_pct, is_enabled=True)
                if target is None:
                    self._repos.targets.add(MonitoringTarget(device_id=device_id, role="device", **values))
                else:
                    self._repos.targets.update(target.id, **values)
            elif target is not None:
                self._repos.targets.update(target.id, is_enabled=False)
            self._repos.devices.update(device_id, is_monitored=enabled)
        self._engine.reload()
        self._bus.publish(Topic.TARGETS_CHANGED)
        self._bus.publish(Topic.DEVICES_CHANGED)

    # --- discovery ----------------------------------------------------------------------------

    def merge_discovery(self, scan: ScanRange, result: DiscoveryResult, started_at: float) -> MergeSummary:
        """Store a scan, update the inventory and report new and missing devices."""
        previous = next((s for s in self._repos.scans.recent("discovery") if s.status == "Completed" and s.target_range == str(scan)), None)
        baseline = previous is None and not any(d.last_seen for d in self._repos.devices.all() if self._in(scan, d.ip_address))
        found_ips = {h.ip for h in result.hosts}
        new = updated = gone = 0
        for host in result.hosts:
            online = host.status == "Online"
            fields: dict[str, Any] = {"detection_method": ", ".join(host.methods)}
            for name, value in (("mac_address", host.mac), ("hostname", host.hostname), ("vendor", host.vendor),
                                ("last_response_ms", host.response_ms), ("last_seen", host.seen_at if online else None)):
                if value:
                    fields[name] = value
            device = self._repos.devices.by_ip(host.ip)
            if device is None and host.mac:
                moved = [d for d in self._repos.devices.by_mac(host.mac)
                         if self._in(scan, d.ip_address) and d.ip_address not in found_ips]
                if len(moved) == 1 and not result.cancelled:
                    device = moved[0]
                    self._alerts.record_event("ip_changed", "info", f"{device.label} moved from {device.ip_address} to {host.ip}", device.id)
                    fields["ip_address"] = host.ip
                    target = self._repos.targets.for_device(device.id)
                    if target is not None:
                        self._repos.targets.update(target.id, target_address=host.ip)
            if device is None:
                device = self._repos.devices.add(Device(ip_address=host.ip, device_type=host.device_type, **fields))
                host.first_seen = device.created_at
                new += 1
                text = f"New device {device.label} ({host.ip}{', ' + host.vendor if host.vendor else ''})"
                if baseline:  # the first scan is the reference, not a series of alerts
                    self._alerts.record_event("new_device", "info", text, device.id)
                else:
                    self._alerts.device_event("new_device", device.id, text)
                continue
            if device.mac_address and host.mac and device.mac_address != host.mac:
                self._alerts.record_event("mac_changed", "warning", f"{host.ip} is now used by {host.mac} instead of {device.mac_address}", device.id)
            if device.device_type == "Unknown":
                fields["device_type"] = host.device_type
            host.first_seen = device.created_at
            self._repos.devices.update(device.id, **fields)
            updated += 1
        if not result.cancelled and previous is not None:
            for device in self._repos.devices.all():
                if (self._in(scan, device.ip_address) and device.ip_address not in found_ips
                        and device.last_seen is not None and device.last_seen >= previous.started_at):
                    gone += 1
                    self._alerts.device_event("device_disappeared", device.id,
                                              f"{device.label} ({device.ip_address}) was present before but did not answer this scan")
        self._repos.scans.record("discovery", str(scan), started_at, "Cancelled" if result.cancelled else "Completed",
                                 f"{len(result.hosts)} devices in {result.scanned} of {result.total} addresses, {new} new",
                                 [asdict(h) for h in result.hosts])
        self._engine.reload()
        self._bus.publish(Topic.DEVICES_CHANGED)
        return MergeSummary(new, updated, gone)

    @staticmethod
    def _in(scan: ScanRange, address: str) -> bool:
        try:
            return address in scan
        except ValueError:
            return False  # devices may be registered by host name
