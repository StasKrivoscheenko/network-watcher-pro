from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QGridLayout, QLabel, QListWidget, QListWidgetItem, QSizePolicy, QVBoxLayout, QWidget

from app.core.event_bus import Topic
from app.monitoring.metrics_collector import DeviceState
from app.monitoring.uptime import internet_uptime
from app.network.interface_manager import list_interfaces, primary_interface
from app.network.public_ip import lookup_public_ip
from app.services.formatting import DASH, bitrate, duration, ms, pct, size, when
from app.ui.common import FormDialog, Page, button, label
from app.ui.pages.internet_monitor import mean, outage_length
from app.ui.widgets.metric_card import MetricCard, StatusBanner
from app.ui.widgets.network_chart import NetworkChart
from app.ui.workers import Task

DAY = 86_400


class ListCard(QFrame):
    def __init__(self, title: str, empty: str) -> None:
        super().__init__()
        self.setObjectName("card")
        self._empty = empty
        self._text = QLabel(empty)
        self._text.setWordWrap(True)
        self._text.setTextFormat(Qt.TextFormat.PlainText)
        self._text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.addWidget(label(title, "section"))
        layout.addWidget(self._text)
        layout.addStretch()

    def set(self, lines: list[str]) -> None:
        self._text.setText("\n".join(lines) or self._empty)


@dataclass(frozen=True)
class WidgetSpec:
    key: str
    title: str
    create: Callable[[], QWidget]
    span: int = 1  # columns


def card(key: str, title: str) -> WidgetSpec:
    return WidgetSpec(key, title, lambda: MetricCard(title))


WIDGETS = {w.key: w for w in (
    WidgetSpec("status", "Internet status", StatusBanner, 4),
    card("latency", "Latency"), card("loss", "Packet loss"), card("jitter", "Jitter"), card("dns", "DNS response"),
    card("gateway", "Gateway"), card("devices", "Devices"), card("alerts", "Active alerts"), card("uptime", "Network uptime, 24 hours"),
    WidgetSpec("network", "Network overview", lambda: ListCard("Network overview", "No connected interface"), 2),
    WidgetSpec("problems", "Devices with problems", lambda: ListCard("Devices with problems", "No monitored device has a problem"), 1),
    WidgetSpec("disconnections", "Recent disconnections", lambda: ListCard("Recent disconnections", "None in the last 7 days"), 1),
    WidgetSpec("chart_latency", "Latency chart", lambda: NetworkChart("Latency, last 15 minutes", ms, height=170), 2),
    WidgetSpec("chart_loss", "Packet loss chart", lambda: NetworkChart("Packet loss, last 15 minutes", lambda v: pct(v, 0), 100, 170), 2),
    WidgetSpec("chart_speed", "Download and upload chart", lambda: NetworkChart("Download and upload, last 5 minutes", bitrate, height=170), 2),
    WidgetSpec("chart_interfaces", "Interface traffic chart", lambda: NetworkChart("Traffic by interface, last 5 minutes", bitrate, height=170), 2),
    card("total_time", "Total monitoring time"), card("traffic_total", "Traffic since start of adapter"))}


class DashboardPage(Page):
    title = "Dashboard"
    refresh_ms = 2000
    scrolls = True

    def build(self) -> None:
        self.actions_row.addWidget(button("Customize", self._customize))
        self.grid = QGridLayout()
        self.grid.setSpacing(12)
        self.body.addLayout(self.grid)
        self.body.addStretch()
        self.widgets: dict[str, QWidget] = {}
        self._columns = 0
        self._slots: dict[str, int] = {}
        self._public = ("", 0.0)
        self._public_task: Task | None = None
        self._create()
        self.bridge.on(Topic.TRAFFIC, self._traffic)
        self.bridge.on(Topic.CONNECTIVITY, lambda _s: self.isVisible() and self.refresh())

    def _keys(self) -> list[str]:
        return [k for k in self.ctx.settings.current.dashboard_widgets if k in WIDGETS] or list(WIDGETS)

    def _create(self) -> None:
        for widget in self.widgets.values():
            self.grid.removeWidget(widget)
            widget.deleteLater()
        self.widgets = {k: WIDGETS[k].create() for k in self._keys()}
        for widget in self.widgets.values():  # equal columns, whatever the content
            widget.setSizePolicy(QSizePolicy.Policy.Ignored, widget.sizePolicy().verticalPolicy())
            if isinstance(widget, NetworkChart):
                widget.setFixedHeight(260)
        self._columns = 0
        self._arrange()

    def _arrange(self) -> None:
        columns = 4 if self.width() >= 980 else 2
        if columns == self._columns:
            return
        self._columns = columns
        for n in range(4):
            self.grid.setColumnStretch(n, 1 if n < columns else 0)
        line = position = 0
        for key, widget in self.widgets.items():
            span = min(WIDGETS[key].span, columns)
            if position + span > columns:
                line, position = line + 1, 0
            self.grid.addWidget(widget, line, position, 1, span)
            position += span

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._arrange()

    def _set(self, key: str, *args, **kwargs) -> None:
        if key in self.widgets:
            self.widgets[key].set(*args, **kwargs)

    def refresh(self) -> None:
        engine = self.ctx.engine
        state = self.ctx.outages.state
        self._set("status", f"Internet: {state.status.value}", state.explanation + (f" Since {when(state.since)}." if state.since else ""), state.status.value)
        live = [(s, engine.collector.metrics(s.id)) for s in engine.specs] if engine.running else []
        external = [m for s, m in live if s.role == "external"]
        self._set("latency", ms(mean(m.last_ms for m in external)), "Mean of the external targets")
        self._set("loss", pct(mean(m.loss_pct for m in external)), "External targets, last 60 checks")
        self._set("jitter", ms(mean(m.jitter_ms for m in external)), "External targets, last 60 checks")
        self._set("dns", ms(mean(m.last_ms for s, m in live if s.role == "dns")), "Latest lookup")
        gateway = next((m for s, m in live if s.role == "gateway"), None)
        self._set("gateway", gateway.state.value if gateway else DASH, ms(gateway.last_ms) if gateway else "Not monitored", gateway.state.value if gateway else None)
        devices = [(s, m) for s, m in live if not s.is_internet]
        online = sum(m.state in (DeviceState.ONLINE, DeviceState.DEGRADED) for _, m in devices)
        offline = sum(m.state is DeviceState.OFFLINE for _, m in devices)
        order = {DeviceState.OFFLINE: 0, DeviceState.DEGRADED: 1}
        problems = sorted(((s, m) for s, m in devices if m.state in order), key=lambda x: order[x[1].state])
        self._set("problems", [f"{s.name}: {m.state.value.lower()}. {m.reason}" for s, m in problems[:6]] + ([f"and {len(problems) - 6} more"] if len(problems) > 6 else []))
        now, repos = time.time(), self.ctx.repos
        network = [s for s, _ in live if s.is_internet and s.role != "dns"]

        def query():
            interfaces = list_interfaces()
            wants_loss = "chart_loss" in self.widgets
            series = [(s.name, repos.results.series(s.id, now - 900, now, 180)) for s in network] if wants_loss or "chart_latency" in self.widgets else []
            total = sum(e - b for b, e in repos.sessions.periods(0, now))
            drops = [f"{when(o.started_at)[5:16]}  {o.kind}, {outage_length(o)}" for o in repos.outages.between(now - 7 * DAY, now)[:4]]
            drops += [f"{when(e.timestamp)[5:16]}  {e.description}" for e in repos.events.search(now - 7 * DAY, types=("device_offline",), limit=4)]
            return interfaces, series, internet_uptime(repos, now - DAY, now), total, sorted(drops, reverse=True)[:6], len(repos.devices.all()), repos.alerts.active_count()

        def show(data) -> None:
            interfaces, series, up, total, drops, inventory, alerts = data
            self._network(interfaces)
            for key, attribute in (("chart_latency", "avg_ms"), ("chart_loss", "loss_pct")):
                if key in self.widgets:
                    self.widgets[key].set_series([(n, [(b.timestamp, getattr(b, attribute)) for b in points]) for n, points in series], now - 900, now)
            self._set("uptime", pct(up.uptime_pct, 2), f"Monitored {duration(up.monitored_s)}, down {duration(up.downtime_s)}")
            self._set("total_time", duration(total), "All stored monitoring sessions")
            self._set("disconnections", drops)
            self._set("devices", str(inventory), f"{online} online, {offline} offline, {inventory - online - offline} not monitored or unknown")
            self._set("alerts", str(alerts), "Not acknowledged", "critical" if alerts else "ok")

        self.load("dashboard", query, show)
        self._lookup_public()

    def _network(self, interfaces) -> None:
        active = [i for i in interfaces if i.is_up and not i.is_loopback]
        main = primary_interface(interfaces)
        s = self.ctx.settings.current
        lines = [f"Active interfaces: {len(active)} ({', '.join(i.name for i in active[:3])}{' …' if len(active) > 3 else ''})"] if active else []
        if main is not None:
            lines += [f"Local address: {main.ipv4[0][0] if main.ipv4 else DASH} on {main.name}", f"Subnet: {main.ipv4_networks[0] if main.ipv4 else DASH}",
                      f"Default gateway: {', '.join(main.gateways)}", f"DNS servers: {', '.join(main.dns_servers) or DASH}"]
        lines.append(f"Public address: {self._public[0] or 'looking up …'}" if s.public_ip_lookup else "Public address: lookup is off (Settings > General)")
        self._set("network", lines)

    def _lookup_public(self) -> None:
        s = self.ctx.settings.current
        busy = self._public_task is not None and self._public_task.active
        if not s.public_ip_lookup or "network" not in self.widgets or busy or time.monotonic() - self._public[1] < 900 and self._public[1]:
            return

        def store(text: str) -> None:
            self._public = (text, time.monotonic())
        self._public_task = Task(lambda _t, _e: lookup_public_ip(s.public_ip_url), store, on_error=lambda _e: store("unavailable, the lookup service did not answer"))

    def _traffic(self, _samples) -> None:
        if not self.isVisible():
            return
        now = time.time()
        history = {n: [s for s in h.copy() if s.timestamp >= now - 300] for n, h in self.ctx.traffic.history.items()}
        main = primary_interface()
        name = main.name if main else None
        if "chart_speed" in self.widgets:
            points = history.get(name or "", [])
            self.widgets["chart_speed"].set_series([("Download", [(s.timestamp, s.rx_bps) for s in points]), ("Upload", [(s.timestamp, s.tx_bps) for s in points])], now - 300, now)
        if "chart_interfaces" in self.widgets:
            # The four busiest interfaces. Each keeps its colour slot for as long as it is shown.
            busy = sorted((n for n, h in history.items() if any(s.rx_bps + s.tx_bps for s in h)), key=lambda n: -sum(s.rx_bps + s.tx_bps for s in history[n]))[:4]
            self._slots = {n: slot for n, slot in self._slots.items() if n in busy}
            for n in sorted(busy):
                if n not in self._slots:
                    self._slots[n] = min(set(range(4)) - set(self._slots.values()))
            chosen = sorted(busy, key=self._slots.__getitem__)
            self.widgets["chart_interfaces"].set_series([(n, [(s.timestamp, s.rx_bps + s.tx_bps) for s in history[n]]) for n in chosen], now - 300, now, [self._slots[n] for n in chosen])
        if history.get(name or ""):
            last = history[name][-1]
            self._set("traffic_total", size(last.bytes_received + last.bytes_sent), f"{name}: {size(last.bytes_received)} received, {size(last.bytes_sent)} sent")

    def _customize(self) -> None:
        items = QListWidget()
        items.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        items.setMinimumHeight(420)
        current = self._keys()

        def fill(keys: list[str]) -> None:
            items.clear()
            for key in [*keys, *(k for k in WIDGETS if k not in keys)]:
                item = QListWidgetItem(WIDGETS[key].title)
                item.setData(Qt.ItemDataRole.UserRole, key)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if key in keys else Qt.CheckState.Unchecked)
                items.addItem(item)
        fill(current)

        def submit() -> None:
            keys = [items.item(n).data(Qt.ItemDataRole.UserRole) for n in range(items.count()) if items.item(n).checkState() is Qt.CheckState.Checked]
            if not keys:
                raise ValueError("Select at least one widget.")
            self.ctx.update_settings(dashboard_widgets=[] if keys == list(WIDGETS) else keys)

        dialog = FormDialog(self, "Customize dashboard", submit)
        dialog.form.addRow(label("Check the widgets to show and drag them into the order you want.", "muted", True))
        dialog.form.addRow(items)
        dialog.form.addRow(button("Restore defaults", lambda: fill(list(WIDGETS))))
        if dialog.exec():
            self._create()
            self.refresh()
