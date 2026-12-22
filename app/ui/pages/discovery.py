from __future__ import annotations

import ipaddress
import time

from PySide6.QtWidgets import QCheckBox, QComboBox, QLabel, QLineEdit, QProgressBar, QSpinBox

from app.core.dependency_manager import has
from app.core.validation import ValidationError, parse_ranges
from app.network.network_discovery import SPEEDS, DiscoveredHost, DiscoveryOptions, NetworkDiscovery
from app.network.subnet_detector import local_subnets
from app.services.formatting import DASH, ms, when
from app.ui.common import Page, button, ensure_scope, label, row
from app.ui.widgets.device_table import Column, DataTable
from app.ui.workers import Task


def ip_key(address: str) -> tuple:
    try:
        ip = ipaddress.ip_address(address)
        return (0, ip.version, int(ip), "")
    except ValueError:
        return (1, 0, 0, address)


class DiscoveryPage(Page):
    title = "Network Discovery"
    subtitle = "Finds devices with ICMP, ARP and TCP. A device that stays silent is not necessarily offline: it may block these checks."

    def build(self) -> None:
        self._task: Task | None = None
        self.range_edit = QLineEdit()
        self.range_edit.setPlaceholderText("192.168.1.0/24, 10.0.0.10-50")
        self.range_edit.returnPressed.connect(self.start)
        self.subnets = QComboBox()
        self.subnets.setMinimumWidth(290)
        self.subnets.activated.connect(lambda _i: self.range_edit.setText(self.subnets.currentData() or ""))
        self.start_button = button("Start scan", self.start, True)
        self.stop_button = button("Cancel", self.stop)
        self.stop_button.setEnabled(False)
        self.body.addLayout(row(label("Detected subnets"), self.subnets, label("Range"), self.range_edit, self.start_button, self.stop_button))

        self.speed = QComboBox()
        self.speed.addItems(list(SPEEDS))
        self.speed.setCurrentText("Normal")
        self.concurrency = QSpinBox()
        self.concurrency.setRange(1, 128)
        self.concurrency.setValue(self.ctx.settings.current.scan_concurrency)
        self.retries = QSpinBox()
        self.retries.setRange(0, 5)
        self.retries.setValue(self.ctx.settings.current.scan_retries)
        self.icmp, self.arp, self.tcp, self.scapy = (QCheckBox(t) for t in ("ICMP", "ARP", "TCP", "Scapy ARP sweep"))
        for box in (self.icmp, self.arp, self.tcp):
            box.setChecked(True)
        self.scapy.setEnabled(has("scapy"))
        self.scapy.setToolTip("Fast layer-2 sweep through Npcap" if has("scapy") else "Needs the 'scapy' package and the Npcap driver, see Settings > Capabilities")
        self.body.addLayout(row(label("Speed"), self.speed, label("Concurrency"), self.concurrency, label("Retries"), self.retries,
                                self.icmp, self.arp, self.tcp, self.scapy, None))
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.status = QLabel("No scan has been run in this session.")
        self.status.setObjectName("muted")
        self.body.addWidget(self.progress)
        self.body.addWidget(self.status)
        self.table = DataTable([
            Column("Address", lambda h: h.ip, lambda h: ip_key(h.ip), 125),
            Column("Status", lambda h: h.status, width=105, status=lambda h: h.status),
            Column("Hostname", lambda h: h.hostname or DASH, width=175), Column("MAC", lambda h: h.mac or DASH, width=140),
            Column("Vendor", lambda h: h.vendor or DASH, width=190), Column("Type", lambda h: h.device_type, width=105),
            Column("Response", lambda h: ms(h.response_ms), lambda h: h.response_ms, 90, right=True),
            Column("First detected", lambda h: when(h.first_seen), lambda h: h.first_seen, 145),
            Column("Last seen", lambda h: when(h.seen_at), lambda h: h.seen_at, 145),
            Column("Detected by", lambda h: ", ".join(h.methods), width=150)],
            key=lambda h: h.ip, empty="Choose a subnet and start a scan. You will be asked to confirm that you may scan it.", sort=0)
        self.table.activated_row.connect(lambda h: self.window_.open_device_by_ip(h.ip))
        self.body.addWidget(self.table, 1)
        self.monitor_button = button("Monitor selected", self.monitor_selected)
        self.actions_row.addWidget(self.monitor_button)
        self.actions_row.addWidget(button("Export", lambda: self.export_table(self.table, "Discovery")))

    def refresh(self) -> None:
        if self.subnets.count():
            return
        self.load("subnets", local_subnets, self._show_subnets)

    def _show_subnets(self, subnets) -> None:
        self.subnets.clear()
        for s in subnets:
            self.subnets.addItem(f"{s.network}  ({s.interface})", str(s.network))
        if subnets and not self.range_edit.text():
            self.range_edit.setText(str(subnets[0].network))

    def start(self) -> None:
        if self._task is not None and self._task.active:
            return
        s = self.ctx.settings.current
        try:
            scan = parse_ranges(self.range_edit.text(), s.max_scan_hosts)
        except ValidationError as exc:
            self.error(exc)
            return
        if not (self.icmp.isChecked() or self.arp.isChecked() or self.tcp.isChecked()):
            self.error("Select at least one detection method.")
            return
        if not ensure_scope(self, self.ctx, scan):
            return
        options = DiscoveryOptions(s.scan_timeout_ms, self.retries.value(), self.concurrency.value(), self.speed.currentText(), self.icmp.isChecked(),
                                   self.arp.isChecked(), self.tcp.isChecked(), self.scapy.isChecked())
        self.table.set_rows([])
        self.progress.setRange(0, scan.host_count)
        self.progress.setValue(0)
        self.status.setText(f"Scanning {scan} …")
        self._set_running(True)
        started = time.time()

        def work(token, emit):
            result = NetworkDiscovery(options).run(scan, emit, lambda done, total: emit((done, total)), token)
            return result, self.ctx.devices.merge_discovery(scan, result, started)

        self._task = Task(work, self._finished, self._item, self._failed, lambda: self._set_running(False))

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self.status.setText("Cancelling …")

    def _set_running(self, running: bool) -> None:
        self.start_button.setEnabled(not running)
        self.stop_button.setEnabled(running)

    def _item(self, item) -> None:
        if isinstance(item, DiscoveredHost):
            self.table.upsert(item)
        else:
            self.progress.setValue(item[0])
            self.status.setText(f"{item[0]} of {item[1]} addresses checked, {len(self.table.rows)} devices found")

    def _failed(self, error: Exception) -> None:
        self.status.setText("The scan failed.")
        self.error(f"The scan failed: {error}")

    def _finished(self, outcome) -> None:
        result, merged = outcome
        self.table.set_rows(result.hosts)
        text = (f"{'Cancelled' if result.cancelled else 'Finished'}: {len(result.hosts)} devices in {result.scanned} of {result.total} addresses. "
                f"{merged.new} new, {merged.updated} known, {merged.disappeared} missing since the last scan.")
        self.status.setText(" ".join([text, *result.warnings]))

    def monitor_selected(self) -> None:
        ids = [d.id for h in self.table.selected() if (d := self.ctx.repos.devices.by_ip(h.ip))]
        if not ids:
            self.error("Select one or more discovered devices first.")
            return
        self.ctx.devices.monitor(ids, True)
        self.window_.notify("Monitoring enabled", f"{len(ids)} devices are now monitored.", "ok")
