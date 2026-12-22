from __future__ import annotations

import json

from PySide6.QtWidgets import QComboBox, QDialog, QTabWidget, QVBoxLayout

from app.services.formatting import DASH, when
from app.ui.common import Page, RangeSelector, button, label, row, search_box
from app.ui.pages.internet_monitor import outage_columns
from app.ui.widgets.device_table import Column, DataTable

SCAN_TYPES = {"discovery": "Discovery", "ports": "Port scan", "dns": "DNS lookup", "traceroute": "Traceroute"}


class HistoryPage(Page):
    title = "History"
    refresh_ms = 5000

    def build(self) -> None:
        self._names: dict[int, str] = {}
        self.range = RangeSelector(86_400)
        self.range.changed.connect(self.refresh)
        self.search = search_box("Search …", self._search)
        self.scan_type = QComboBox()
        self.scan_type.addItem("All scans", None)
        for key, text in SCAN_TYPES.items():
            self.scan_type.addItem(text, key)
        self.scan_type.currentIndexChanged.connect(lambda _i: self.refresh())
        self.body.addLayout(row(self.range, self.search, self.scan_type, None))
        self.events = DataTable([
            Column("Time", lambda e: when(e.timestamp), lambda e: e.timestamp, 145), Column("Severity", lambda e: e.severity.capitalize(), width=95, status=lambda e: e.severity),
            Column("Event", lambda e: e.event_type.replace("_", " "), width=140), Column("Device", lambda e: self._names.get(e.device_id, DASH), width=170), Column("Description", lambda e: e.description)],
            key=lambda e: e.id, empty="No events in this period", sort=0, descending=True)
        self.outages = DataTable(outage_columns(), key=lambda o: o.id, empty="No outages in this period", sort=1, descending=True)
        self.scans = DataTable([
            Column("Started", lambda s: when(s.started_at), lambda s: s.started_at, 145), Column("Type", lambda s: SCAN_TYPES.get(s.scan_type, s.scan_type), width=100), Column("Target", lambda s: s.target_range, width=190),
            Column("Status", lambda s: s.status, width=105, status=lambda s: s.status), Column("Result", lambda s: s.results_summary)], key=lambda s: s.id, empty="No scans in this period", sort=0, descending=True)
        self.scans.activated_row.connect(self._open_scan)
        self.tabs = QTabWidget()
        for table, text in ((self.events, "Events"), (self.outages, "Outages"), (self.scans, "Scans and lookups")):
            self.tabs.addTab(table, text)
        self.body.addWidget(self.tabs, 1)
        self.body.addWidget(label("Double-click a scan to see its stored results.", "muted"))
        self.actions_row.addWidget(button("Export", lambda: self.export_table(self.tabs.currentWidget(), f"History {self.tabs.tabText(self.tabs.currentIndex())}")))

    def refresh(self) -> None:
        start, end = self.range.period()
        repos, kind = self.ctx.repos, self.scan_type.currentData()

        def query():
            return repos.events.search(start, end, limit=5000), repos.outages.between(start, end), repos.scans.recent(kind, start, end, 1000), {d.id: d.label for d in repos.devices.all()}

        def show(data) -> None:
            self._names = data[3]
            for table, rows in zip((self.events, self.outages, self.scans), data, strict=False):
                table.set_rows(rows)
        self.load("history", query, show)

    def _search(self, text: str) -> None:
        for table in (self.events, self.outages, self.scans):
            table.set_filter(text)

    def _open_scan(self, scan) -> None:
        rows = json.loads(scan.results_json)
        dialog = QDialog(self)
        dialog.setWindowTitle(f"{SCAN_TYPES.get(scan.scan_type, scan.scan_type)} of {scan.target_range}, {when(scan.started_at)}")
        dialog.resize(900, 460)

        def text(value) -> str:
            return DASH if value in (None, "", []) else ", ".join(DASH if v is None else str(v) for v in value) if isinstance(value, list) else str(value)

        hidden = {"seen_at", "first_seen", "timestamp"}
        keys = [k for k in (rows[0] if rows else {}) if k not in hidden]
        table = DataTable([Column(k.replace("_", " ").capitalize(), lambda r, k=k: text(r.get(k)), lambda r, k=k: r.get(k) if isinstance(r.get(k), (int, float)) else text(r.get(k)), 130) for k in keys] or [Column("Result", str)], empty="The scan returned no results")
        table.set_rows(rows)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(scan.results_summary, "muted", True))
        layout.addWidget(table, 1)
        layout.addLayout(row(None, button("Export", lambda: self.export_table(table, f"{scan.scan_type} {scan.target_range}")), button("Close", dialog.accept)))
        dialog.exec()
