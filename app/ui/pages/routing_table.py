from __future__ import annotations

import ipaddress

from PySide6.QtWidgets import QComboBox, QTabWidget

from app.network.routing_table import list_routes
from app.ui.common import NativeConsole, Page, button, row, search_box
from app.ui.widgets.device_table import Column, DataTable


class RoutingPage(Page):
    title = "Routing Table"
    subtitle = "Read-only view. This application never changes the routing configuration."

    def build(self) -> None:
        self.version, self.kind = QComboBox(), QComboBox()
        for text, value in (("IPv4 and IPv6", None), ("IPv4", 4), ("IPv6", 6)):
            self.version.addItem(text, value)
        self.kind.addItems(["All route types", "Default", "Network", "On-link", "Host", "Loopback", "Multicast", "Broadcast"])
        self.search = search_box("Search routes …", lambda _t: self._filter())
        for box in (self.version, self.kind):
            box.currentIndexChanged.connect(lambda _i: self._filter())
        self.body.addLayout(row(self.search, self.version, self.kind, None))
        self.table = DataTable([
            Column("Destination", lambda r: f"{r.destination}/{r.prefix_length}", lambda r: (r.version, int(ipaddress.ip_address(r.destination)), r.prefix_length), 250),
            Column("Netmask or prefix", lambda r: r.netmask, width=140), Column("Gateway", lambda r: r.gateway, width=170), Column("Interface", lambda r: r.interface, width=230),
            Column("Metric", lambda r: str(r.metric), lambda r: r.metric, 70, right=True), Column("Type", lambda r: r.route_type, width=95), Column("Origin", lambda r: r.protocol)],
            key=lambda r: (r.destination, r.prefix_length, r.gateway, r.interface), empty="No routes", sort=0)
        tabs = QTabWidget()
        tabs.addTab(self.table, "Routes")
        tabs.addTab(NativeConsole([("route print", "route print", ())]), "Windows view")
        self.body.addWidget(tabs, 1)
        self.actions_row.addWidget(button("Refresh", self.refresh))
        self.actions_row.addWidget(button("Export", lambda: self.export_table(self.table, "Routing table")))

    def refresh(self) -> None:
        self.load("routes", list_routes, self.table.set_rows)

    def _filter(self) -> None:
        version, kind = self.version.currentData(), self.kind.currentText() if self.kind.currentIndex() else None
        self.table.set_filter(self.search.text(), lambda r: (version is None or r.version == version) and (kind is None or r.route_type == kind))
