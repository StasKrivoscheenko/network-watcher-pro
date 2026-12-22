from __future__ import annotations

import time

from pydantic import ValidationError as SettingsError
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QLineEdit, QPlainTextEdit, QSpinBox, QTabWidget, QVBoxLayout, QWidget

from app.alerts.alert_engine import AlertNotice
from app.alerts.notification_service import post_webhook, validate_webhook
from app.core.dependency_manager import capabilities
from app.core.paths import is_portable
from app.core.secrets import SecretError, protect, unprotect
from app.services.formatting import size
from app.ui.common import Page, button, label, row
from app.ui.widgets.device_table import Column, DataTable
from app.ui.workers import Task

NUMBERS = {
    "Monitoring": (("default_interval_s", "Default interval", 1, 86_400, " s"), ("default_timeout_ms", "Default timeout", 100, 30_000, " ms"), ("default_retries", "Default retries", 0, 5, ""),
                   ("offline_after_failures", "Offline after consecutive failures", 1, 100, ""), ("degraded_latency_ms", "Degraded above latency", 1, 60_000, " ms"), ("degraded_loss_pct", "Degraded above packet loss", 0, 100, " %"),
                   ("internet_latency_ms", "Internet degraded above latency", 1, 60_000, " ms"), ("monitor_concurrency", "Simultaneous checks (after restart)", 1, 128, "")),
    "Scanning": (("scan_concurrency", "Discovery concurrency", 1, 128, ""), ("scan_timeout_ms", "Discovery timeout", 100, 10_000, " ms"), ("scan_retries", "Discovery retries", 0, 5, ""), ("max_scan_hosts", "Maximum addresses per scan", 1, 65_536, ""),
                 ("port_concurrency", "Port scan concurrency", 1, 64, ""), ("port_timeout_ms", "Port scan timeout", 100, 10_000, " ms")),
    "Data": (("retention_results_days", "Keep measurements", 1, 3650, " days"), ("retention_traffic_days", "Keep traffic statistics", 1, 3650, " days"), ("retention_events_days", "Keep events, alerts, outages and scans", 1, 3650, " days"),
             ("traffic_store_interval_s", "Store traffic every", 1, 3600, " s")),
}


class SettingsPage(Page):
    title = "Settings"

    def build(self) -> None:
        s = self.ctx.settings.current
        self.controls: dict[str, QWidget] = {}
        self._task: Task | None = None
        self.tabs = QTabWidget()
        general = self._tab("General")
        theme = QComboBox()
        theme.addItems(["dark", "light"])
        theme.setCurrentText(s.theme)
        self._add(general, "theme", "Theme (after restart)", theme)
        self._check(general, "autostart_monitoring", "Resume monitoring when the application starts", s)
        self._check(general, "close_to_tray", "Keep monitoring in the notification area when the window is closed", s)
        level = QComboBox()
        level.addItems(["DEBUG", "INFO", "WARNING", "ERROR"])
        level.setCurrentText(s.log_level)
        self._add(general, "log_level", "Log level", level)
        self._check(general, "public_ip_lookup", "Show the public IP address on the dashboard", s)
        self._add(general, "public_ip_url", "Lookup service", QLineEdit(s.public_ip_url))
        general.addRow(label("When enabled, the dashboard contacts this service every 15 minutes. It sees your public IP address. No other data is sent.", "muted", True))
        self._numbers(self._tab("Monitoring"), "Monitoring", s)
        scanning = self._tab("Scanning")
        self._numbers(scanning, "Scanning", s)
        self.scopes = QPlainTextEdit("\n".join(s.authorized_scopes))
        self.scopes.setFixedSize(420, 120)
        self.scopes.setPlaceholderText("One network per line, for example 192.168.1.0/24")
        scanning.addRow("Authorized networks", self.scopes)
        scanning.addRow(label("Discovery and port scans are limited to these networks. List only networks that you own or may test.", "muted", True))
        notify = self._tab("Notifications")
        self._check(notify, "desktop_notifications", "Show Windows notifications", s)
        self._check(notify, "alert_sound", "Play a sound", s)
        self._check(notify, "webhook_enabled", "Send alerts to a webhook", s)
        self.webhook = QLineEdit()
        self.webhook.setEchoMode(QLineEdit.EchoMode.Password)
        self.webhook.setPlaceholderText("Saved. Enter a new address to replace it" if s.webhook_url_protected else "https://…")
        self.webhook.setMinimumWidth(420)
        notify.addRow("Webhook address", self.webhook)
        notify.addRow("", row(button("Send test alert", self._test_webhook), button("Remove address", self._remove_webhook), None))
        notify.addRow(label("Alerts leave this computer only when the webhook is enabled. The address is encrypted for your Windows account.", "muted", True))
        data = self._tab("Data")
        self._numbers(data, "Data", s)
        self.location = label("", "muted")
        data.addRow("Location", self.location)
        self.compact = button("Apply retention and compact", self._compact)
        data.addRow("", row(self.compact, button("Open data folder", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.ctx.directory)))), None))
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.addWidget(label("Everything essential works without administrator rights or drivers. Nothing is ever installed automatically.", "muted", True))
        self.capabilities = DataTable([Column("Feature", lambda c: c.name, width=230), Column("Available", lambda c: "Yes" if c.available else "No", width=90, status=lambda c: "Online" if c.available else "Unknown"),
                                       Column("Needed", lambda c: "Required" if c.required else "Optional", width=85), Column("Details", lambda c: c.detail, width=450), Column("Alternative", lambda c: c.alternative)], key=lambda c: c.key)
        layout.addWidget(self.capabilities, 1)
        self.tabs.addTab(holder, "Capabilities")
        self.body.addWidget(self.tabs, 1)
        self.actions_row.addWidget(button("Save", self.save, True))

    def _tab(self, title: str) -> QFormLayout:
        holder = QWidget()
        form = QFormLayout(holder)
        form.setContentsMargins(0, 16, 0, 0)
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(20)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
        self.tabs.addTab(holder, title)
        return form

    def _add(self, form: QFormLayout, name: str, text: str, widget: QWidget) -> None:
        self.controls[name] = widget
        widget.setMinimumWidth(180)
        form.addRow(text, widget)

    def _check(self, form: QFormLayout, name: str, text: str, settings) -> None:
        box = QCheckBox(text)
        box.setChecked(getattr(settings, name))
        self.controls[name] = box
        form.addRow("", box)

    def _numbers(self, form: QFormLayout, group: str, settings) -> None:
        for name, text, low, high, suffix in NUMBERS[group]:
            value = getattr(settings, name)
            box = QDoubleSpinBox() if isinstance(value, float) else QSpinBox()
            if isinstance(box, QDoubleSpinBox):
                box.setDecimals(0)
            box.setRange(low, high)
            box.setSuffix(suffix)
            box.setValue(value)
            self._add(form, name, text, box)

    def refresh(self) -> None:
        self.scopes.setPlainText("\n".join(self.ctx.settings.current.authorized_scopes))
        self.capabilities.set_rows(capabilities())
        self.location.setText(f"{self.ctx.directory}\nDatabase: {size(self.ctx.db.size_bytes())}{', portable mode' if is_portable() else ''}\nLog: {self.ctx.log_path}")

    def save(self) -> None:
        values: dict[str, object] = {}
        for name, w in self.controls.items():
            values[name] = w.isChecked() if isinstance(w, QCheckBox) else w.currentText() if isinstance(w, QComboBox) else w.text().strip() if isinstance(w, QLineEdit) else w.value()
        values["authorized_scopes"] = [x for x in self.scopes.toPlainText().replace(",", "\n").splitlines() if x.strip()]
        try:
            if self.webhook.text().strip():
                values["webhook_url_protected"] = protect(validate_webhook(self.webhook.text()))
            if values["webhook_enabled"] and not (values.get("webhook_url_protected") or self.ctx.settings.current.webhook_url_protected):
                raise ValueError("Enter a webhook address before enabling the webhook.")
            self.ctx.update_settings(**values)
        except SettingsError as exc:
            self.error("\n".join(f"{e['loc'][0]}: {e['msg']}" for e in exc.errors()))
            return
        except (ValueError, SecretError) as exc:
            self.error(exc)
            return
        if self.webhook.text():
            self.webhook.clear()
            self.webhook.setPlaceholderText("Saved. Enter a new address to replace it")
        self.window_.notify("Settings saved", "New monitoring defaults apply to devices you add from now on.", "ok")
        self.refresh()

    def _remove_webhook(self) -> None:
        self.ctx.update_settings(webhook_enabled=False, webhook_url_protected="")
        self.controls["webhook_enabled"].setChecked(False)
        self.webhook.clear()
        self.webhook.setPlaceholderText("https://…")

    def _test_webhook(self) -> None:
        try:
            url = validate_webhook(self.webhook.text() or unprotect(self.ctx.settings.current.webhook_url_protected))
        except (ValueError, SecretError) as exc:
            self.error(exc)
            return
        notice = AlertNotice(0, "test", "Test alert", "info", "This is a test message from Network Watcher Pro.", time.time())
        self._task = Task(lambda _t, _e: post_webhook(url, [notice]), lambda _r: self.window_.notify("Webhook works", "The server accepted the test alert.", "ok"), on_error=self.error)

    def _compact(self) -> None:
        self.compact.setEnabled(False)
        before = self.ctx.db.size_bytes()

        def work(_token, _emit):
            removed = self.ctx.history.apply_retention()
            self.ctx.db.compact()
            return removed

        def done(removed: int) -> None:
            self.window_.notify("Database compacted", f"{removed:,} expired rows removed. {size(before)} before, {size(self.ctx.db.size_bytes())} now.", "ok")
            self.refresh()
        self._task = Task(work, done, on_error=self.error, on_done=lambda: self.compact.setEnabled(True))
