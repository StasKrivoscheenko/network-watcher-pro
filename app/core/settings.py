"""Typed application settings, persisted in the ``settings`` table."""

from __future__ import annotations

import ipaddress
import json
import logging
import threading
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.paths import bundle_root

log = logging.getLogger(__name__)


class AppSettings(BaseModel):
    model_config = ConfigDict(extra="ignore", validate_assignment=True)

    theme: Literal["dark", "light"] = "dark"
    sidebar_collapsed: bool = False
    close_to_tray: bool = True
    autostart_monitoring: bool = True
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    authorized_scopes: list[str] = Field(default_factory=list)
    scan_concurrency: int = Field(32, ge=1, le=128)
    scan_timeout_ms: int = Field(800, ge=100, le=10_000)
    scan_retries: int = Field(1, ge=0, le=5)
    max_scan_hosts: int = Field(4096, ge=1, le=65_536)
    port_concurrency: int = Field(16, ge=1, le=64)
    port_timeout_ms: int = Field(1500, ge=100, le=10_000)
    monitor_concurrency: int = Field(32, ge=1, le=128)
    default_interval_s: float = Field(10, ge=1, le=86_400)
    default_timeout_ms: int = Field(1000, ge=100, le=30_000)
    default_retries: int = Field(1, ge=0, le=5)
    offline_after_failures: int = Field(3, ge=1, le=100)
    degraded_latency_ms: float = Field(150, gt=0)
    degraded_loss_pct: float = Field(10, ge=0, le=100)
    internet_latency_ms: float = Field(200, gt=0)
    retention_results_days: int = Field(30, ge=1, le=3650)
    retention_traffic_days: int = Field(30, ge=1, le=3650)
    retention_events_days: int = Field(180, ge=1, le=3650)
    traffic_store_interval_s: int = Field(10, ge=1, le=3600)
    public_ip_lookup: bool = False
    public_ip_url: str = "https://api.ipify.org"
    desktop_notifications: bool = True
    alert_sound: bool = False
    webhook_enabled: bool = False
    webhook_url_protected: str = ""
    dashboard_widgets: list[str] = Field(default_factory=list)

    @field_validator("authorized_scopes")
    @classmethod
    def _networks(cls, value: list[str]) -> list[str]:
        return sorted({str(ipaddress.ip_network(item.strip(), strict=False)) for item in value if item.strip()})

    @field_validator("public_ip_url")
    @classmethod
    def _https_only(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("must be an https:// address")
        return value


class SettingsStore(Protocol):
    def load(self) -> dict[str, str]: ...
    def save(self, values: dict[str, str]) -> None: ...


def load_defaults() -> dict[str, Any]:
    path = bundle_root() / "config" / "default_settings.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.exception("Could not read %s; using built-in defaults", path)
        return {}


class SettingsManager:
    def __init__(self, store: SettingsStore) -> None:
        self._store = store
        self._lock = threading.Lock()
        self.current = self._load()

    def _load(self) -> AppSettings:
        settings = AppSettings(**load_defaults())
        for key, raw in self._store.load().items():
            if key not in AppSettings.model_fields:
                continue
            try:
                setattr(settings, key, json.loads(raw))
            except (ValueError, ValidationError) as exc:
                log.warning("Ignoring invalid stored setting %s: %s", key, type(exc).__name__)
        return settings

    def update(self, **changes: Any) -> AppSettings:
        """Validate and persist; nothing is changed when any value is invalid."""
        with self._lock:
            updated = AppSettings.model_validate({**self.current.model_dump(), **changes})
            self._store.save({key: json.dumps(getattr(updated, key)) for key in changes})
            self.current = updated
            return updated
