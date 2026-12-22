from __future__ import annotations

import json
import time

from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QInputDialog, QLabel, QLineEdit, QProgressBar, QSpinBox, QVBoxLayout

from app.core.validation import ValidationError, is_ip, parse_ports, parse_ranges, validate_host
from app.network.icmp_monitor import resolve
from app.network.port_checker import COMMON_PORTS, PortResult, compare_scans, scan_ports
from app.services.formatting import DASH, ms, when
from app.ui.common import Page, button, ensure_scope, label, row
from app.ui.pages.discovery import ip_key
from app.ui.widgets.device_table import Column, DataTable
from app.ui.workers import Task

PRESETS = {"Common services": ", ".join(map(str, COMMON_PORTS)), "Web": "80, 443, 8000, 8080, 8443", "Remote access": "22, 23, 3389, 5900, 5985", "Mail": "25, 110, 143, 465, 587, 993, 995", "Databases": "1433, 1521, 3306, 5432, 6379, 27017"}


def as_dict(r: PortResult) -> dict:
    return {"ip": r.ip, "port": r.port, "protocol": r.protocol, "status": r.status.value, "service": r.service, "response_ms": r.response_ms, "detail": r.detail}


class PortScannerPage(Page):
    title = "Port Scanner"
    subtitle = "Checks service availability with ordinary TCP connections, for systems you are authorized to test. Port 123 is checked with an NTP request over UDP."

    def build(self) -> None:
        self._task: Task | None = None
        self.target, self.ports = QLineEdit(), QLineEdit(PRESETS["Common services"])
        self.target.setPlaceholderText("Host name, address, range or CIDR block (up to 256 hosts)")
        self.go, self.stop_button = button("Scan", self.start, True), button("Cancel", self.stop)
        self.stop_button.setEnabled(False)
        self.body.addLayout(row(label("Target"), self.target, self.go, self.stop_button))
        self.preset = QComboBox()
        self.preset.setMinimumWidth(170)
        self.preset.activated.connect(self._apply_preset)
        self.body.addLayout(row(label("Ports"), self.ports, self.preset, button("Save profile", self._save_profile), button("Delete profile", self._delete_profile)))
        s = self.ctx.settings.current
        self.timeout, self.concurrency = QSpinBox(), QSpinBox()
        self.timeout.setRange(100, 10_000)
        self.timeout.setValue(s.port_timeout_ms)
        self.timeout.setSuffix(" ms")
        self.concurrency.setRange(1, 64)
        self.concurrency.setValue(s.port_concurrency)
        self.identify = QCheckBox("Identify services")
        self.identify.setChecked(True)
        self.identify.setToolTip("Reads greetings, or sends one standard HTTP or TLS request. No credentials are sent.")
        self.only_open = QCheckBox("Show open ports only")
        self.only_open.toggled.connect(lambda on: self.table.set_filter(predicate=(lambda r: r["status"] == "Open") if on else None))
        self.body.addLayout(row(label("Timeout"), self.timeout, label("Concurrency"), self.concurrency, self.identify, self.only_open, None))
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.status = QLabel("")
        self.status.setObjectName("muted")
        self.body.addWidget(self.progress)
        self.body.addWidget(self.status)
        self.table = DataTable([
            Column("Address", lambda r: r["ip"], lambda r: (ip_key(r["ip"]), r["port"]), 140), Column("Port", lambda r: str(r["port"]), lambda r: r["port"], 65, right=True),
            Column("Protocol", lambda r: r["protocol"], width=75), Column("Status", lambda r: r["status"], width=140, status=lambda r: r["status"]),
            Column("Service", lambda r: r["service"] or DASH, width=130), Column("Response", lambda r: ms(r["response_ms"]), lambda r: r["response_ms"], 90, right=True),
            Column("Information", lambda r: r["detail"] or DASH)], key=lambda r: (r["ip"], r["port"]), empty="Enter a target and press Scan", sort=0)
        self.body.addWidget(self.table, 1)
        self.actions_row.addWidget(button("Compare scans …", self._compare))
        self.actions_row.addWidget(button("Export", lambda: self.export_table(self.table, "Port scan")))
        self._load_profiles()

    def set_target(self, address: str) -> None:
        self.target.setText(address)

    def _load_profiles(self) -> None:
        self.preset.clear()
        for name, ports in PRESETS.items():
            self.preset.addItem(name, {"ports": ports})
        for profile in self.ctx.repos.scan_profiles.all():
            self.preset.addItem(f"Profile: {profile.name}", {**json.loads(profile.config_json), "id": profile.id})

    def _apply_preset(self) -> None:
        config = self.preset.currentData()
        self.ports.setText(config["ports"])
        if "target" in config:
            self.target.setText(config["target"])
            self.timeout.setValue(config["timeout"])
            self.concurrency.setValue(config["concurrency"])

    def _save_profile(self) -> None:
        try:
            parse_ports(self.ports.text())
        except ValidationError as exc:
            self.error(exc)
            return
        name, ok = QInputDialog.getText(self, "Save profile", "Profile name")
        if ok and name.strip():
            self.ctx.repos.scan_profiles.save(name.strip(), {"ports": self.ports.text(), "target": self.target.text(), "timeout": self.timeout.value(), "concurrency": self.concurrency.value()})
            self._load_profiles()

    def _delete_profile(self) -> None:
        config = self.preset.currentData()
        if "id" not in config:
            self.error("Choose a saved profile first. Built-in lists cannot be deleted.")
        elif self.confirm(f"Delete {self.preset.currentText()}?"):
            self.ctx.repos.scan_profiles.delete(config["id"])
            self._load_profiles()

    def _hosts(self) -> list[str]:
        text = self.target.text().strip()
        if any(c in text for c in "/,") or is_ip(text.split("-")[0].strip()):
            return [str(h) for h in parse_ranges(text, 256).hosts()]
        try:
            return [resolve(validate_host(text))]
        except OSError as exc:
            raise ValidationError(f"The name could not be resolved: {exc}") from exc

    def start(self) -> None:
        if self._task is not None and self._task.active:
            return
        try:
            ports = parse_ports(self.ports.text())
        except ValidationError as exc:
            self.error(exc)
            return
        self._running(True)
        self.status.setText("Resolving the target …")
        self._task = Task(lambda _t, _e: self._hosts(), lambda hosts: self._scan(hosts, ports), on_error=self._failed, on_done=lambda: self._running(False))

    def _scan(self, hosts: list[str], ports: list[int]) -> None:
        self.status.setText("")
        if not ensure_scope(self, self.ctx, parse_ranges(",".join(hosts), 256)):
            return
        self.table.set_rows([])
        self.progress.setRange(0, len(hosts) * len(ports))
        self.progress.setValue(0)
        self._running(True)
        target, started = self.target.text().strip(), time.time()
        timeout, concurrency, identify = self.timeout.value(), self.concurrency.value(), self.identify.isChecked()

        def work(token, emit):
            results = [as_dict(r) for r in scan_ports(hosts, ports, timeout, concurrency, identify, lambda r: emit(as_dict(r)), lambda d, _t: emit(d), token)]
            opened = sum(r["status"] == "Open" for r in results)
            summary = f"{opened} open of {len(results)} checked ports on {len(hosts)} host(s)"
            self.ctx.repos.scans.record("ports", target, started, "Cancelled" if token.cancelled else "Completed", summary, results)
            return results, f"{'Cancelled' if token.cancelled else 'Finished'}: {summary}."

        self._task = Task(work, self._finished, self._item, self._failed, lambda: self._running(False))

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()

    def _running(self, on: bool) -> None:
        self.go.setEnabled(not on)
        self.stop_button.setEnabled(on)

    def _item(self, item) -> None:
        if isinstance(item, dict):
            self.table.upsert(item)
        else:
            self.progress.setValue(item)

    def _finished(self, outcome) -> None:
        self.table.set_rows(outcome[0])
        self.status.setText(outcome[1])

    def _failed(self, error: Exception) -> None:
        self.status.setText("")
        self.error(error)

    def _compare(self) -> None:
        CompareDialog(self).exec()


class CompareDialog(QDialog):
    def __init__(self, page: PortScannerPage) -> None:
        super().__init__(page)
        self.setWindowTitle("Compare port scans")
        self.resize(760, 460)
        self._scans = page.ctx.repos.scans.recent("ports")
        self._old, self._new = QComboBox(), QComboBox()
        for box in (self._old, self._new):
            box.addItems([f"{when(s.started_at)}  {s.target_range}  ({s.results_summary})" for s in self._scans])
            box.currentIndexChanged.connect(self._show)
        self._text = label("", "muted")
        self._table = DataTable([Column("Address", lambda c: c["ip"], width=140), Column("Port", lambda c: str(c["port"]), lambda c: c["port"], 65, right=True), Column("Service", lambda c: c["service"] or DASH, width=130),
                                 Column("Before", lambda c: c["before"], width=150, status=lambda c: c["before"]), Column("After", lambda c: c["after"], width=150, status=lambda c: c["after"])],
                                key=lambda c: (c["ip"], c["port"]), empty="No differences")
        layout = QVBoxLayout(self)
        layout.addWidget(label("Earlier scan"))
        layout.addWidget(self._old)
        layout.addWidget(label("Later scan"))
        layout.addWidget(self._new)
        layout.addWidget(self._text)
        layout.addWidget(self._table, 1)
        layout.addLayout(row(None, button("Close", self.accept)))
        if len(self._scans) > 1:
            same = next((n for n, s in enumerate(self._scans[1:], 1) if s.target_range == self._scans[0].target_range), 1)
            self._old.setCurrentIndex(same)
        self._show()

    def _show(self) -> None:
        if len(self._scans) < 2:
            self._text.setText("At least two stored scans are needed.")
            return
        old, new = self._scans[self._old.currentIndex()], self._scans[self._new.currentIndex()]
        changes = compare_scans(json.loads(old.results_json), json.loads(new.results_json))
        self._table.set_rows(changes)
        self._text.setText(f"{len(changes)} differences")
