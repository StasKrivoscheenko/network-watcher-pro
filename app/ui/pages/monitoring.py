from __future__ import annotations

from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtWidgets import QGridLayout, QSplitter, QWidget

from app.monitoring.metrics_collector import LiveMetrics
from app.monitoring.monitoring_target import TargetSpec
from app.services.formatting import ms, pct, when
from app.ui.common import Page, RangeSelector, button, row, search_box
from app.ui.pages.devices import edit_monitoring
from app.ui.widgets.device_table import Column, DataTable
from app.ui.widgets.network_chart import NetworkChart


class MonitoringPage(Page):
    title = "Live Monitoring"
    subtitle = "Select up to eight targets to compare them. Monitoring continues while other pages are open and when the window is closed to the tray."
    refresh_ms = 2000

    def build(self) -> None:
        self.toggle = button("", self._toggle, True)
        self.actions_row.addWidget(self.toggle)
        self.actions_row.addWidget(button("Export", lambda: self.export_table(self.table, "Live monitoring")))
        self.range = RangeSelector(300)
        self.range.changed.connect(self._charts)
        self.body.addLayout(row(search_box("Search targets …", lambda t: self.table.set_filter(t)), self.range, None,
                                button("Add devices", lambda: self.window_.open_page("devices")), button("Configure …", self._configure), button("Remove", self._remove)))
        self.table = DataTable([
            Column("Status", lambda r: r[1].state.value, width=110, status=lambda r: r[1].state.value),
            Column("Target", lambda r: r[0].name, width=200),
            Column("Method", lambda r: r[0].method.upper() + (f" {r[0].port}" if r[0].port else ""), width=80),
            Column("Interval", lambda r: f"{r[0].interval_s:g} s", lambda r: r[0].interval_s, 70, right=True),
            Column("Latency", lambda r: ms(r[1].last_ms), lambda r: r[1].last_ms, 85, right=True),
            Column("Average", lambda r: ms(r[1].avg_ms), lambda r: r[1].avg_ms, 85, right=True),
            Column("Min", lambda r: ms(r[1].min_ms), lambda r: r[1].min_ms, 80, right=True),
            Column("Max", lambda r: ms(r[1].max_ms), lambda r: r[1].max_ms, 80, right=True),
            Column("Loss", lambda r: pct(r[1].loss_pct), lambda r: r[1].loss_pct, 70, right=True),
            Column("Failures", lambda r: str(r[1].consecutive_failures), lambda r: r[1].consecutive_failures, 75, right=True),
            Column("Last response", lambda r: when(r[1].last_success), lambda r: r[1].last_success, 145),
            Column("Detail", lambda r: r[1].reason, width=250)],
            key=lambda r: r[0].id, empty="No target is monitored. Add devices from the inventory, or start monitoring.", sort=1)
        self.table.selection_changed.connect(self._charts)
        self.latency = NetworkChart("Response time", ms, height=150)
        self.loss = NetworkChart("Packet loss", lambda v: pct(v, 0), 100, 110)
        self.availability = NetworkChart("Availability", lambda v: pct(v, 0), 100, 110)
        charts = QWidget()
        grid = QGridLayout(charts)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(10)
        grid.addWidget(self.latency, 0, 0, 1, 2)
        grid.addWidget(self.loss, 1, 0)
        grid.addWidget(self.availability, 1, 1)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.table)
        splitter.addWidget(charts)
        splitter.setSizes([230, 420])
        splitter.setHandleWidth(10)
        self.body.addWidget(splitter, 1)
        self._first = True

    def refresh(self) -> None:
        running = self.ctx.engine.running
        self.toggle.setText("Stop monitoring" if running else "Start monitoring")
        rows: list[tuple[TargetSpec, LiveMetrics]] = [(s, self.ctx.engine.collector.metrics(s.id)) for s in self.ctx.engine.specs] if running else []
        self.table.set_rows(rows)
        if self._first and rows:
            self._first = False
            self.table.selectionModel().select(self.table.model().index(0, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        elif self.range.live:
            self._charts()

    def _charts(self) -> None:
        specs = [r[0] for r in self.table.selected()][:8]
        start, end = self.range.period()
        results = self.ctx.repos.results
        self.load("charts", lambda: [(s, results.series(s.id, start, end, 400)) for s in specs], lambda data: self._draw(data, start, end))

    def _draw(self, data, start: float, end: float) -> None:
        for chart, attribute in ((self.latency, "avg_ms"), (self.loss, "loss_pct"), (self.availability, "availability_pct")):
            chart.set_series([(s.name, [(b.timestamp, getattr(b, attribute)) for b in series]) for s, series in data], start, end)

    def _toggle(self) -> None:
        self.window_.toggle_monitoring()

    def _devices(self) -> list[int]:
        ids = [r[0].device_id for r in self.table.selected() if r[0].device_id is not None]
        if not ids:
            self.error("Select a monitored device. Internet targets are configured on the Internet Monitor page.")
        return ids

    def _configure(self) -> None:
        if ids := self._devices():
            edit_monitoring(self, self.ctx, ids)

    def _remove(self) -> None:
        if ids := self._devices():
            self.ctx.devices.monitor(ids, False)
