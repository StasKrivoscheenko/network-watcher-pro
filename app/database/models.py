"""ORM models. All timestamps are UTC seconds since the epoch (float)."""

from __future__ import annotations

import time

from sqlalchemy import ForeignKey, Index, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

DEVICE_TYPES = ("Router", "Switch", "Server", "Workstation", "Laptop", "Printer", "IP Camera",
                "NAS", "Access Point", "IoT Device", "Unknown")


class Base(DeclarativeBase):
    pass


class Device(Base):
    __tablename__ = "devices"
    id: Mapped[int] = mapped_column(primary_key=True)
    ip_address: Mapped[str] = mapped_column(unique=True)
    mac_address: Mapped[str] = mapped_column(default="", index=True)
    hostname: Mapped[str] = mapped_column(default="")
    vendor: Mapped[str] = mapped_column(default="")
    device_type: Mapped[str] = mapped_column(default="Unknown")
    description: Mapped[str] = mapped_column(default="")
    group_name: Mapped[str] = mapped_column(default="")
    tags: Mapped[str] = mapped_column(default="")
    detection_method: Mapped[str] = mapped_column(default="")
    is_monitored: Mapped[bool] = mapped_column(default=False)
    is_critical: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[float] = mapped_column(default=time.time)
    updated_at: Mapped[float] = mapped_column(default=time.time, onupdate=time.time)
    last_seen: Mapped[float | None]
    last_response_ms: Mapped[float | None]

    @property
    def label(self) -> str:
        return self.hostname or self.ip_address


class MonitoringTarget(Base):
    __tablename__ = "monitoring_targets"
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(default="")
    role: Mapped[str] = mapped_column(default="device")  # device | gateway | external | dns
    target_address: Mapped[str]
    monitoring_method: Mapped[str] = mapped_column(default="icmp")  # icmp | tcp | dns
    port: Mapped[int | None]
    interval_seconds: Mapped[float] = mapped_column(default=10.0)
    timeout_seconds: Mapped[float] = mapped_column(default=1.0)
    retry_count: Mapped[int] = mapped_column(default=1)
    duration_seconds: Mapped[float | None]  # None: until stopped
    started_at: Mapped[float | None]
    latency_threshold_ms: Mapped[float | None]
    loss_threshold_pct: Mapped[float | None]
    is_enabled: Mapped[bool] = mapped_column(default=True)


class MonitoringResult(Base):
    __tablename__ = "monitoring_results"
    __table_args__ = (Index("ix_results_target_time", "target_id", "timestamp"),
                      Index("ix_results_time", "timestamp"))
    id: Mapped[int] = mapped_column(primary_key=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("monitoring_targets.id", ondelete="CASCADE"))
    timestamp: Mapped[float]
    is_online: Mapped[bool | None]  # None: could not be determined
    response_time_ms: Mapped[float | None]
    sent: Mapped[int]
    received: Mapped[int]
    packet_loss: Mapped[float | None]
    error_message: Mapped[str | None]


class NetworkEvent(Base):
    __tablename__ = "network_events"
    __table_args__ = (Index("ix_events_device_time", "device_id", "timestamp"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id", ondelete="SET NULL"))
    event_type: Mapped[str]
    severity: Mapped[str]
    description: Mapped[str]
    timestamp: Mapped[float] = mapped_column(index=True)


class NetworkInterface(Base):
    __tablename__ = "network_interfaces"
    id: Mapped[int] = mapped_column(primary_key=True)
    interface_name: Mapped[str] = mapped_column(unique=True)
    mac_address: Mapped[str] = mapped_column(default="")
    ip_address: Mapped[str] = mapped_column(default="")
    interface_type: Mapped[str] = mapped_column(default="")


class TrafficStatistic(Base):
    """Bytes and packets transferred during the ``period_s`` seconds before ``timestamp``."""

    __tablename__ = "traffic_statistics"
    __table_args__ = (Index("ix_traffic_iface_time", "interface_id", "timestamp"),
                      Index("ix_traffic_time", "timestamp"))
    id: Mapped[int] = mapped_column(primary_key=True)
    interface_id: Mapped[int] = mapped_column(ForeignKey("network_interfaces.id", ondelete="CASCADE"))
    timestamp: Mapped[float]
    period_s: Mapped[float]
    bytes_received: Mapped[int]
    bytes_sent: Mapped[int]
    packets_received: Mapped[int]
    packets_sent: Mapped[int]
    errors: Mapped[int] = mapped_column(default=0)
    dropped: Mapped[int] = mapped_column(default=0)


class ScanRecord(Base):
    __tablename__ = "scan_history"
    __table_args__ = (Index("ix_scans_type_time", "scan_type", "started_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    scan_type: Mapped[str]  # discovery | ports | dns | traceroute
    target_range: Mapped[str]
    started_at: Mapped[float]
    completed_at: Mapped[float | None]
    status: Mapped[str]
    results_summary: Mapped[str] = mapped_column(default="")
    results_json: Mapped[str] = mapped_column(default="[]")


class AlertRule(Base):
    __tablename__ = "alert_rules"
    id: Mapped[int] = mapped_column(primary_key=True)
    alert_type: Mapped[str]
    target_id: Mapped[int | None] = mapped_column(ForeignKey("monitoring_targets.id", ondelete="CASCADE"))
    severity: Mapped[str] = mapped_column(default="warning")
    threshold: Mapped[float | None]
    consecutive: Mapped[int] = mapped_column(default=1)
    cooldown_seconds: Mapped[int] = mapped_column(default=300)
    is_enabled: Mapped[bool] = mapped_column(default=True)


class AlertRecord(Base):
    __tablename__ = "alert_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    alert_type: Mapped[str]
    severity: Mapped[str]
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id", ondelete="SET NULL"))
    message: Mapped[str]
    created_at: Mapped[float] = mapped_column(index=True)
    acknowledged_at: Mapped[float | None]


class Outage(Base):
    __tablename__ = "outages"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str]
    started_at: Mapped[float] = mapped_column(index=True)
    ended_at: Mapped[float | None]
    end_uncertain: Mapped[bool] = mapped_column(default=False)
    failed_targets: Mapped[str] = mapped_column(default="")
    description: Mapped[str] = mapped_column(default="")


class MonitoringSession(Base):
    """Periods in which the monitoring engine was actually running."""

    __tablename__ = "monitoring_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[float]
    last_active_at: Mapped[float]


class PingSession(Base):
    __tablename__ = "ping_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    target: Mapped[str]
    started_at: Mapped[float] = mapped_column(index=True)
    ended_at: Mapped[float]
    sent: Mapped[int]
    received: Mapped[int]
    min_ms: Mapped[float | None]
    avg_ms: Mapped[float | None]
    max_ms: Mapped[float | None]
    jitter_ms: Mapped[float | None]
    samples_json: Mapped[str] = mapped_column(default="[]")


class ScanProfile(Base):
    __tablename__ = "scan_profiles"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    config_json: Mapped[str]


class TopologyLink(Base):
    __tablename__ = "topology_links"
    __table_args__ = (UniqueConstraint("source", "target"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str]
    target: Mapped[str]
    kind: Mapped[str] = mapped_column(default="manual")  # manual | discovered
    label: Mapped[str] = mapped_column(default="")


class TopologyPosition(Base):
    __tablename__ = "topology_positions"
    node_key: Mapped[str] = mapped_column(primary_key=True)
    x: Mapped[float]
    y: Mapped[float]


class IntegrationProfile(Base):
    __tablename__ = "integration_profiles"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str]  # snmp | mikrotik | ssh
    name: Mapped[str]
    config_json: Mapped[str]
    secrets_protected: Mapped[str] = mapped_column(default="")


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str]
