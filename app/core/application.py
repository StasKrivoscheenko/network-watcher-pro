"""Composition root: creates, starts and stops all services. Independent of the user interface."""

from __future__ import annotations

import logging
from pathlib import Path

from app.alerts.alert_engine import AlertEngine
from app.alerts.notification_service import NotificationService
from app.core.event_bus import EventBus, Topic
from app.core.logger import setup_logging
from app.core.paths import data_dir
from app.core.settings import AppSettings, SettingsManager
from app.database.database import Database
from app.database.models import MonitoringTarget
from app.database.repositories import Repositories
from app.diagnostics.diagnostic_engine import DiagnosticEngine
from app.monitoring.metrics_collector import Thresholds
from app.monitoring.monitoring_engine import MonitoringEngine
from app.monitoring.monitoring_target import AUTO_GATEWAY
from app.monitoring.outage_detector import OutageDetector
from app.network.interface_manager import primary_interface
from app.network.traffic_monitor import TrafficMonitor
from app.services.device_service import DeviceService
from app.services.history_service import HistoryService
from app.services.report_service import ReportService
from app.topology.topology_engine import TopologyEngine

log = logging.getLogger(__name__)
DEFAULT_INTERNET_TARGETS = (
    ("Default gateway", "gateway", AUTO_GATEWAY, "icmp"),
    ("Cloudflare 1.1.1.1", "external", "1.1.1.1", "icmp"),
    ("Google 8.8.8.8", "external", "8.8.8.8", "icmp"),
    ("DNS lookup of example.com", "dns", "example.com", "dns"),
)


def thresholds_from(settings: AppSettings) -> Thresholds:
    return Thresholds(settings.offline_after_failures, settings.degraded_latency_ms, settings.degraded_loss_pct)


class AppContext:
    """Everything the user interface needs; also usable without one."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or data_dir()
        self.log_path = setup_logging(self.directory / "logs")
        self.db = Database(self.directory / "network_watcher.db")
        self.repos = Repositories(self.db)
        self.settings = SettingsManager(self.repos.settings)
        logging.getLogger().setLevel(self.settings.current.log_level)
        self.bus = EventBus()
        s = self.settings.current
        self._seed_internet_targets()
        self.engine = MonitoringEngine(self.repos, self.bus, s.monitor_concurrency, thresholds_from(s))
        self.outages = OutageDetector(self.repos.outages, self.bus, lambda: self.engine.specs, self.engine.collector.metrics,
                                      lambda: primary_interface() is not None, 2, s.internet_latency_ms, s.degraded_loss_pct)
        self.alerts = AlertEngine(self.repos, self.bus, self.engine.collector.metrics)
        self.notifications = NotificationService(self.bus, lambda: self.settings.current)
        self.traffic = TrafficMonitor(self.repos.traffic, self.bus, store_every_s=s.traffic_store_interval_s)
        self.devices = DeviceService(self.repos, self.bus, self.engine, self.alerts, self.settings)
        self.history = HistoryService(self.repos, self.settings)
        self.reports = ReportService(self.repos)
        self.topology = TopologyEngine(self.repos, self.engine.collector.metrics)
        self.diagnostics = DiagnosticEngine(self.repos, self.engine)

    def _seed_internet_targets(self) -> None:
        """Create the default internet targets once; later deletions by the user are respected."""
        if "internet_targets_seeded" in self.repos.settings.load():
            return
        for name, role, address, method in DEFAULT_INTERNET_TARGETS:
            self.repos.targets.add(MonitoringTarget(name=name, role=role, target_address=address, monitoring_method=method,
                                                    interval_seconds=5, timeout_seconds=2, retry_count=0))
        self.repos.settings.save({"internet_targets_seeded": "true"})

    @property
    def known_hosts(self) -> Path:
        return self.directory / "ssh_known_hosts"

    def start(self) -> None:
        """Restore the monitoring session of the previous run."""
        stale = self.repos.outages.close_stale(self.repos.sessions.last_active())
        if stale:
            log.info("%d outages from the previous run were closed with an uncertain end", stale)
        self.traffic.start()
        self.history.start()
        if self.settings.current.autostart_monitoring:
            self.engine.start()

    def start_monitoring(self) -> None:
        self.engine.start()

    def stop_monitoring(self) -> None:
        self.engine.stop()
        self.outages.reset()

    def update_settings(self, **changes) -> AppSettings:
        settings = self.settings.update(**changes)
        self.engine.collector.thresholds = thresholds_from(settings)
        self.outages.latency_limit_ms = settings.internet_latency_ms
        self.outages.loss_limit_pct = settings.degraded_loss_pct
        self.traffic.store_every_s = settings.traffic_store_interval_s
        logging.getLogger().setLevel(settings.log_level)
        self.bus.publish(Topic.SETTINGS_CHANGED, settings)
        return settings

    def shutdown(self) -> None:
        """Stop workers in dependency order so that all measurements are stored."""
        log.info("Shutting down")
        for step in (self.stop_monitoring, self.traffic.stop, self.history.stop, self.alerts.close, self.outages.close,
                     self.notifications.close, self.db.close):
            try:
                step()
            except Exception:
                log.exception("Shutdown step %s failed", getattr(step, "__qualname__", step))
