from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QSplitter, QTabWidget, QVBoxLayout, QWidget

from app.core.event_bus import Topic
from app.network.interface_manager import InterfaceInfo, list_interfaces
from app.services.formatting import DASH, bitrate, size
from app.ui.common import NativeConsole, Page, RangeSelector, button, label, row
from app.ui.widgets.device_table import Column, DataTable
from app.ui.widgets.network_chart import NetworkChart


class InterfacesPage(Page):
    title = "Network Interfaces"
    refresh_ms = 5000

    def build(self) -> None:
        self._samples: dict = {}
        self._interfaces: list[InterfaceInfo] = []

        def sample(attribute, formatter):
            return (lambda i: formatter(getattr(self._samples[i.name], attribute)) if i.name in self._samples else DASH,
                    lambda i: getattr(self._samples[i.name], attribute) if i.name in self._samples else None)

        def traffic(title, attribute, formatter, width=90):
            text, sort = sample(attribute, formatter)
            return Column(title, text, sort, width, right=True)

        self.table = DataTable([
            Column("Name", lambda i: i.name, width=250), Column("Link", lambda i: "Up" if i.is_up else "Down", width=65, status=lambda i: "Up" if i.is_up else "Down"),
            Column("Type", lambda i: i.interface_type, width=80), Column("IPv4", lambda i: ", ".join(a for a, _ in i.ipv4) or DASH, width=120),
            traffic("Download", "rx_bps", bitrate), traffic("Upload", "tx_bps", bitrate), traffic("Received", "bytes_received", size), traffic("Sent", "bytes_sent", size),
            traffic("Packets in", "packets_received", "{:,}".format), traffic("Packets out", "packets_sent", "{:,}".format), traffic("Errors", "errors", "{:,}".format, 65), traffic("Dropped", "dropped", "{:,}".format, 75),
            Column("Speed", lambda i: bitrate(i.speed_bps / 8) if i.speed_bps and i.is_up else DASH, lambda i: i.speed_bps, 95, right=True)],
            key=lambda i: i.name, empty="No interfaces")
        self.table.selection_changed.connect(self._selected)
        self.only_up = QCheckBox("Connected interfaces only")
        self.only_up.toggled.connect(lambda on: self.table.set_filter(predicate=(lambda i: i.is_up) if on else None))
        self.only_up.setChecked(True)
        self.range = RangeSelector(300)
        self.range.changed.connect(self._chart)
        self.details = label("", "muted", True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.chart = NetworkChart("Throughput", bitrate, height=170)
        lower = QWidget()
        layout = QVBoxLayout(lower)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.addWidget(self.details)
        layout.addLayout(row(self.range, None))
        layout.addWidget(self.chart, 1)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.table)
        splitter.addWidget(lower)
        splitter.setSizes([260, 360])
        tabs = QTabWidget()
        tabs.addTab(splitter, "Interfaces and traffic")
        tabs.addTab(NativeConsole([("ipconfig /all", "ipconfig /all", ()), ("arp -a", "arp -a", ()), ("netstat -e", "netstat -e", ()), ("netstat -ano", "netstat -ano", ())]), "Windows commands")
        self.actions_row.addWidget(self.only_up)
        self.actions_row.addWidget(button("Export", lambda: self.export_table(self.table, "Interfaces")))
        self.body.addWidget(tabs, 1)
        self.bridge.on(Topic.TRAFFIC, self._traffic)

    def refresh(self) -> None:
        self.load("interfaces", list_interfaces, self._show)
        self._chart()

    def _show(self, interfaces: list[InterfaceInfo]) -> None:
        self._interfaces = interfaces
        self.table.set_rows(interfaces)
        if interfaces and not self.table.selected():
            self.table.select_keys({interfaces[0].name})
        self._selected(False)

    def _traffic(self, samples: dict) -> None:
        self._samples = samples
        if self.isVisible():
            self.table.set_rows(self._interfaces)
            if self.range.live and self.range.period()[1] - self.range.period()[0] <= 900:
                self._chart()

    def _selected(self, redraw: bool = True) -> None:
        chosen = self.table.selected()
        if len(chosen) == 1:
            i = chosen[0]
            parts = [i.description, f"MAC {i.mac or DASH}", f"MTU {i.mtu or DASH}", "IPv4 " + (", ".join(f"{a}/{p}" for a, p in i.ipv4) or DASH), f"Mask {', '.join(i.netmasks) or DASH}",
                     "IPv6 " + (", ".join(f"{a}/{p}" for a, p in i.ipv6) or DASH), f"Gateway {', '.join(i.gateways) or DASH}", f"DNS {', '.join(i.dns_servers) or DASH}"]
            self.details.setText("  ·  ".join(parts))
        else:
            self.details.setText(f"{len(chosen)} interfaces selected")
        if redraw:
            self._chart()

    def _chart(self) -> None:
        names = [i.name for i in self.table.selected()][:4]
        start, end = self.range.period()
        if end - start <= 3600 and self.range.live:  # recent samples have one-second resolution
            history = self.ctx.traffic.history
            self._draw([(n, [(s.timestamp, s.rx_bps, s.tx_bps) for s in history[n].copy() if s.timestamp >= start]) for n in names if n in history], start, end)
            return
        repo = self.ctx.repos.traffic

        def query():
            ids = {i.interface_name: i.id for i in repo.interfaces()}
            return [(n, repo.series(ids[n], start, end, 400)) for n in names if n in ids]

        self.load("traffic", query, lambda data: self._draw(data, start, end))

    def _draw(self, data, start: float, end: float) -> None:
        many = len(data) > 1
        series = []
        for name, points in data:
            series.append((f"{name} download" if many else "Download", [(t, rx) for t, rx, _ in points]))
            series.append((f"{name} upload" if many else "Upload", [(t, tx) for t, _, tx in points]))
        self.chart.set_title("Throughput" if many or not data else f"Throughput of {data[0][0]}")
        self.chart.set_series(series, start, end)
