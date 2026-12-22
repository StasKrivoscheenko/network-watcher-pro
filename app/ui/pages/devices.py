from __future__ import annotations

import time
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QGridLayout, QLineEdit, QMenu, QPlainTextEdit, QSpinBox, QTabWidget,
                               QVBoxLayout)

from app.database.models import DEVICE_TYPES, Device
from app.monitoring.metrics_collector import LiveMetrics
from app.services.device_service import MonitorConfig
from app.services.formatting import DASH, duration, ms, pct, when
from app.ui.common import FormDialog, Page, RangeSelector, button, label, row, search_box
from app.ui.pages.discovery import ip_key
from app.ui.widgets.device_table import Column, DataTable
from app.ui.widgets.metric_card import MetricCard
from app.ui.widgets.network_chart import NetworkChart
from app.ui.workers import Task

INTERVALS = (("1 second", 1), ("5 seconds", 5), ("10 seconds", 10), ("30 seconds", 30), ("60 seconds", 60), ("Custom", None))
DURATIONS = (("Until stopped", None), ("10 minutes", 600), ("1 hour", 3600), ("8 hours", 28_800), ("24 hours", 86_400), ("7 days", 604_800))


@dataclass(frozen=True)
class DeviceRow:
    device: Device
    target_id: int | None
    metrics: LiveMetrics

    @property
    def status(self) -> str:
        return self.metrics.state.value if self.device.is_monitored else "Not monitored"


def device_rows(ctx) -> list[DeviceRow]:
    targets = {t.device_id: t.id for t in ctx.repos.targets.by_role("device")}
    return [DeviceRow(d, targets.get(d.id), ctx.engine.collector.metrics(targets[d.id]) if d.id in targets else LiveMetrics())
            for d in ctx.repos.devices.all()]


class MonitorFields:
    """Form rows for a monitoring configuration, shared by several dialogs."""

    def __init__(self, dialog: FormDialog, config: MonitorConfig) -> None:
        self.method = QComboBox()
        self.method.addItem("ICMP echo", "icmp")
        self.method.addItem("TCP port", "tcp")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(config.port or 443)
        self.method.currentIndexChanged.connect(lambda _i: self.port.setEnabled(self.method.currentData() == "tcp"))
        self.method.setCurrentIndex(max(0, self.method.findData(config.method)))
        self.port.setEnabled(config.method == "tcp")
        self.interval = QComboBox()
        self.custom = QSpinBox()
        self.custom.setRange(1, 86_400)
        self.custom.setSuffix(" s")
        self.custom.setValue(int(config.interval_s))
        for text, value in INTERVALS:
            self.interval.addItem(text, value)
        found = self.interval.findData(int(config.interval_s))
        self.interval.currentIndexChanged.connect(lambda _i: self.custom.setEnabled(self.interval.currentData() is None))
        self.interval.setCurrentIndex(found if found >= 0 else self.interval.count() - 1)
        self.custom.setEnabled(found < 0)
        self.timeout = QSpinBox()
        self.timeout.setRange(100, 30_000)
        self.timeout.setSingleStep(100)
        self.timeout.setSuffix(" ms")
        self.timeout.setValue(int(config.timeout_s * 1000))
        self.retries = QSpinBox()
        self.retries.setRange(0, 5)
        self.retries.setValue(config.retries)
        self.length = QComboBox()
        for text, value in DURATIONS:
            self.length.addItem(text, value)
        self.length.setCurrentIndex(max(0, self.length.findData(int(config.duration_s) if config.duration_s else None)))
        self.latency = self._limit(" ms", 60_000, config.latency_threshold_ms)
        self.loss = self._limit(" %", 100, config.loss_threshold_pct)
        form = dialog.form
        form.addRow("Method", self.method)
        form.addRow("TCP port", self.port)
        form.addRow("Interval", row(self.interval, self.custom))
        form.addRow("Timeout", self.timeout)
        form.addRow("Retries", self.retries)
        form.addRow("Duration", self.length)
        form.addRow("Degraded above latency", self.latency)
        form.addRow("Degraded above loss", self.loss)

    @staticmethod
    def _limit(suffix: str, top: float, value: float | None) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setRange(0, top)
        box.setDecimals(0)
        box.setSuffix(suffix)
        box.setSpecialValueText("Default from Settings")
        box.setValue(value or 0)
        return box

    def config(self) -> MonitorConfig:
        tcp = self.method.currentData() == "tcp"
        interval = self.interval.currentData() or self.custom.value()
        return MonitorConfig(self.method.currentData(), self.port.value() if tcp else None, interval, self.timeout.value() / 1000, self.retries.value(),
                             self.length.currentData(), self.latency.value() or None, self.loss.value() or None)


def edit_monitoring(parent, ctx, device_ids: list[int]) -> None:
    def submit() -> None:
        ctx.devices.monitor(device_ids, True, fields.config())

    title = "Monitoring settings" if len(device_ids) == 1 else f"Monitoring settings for {len(device_ids)} devices"
    dialog = FormDialog(parent, title, submit, "Start monitoring")
    fields = MonitorFields(dialog, ctx.devices.config_of(device_ids[0]))
    dialog.exec()


class DevicesPage(Page):
    title = "Devices"
    refresh_ms = 2000

    def build(self) -> None:
        self.actions_row.addWidget(button("Add device", self.add, True))
        self.actions_row.addWidget(button("Export", lambda: self.export_table(self.table, "Devices")))
        self.type_filter, self.group_filter = QComboBox(), QComboBox()
        self.type_filter.addItems(["All types", *DEVICE_TYPES])
        self.group_filter.addItem("All groups")
        self.group_filter.setMinimumWidth(130)
        self.search = search_box("Search name, address, tag …", lambda _t: self._filter())
        for box in (self.type_filter, self.group_filter):
            box.currentIndexChanged.connect(lambda _i: self._filter())
        self.body.addLayout(row(self.search, self.type_filter, self.group_filter, None, button("Details", self.details), button("Edit", self.edit),
                                button("Monitoring …", self.monitoring), button("Stop monitoring", self.stop_monitoring), button("Delete", self.delete)))
        self.table = DataTable([
            Column("Status", lambda r: r.status, width=140, status=lambda r: r.status),
            Column("Name", lambda r: r.device.hostname or DASH, width=170),
            Column("Address", lambda r: r.device.ip_address, lambda r: ip_key(r.device.ip_address), 125),
            Column("Type", lambda r: r.device.device_type, width=105),
            Column("Critical", lambda r: "Critical" if r.device.is_critical else "", width=75),
            Column("Latency", lambda r: ms(r.metrics.last_ms), lambda r: r.metrics.last_ms, 85, right=True),
            Column("Loss", lambda r: pct(r.metrics.loss_pct, 0), lambda r: r.metrics.loss_pct, 65, right=True),
            Column("MAC", lambda r: r.device.mac_address or DASH, width=140), Column("Vendor", lambda r: r.device.vendor or DASH, width=170),
            Column("Group", lambda r: r.device.group_name or DASH, width=95), Column("Tags", lambda r: r.device.tags or DASH, width=110),
            Column("Last seen", lambda r: when(r.metrics.last_success or r.device.last_seen), lambda r: r.metrics.last_success or r.device.last_seen, 145)],
            key=lambda r: r.device.id, empty="No devices yet. Run a network discovery or add a device manually.", sort=2)
        self.table.activated_row.connect(lambda r: self.window_.open_device(r.device.id))
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        self.body.addWidget(self.table, 1)

    def refresh(self) -> None:
        self.load("devices", lambda: device_rows(self.ctx), self._show)

    def _show(self, rows: list[DeviceRow]) -> None:
        groups = ["All groups", *sorted({r.device.group_name for r in rows if r.device.group_name})]
        if groups != [self.group_filter.itemText(n) for n in range(self.group_filter.count())]:
            current = self.group_filter.currentText()
            self.group_filter.clear()
            self.group_filter.addItems(groups)
            self.group_filter.setCurrentText(current)
        self.table.set_rows(rows)

    def _filter(self) -> None:
        kind = self.type_filter.currentText() if self.type_filter.currentIndex() > 0 else None
        group = self.group_filter.currentText() if self.group_filter.currentIndex() > 0 else None
        self.table.set_filter(self.search.text(), lambda r: (kind is None or r.device.device_type == kind) and (group is None or r.device.group_name == group))

    def _ids(self) -> list[int]:
        ids = [r.device.id for r in self.table.selected()]
        if not ids:
            self.error("Select a device first.")
        return ids

    def _menu(self, position) -> None:
        rows = self.table.selected()
        if not rows:
            return
        menu = QMenu(self)
        address = rows[0].device.ip_address
        menu.addAction("Details", self.details)
        menu.addAction("Edit", self.edit)
        menu.addAction("Monitoring …", self.monitoring)
        menu.addSeparator()
        for text, tool in (("Ping", "ping"), ("Traceroute", "traceroute"), ("Check ports", "ports")):
            menu.addAction(text, lambda t=tool: self.window_.open_tool(t, address))
        menu.addSeparator()
        menu.addAction("Delete", self.delete)
        menu.exec(self.table.viewport().mapToGlobal(position))

    def add(self) -> None:
        DeviceEditor(self, self.ctx).exec()
        self.refresh()

    def edit(self) -> None:
        if ids := self._ids():
            DeviceEditor(self, self.ctx, self.ctx.repos.devices.get(ids[0])).exec()
            self.refresh()

    def details(self) -> None:
        if ids := self._ids():
            self.window_.open_device(ids[0])

    def monitoring(self) -> None:
        if ids := self._ids():
            edit_monitoring(self, self.ctx, ids)
            self.refresh()

    def stop_monitoring(self) -> None:
        if ids := self._ids():
            self.ctx.devices.monitor(ids, False)
            self.refresh()

    def delete(self) -> None:
        if (ids := self._ids()) and self.confirm(f"Delete {len(ids)} device(s) including their stored measurements? This cannot be undone."):
            self.ctx.devices.delete(ids)
            self.refresh()


class DeviceEditor(FormDialog):
    def __init__(self, parent, ctx, device: Device | None = None) -> None:
        super().__init__(parent, "Edit device" if device else "Add device", self._save)
        self._ctx, self._device = ctx, device
        d = device or Device(ip_address="", mac_address="", hostname="", vendor="", device_type="Unknown", description="", group_name="", tags="", is_critical=False)
        self._edits = {name: QLineEdit(getattr(d, name)) for name in ("ip_address", "hostname", "mac_address", "vendor", "group_name", "tags")}
        self._kind = QComboBox()
        self._kind.addItems(DEVICE_TYPES)
        self._kind.setCurrentText(d.device_type)
        self._text = QPlainTextEdit(d.description)
        self._text.setFixedHeight(64)
        self._critical = QCheckBox("Critical device")
        self._critical.setChecked(d.is_critical)
        self._edits["tags"].setPlaceholderText("Separated by commas")
        self._edits["vendor"].setPlaceholderText("Detected from the MAC address when empty")
        for text, name in (("Address or host name", "ip_address"), ("Name", "hostname"), ("MAC address", "mac_address"), ("Vendor", "vendor")):
            self.form.addRow(text, self._edits[name])
        self.form.addRow("Type", self._kind)
        self.form.addRow("Group", self._edits["group_name"])
        self.form.addRow("Tags", self._edits["tags"])
        self.form.addRow("Description", self._text)
        self.form.addRow("", self._critical)
        self._monitor = QCheckBox("Start monitoring with default settings")
        self._monitor.setChecked(True)
        if device is None:
            self.form.addRow("", self._monitor)

    def _save(self) -> None:
        values = {k: e.text().strip() for k, e in self._edits.items()}
        values |= {"device_type": self._kind.currentText(), "description": self._text.toPlainText().strip(), "is_critical": self._critical.isChecked()}
        if self._device is not None:
            self._ctx.devices.edit(self._device.id, **values)
        else:
            device = self._ctx.devices.add(**values)
            if self._monitor.isChecked():
                self._ctx.devices.monitor([device.id], True)


class DeviceDetails(QDialog):
    """Live and historical information about one device."""

    def __init__(self, window, ctx, device_id: int) -> None:
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(1000, 860)
        self._window, self._ctx, self._id = window, ctx, device_id
        self._task: Task | None = None
        self._heading = label("", "title")
        self._facts = label("", "muted", True)
        self._facts.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._range = RangeSelector(3600)
        self._range.changed.connect(self.refresh)
        names = ("Status", "Availability", "Average latency", "Minimum latency", "Maximum latency", "Packet loss", "Up since", "Last response")
        self._cards = {n: MetricCard(n) for n in names}
        grid = QGridLayout()
        grid.setSpacing(10)
        for n, card in enumerate(self._cards.values()):
            grid.addWidget(card, n // 4, n % 4)
        self._latency = NetworkChart("Response time", ms, height=170)
        self._events = DataTable([Column("Time", lambda e: when(e.timestamp), lambda e: e.timestamp, 145), Column("Event", lambda e: e.event_type.replace("_", " "), width=130),
                                  Column("Description", lambda e: e.description)], key=lambda e: e.id, empty="No events recorded", sort=0, descending=True)
        self._history = DataTable([
            Column("Time", lambda r: when(r.timestamp), lambda r: r.timestamp, 145),
            Column("Result", lambda r: {True: "Online", False: "Offline", None: "Unknown"}[r.is_online], width=100,
                   status=lambda r: {True: "Online", False: "Offline", None: "Unknown"}[r.is_online]),
            Column("Response", lambda r: ms(r.response_time_ms), lambda r: r.response_time_ms, 90, right=True),
            Column("Probes", lambda r: f"{r.received} of {r.sent}", width=80), Column("Message", lambda r: r.error_message or "")],
            key=lambda r: r.id, empty="No measurements stored", sort=0, descending=True)
        tabs = QTabWidget()
        tabs.setMinimumHeight(190)
        tabs.addTab(self._events, "Recent events")
        tabs.addTab(self._history, "Monitoring history")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)
        layout.addLayout(row(self._heading, None, button("Ping", lambda: self._tool("ping")), button("Traceroute", lambda: self._tool("traceroute")),
                             button("Check ports", lambda: self._tool("ports")), button("Edit", self._edit), button("Monitoring …", self._monitoring)))
        layout.addWidget(self._facts)
        layout.addLayout(row(self._range, None))
        layout.addLayout(grid)
        layout.addWidget(self._latency)
        layout.addWidget(tabs, 1)
        self._timer = self.startTimer(3000)
        self.refresh()

    def timerEvent(self, _event) -> None:
        if self._range.live:
            self.refresh()

    def _tool(self, name: str) -> None:
        device = self._ctx.repos.devices.get(self._id)
        if device:
            self._window.open_tool(name, device.ip_address)
            self._window.raise_()

    def _edit(self) -> None:
        DeviceEditor(self, self._ctx, self._ctx.repos.devices.get(self._id)).exec()
        self.refresh()

    def _monitoring(self) -> None:
        edit_monitoring(self, self._ctx, [self._id])
        self.refresh()

    def refresh(self) -> None:
        if self._task is not None and self._task.active:
            return
        start, end = self._range.period()

        def query():
            repos = self._ctx.repos
            device = repos.devices.get(self._id)
            target = repos.targets.for_device(self._id)
            events = repos.events.search(device_id=self._id, limit=200)
            if device is None or target is None:
                return device, None, events, None, [], []
            return (device, target, events, repos.results.summary(target.id, start, end), repos.results.series(target.id, start, end, 400),
                    repos.results.recent(target.id, 300))

        self._task = Task(lambda _t, _e: query(), lambda r: self._show(r, start, end))

    def _show(self, data, start: float, end: float) -> None:
        device, target, events, summary, series, history = data
        if device is None:
            self.close()
            return
        self.setWindowTitle(f"{device.label} – device details")
        self._heading.setText(device.label + ("  (critical)" if device.is_critical else ""))
        facts = [device.ip_address, device.mac_address, device.vendor, device.device_type, device.group_name and f"Group: {device.group_name}",
                 device.tags and f"Tags: {device.tags}", f"First detected {when(device.created_at)}", device.description]
        self._facts.setText("  ·  ".join(f for f in facts if f))
        self._events.set_rows(events)
        c = self._cards
        if target is None:
            c["Status"].set("Not monitored", "Start monitoring to collect data")
            return
        live = self._ctx.engine.collector.metrics(target.id)
        state = live.state.value if device.is_monitored else "Not monitored"
        c["Status"].set(state, live.reason if device.is_monitored else "", state)
        c["Availability"].set(pct(summary.availability_pct, 2), f"{summary.count:,} checks in this period")
        c["Average latency"].set(ms(summary.avg_ms), f"Live: {ms(live.avg_ms)}")
        c["Minimum latency"].set(ms(summary.min_ms))
        c["Maximum latency"].set(ms(summary.max_ms))
        c["Packet loss"].set(pct(summary.loss_pct, 2), f"{summary.sent - summary.received:,} of {summary.sent:,} probes lost")
        since = next((e.timestamp for e in events if e.event_type == "device_online"), None)
        latest = next((e.event_type for e in events if e.event_type in ("device_online", "device_offline")), None)
        if live.state.value in ("Online", "Degraded"):
            known = since if latest == "device_online" else None
            c["Up since"].set(duration(time.time() - known) if known else "No outage seen", when(known) if known else "since monitoring began")
        else:
            c["Up since"].set(DASH, "Not responding" if live.state.value == "Offline" else "")
        c["Last response"].set(ms(live.last_ms), when(live.last_success))
        self._latency.set_series([("Response time", [(b.timestamp, b.avg_ms) for b in series])], start, end)
        self._history.set_rows(history)
