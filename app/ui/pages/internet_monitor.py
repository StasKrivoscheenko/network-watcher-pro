from __future__ import annotations

import time

from PySide6.QtWidgets import QComboBox, QDialog, QGridLayout, QLineEdit, QSpinBox, QTabWidget, QVBoxLayout

from app.core.event_bus import Topic
from app.core.validation import ValidationError, is_ip, validate_host
from app.database.models import MonitoringTarget
from app.monitoring.monitoring_target import AUTO_GATEWAY
from app.monitoring.uptime import internet_uptime
from app.services.formatting import DASH, duration, ms, pct, when
from app.ui.common import FormDialog, Page, RangeSelector, button, label, row
from app.ui.widgets.device_table import Column, DataTable
from app.ui.widgets.metric_card import MetricCard, StatusBanner
from app.ui.widgets.network_chart import NetworkChart

ROLES = {"gateway": "Gateway", "external": "External", "dns": "DNS"}


def mean(values) -> float | None:
    known = [v for v in values if v is not None]
    return sum(known) / len(known) if known else None


def outage_length(o) -> str:
    if o.ended_at is None:
        return f"{duration(time.time() - o.started_at)}, ongoing"
    return ("at least " if o.end_uncertain else "") + duration(o.ended_at - o.started_at)


def outage_columns() -> list[Column]:
    return [Column("Type", lambda o: o.kind, width=150, status=lambda o: o.kind), Column("Started", lambda o: when(o.started_at), lambda o: o.started_at, 145),
            Column("Recovered", lambda o: when(o.ended_at) if o.ended_at else "Ongoing", lambda o: o.ended_at, 145),
            Column("Duration", outage_length, lambda o: (o.ended_at or time.time()) - o.started_at, 130),
            Column("Failed targets", lambda o: o.failed_targets or DASH, width=260), Column("Explanation", lambda o: o.description)]


class InternetPage(Page):
    title = "Internet Monitor"
    refresh_ms = 2500

    def build(self) -> None:
        self.actions_row.addWidget(button("Targets …", self._targets))
        self.banner = StatusBanner()
        self.body.addWidget(self.banner)
        self.range = RangeSelector(3600)
        self.range.changed.connect(self.refresh)
        self.body.addLayout(row(self.range, None))
        grid = QGridLayout()
        grid.setSpacing(10)
        self.cards = {n: MetricCard(n) for n in ("Uptime", "Downtime", "Failures", "Latency", "Packet loss", "Jitter", "DNS response", "Gateway")}
        for n, card in enumerate(self.cards.values()):
            grid.addWidget(card, n // 4, n % 4)
        self.body.addLayout(grid)
        self.chart = NetworkChart("Response time by target", ms, height=170)
        self.body.addWidget(self.chart)
        self.table = DataTable([
            Column("Status", lambda r: r[1].state.value, width=110, status=lambda r: r[1].state.value), Column("Target", lambda r: r[0].name, width=220),
            Column("Role", lambda r: ROLES.get(r[0].role, r[0].role), width=80), Column("Latency", lambda r: ms(r[1].last_ms), lambda r: r[1].last_ms, 90, right=True),
            Column("Average", lambda r: ms(r[1].avg_ms), lambda r: r[1].avg_ms, 90, right=True), Column("Loss", lambda r: pct(r[1].loss_pct), lambda r: r[1].loss_pct, 75, right=True),
            Column("Jitter", lambda r: ms(r[1].jitter_ms), lambda r: r[1].jitter_ms, 80, right=True), Column("Detail", lambda r: r[1].reason)],
            key=lambda r: r[0].id, empty="Monitoring is stopped or no internet target is configured.")
        self.outages = DataTable(outage_columns(), key=lambda o: o.id, empty="No problem was recorded in this period", sort=1, descending=True)
        tabs = QTabWidget()
        tabs.addTab(self.table, "Targets")
        tabs.addTab(self.outages, "Outages and problems")
        self.body.addWidget(tabs, 1)
        self.bridge.on(Topic.CONNECTIVITY, lambda _s: self.isVisible() and self.refresh())

    def refresh(self) -> None:
        state = self.ctx.outages.state
        since = f" Since {when(state.since)}." if state.since else ""
        self.banner.set(state.status.value, state.explanation + since, state.status.value)
        live = [(s, self.ctx.engine.collector.metrics(s.id)) for s in self.ctx.engine.specs if s.is_internet] if self.ctx.engine.running else []
        self.table.set_rows(live)
        external = [m for s, m in live if s.role == "external"]
        dns = [m for s, m in live if s.role == "dns"]
        gateway = next((m for s, m in live if s.role == "gateway"), None)
        c = self.cards
        c["Latency"].set(ms(mean(m.last_ms for m in external)), "Mean of the external targets")
        c["Packet loss"].set(pct(mean(m.loss_pct for m in external)), "External targets, last 60 checks")
        c["Jitter"].set(ms(mean(m.jitter_ms for m in external)), "External targets, last 60 checks")
        c["DNS response"].set(ms(mean(m.last_ms for m in dns)), "Latest lookup")
        c["Gateway"].set(gateway.state.value if gateway else DASH, ms(gateway.last_ms) if gateway else "Not configured", gateway.state.value if gateway else None)
        start, end = self.range.period()
        repos = self.ctx.repos

        def query():
            targets = repos.targets.by_role("gateway", "external", "dns")
            series = [(t.name or t.target_address, [(b.timestamp, b.avg_ms) for b in repos.results.series(t.id, start, end, 400)]) for t in targets]
            return internet_uptime(repos, start, end), repos.outages.between(start, end), series

        self.load("internet", query, lambda r: self._show(r, start, end))

    def _show(self, data, start: float, end: float) -> None:
        up, outages, series = data
        c = self.cards
        c["Uptime"].set(pct(up.uptime_pct, 2), f"Monitored for {duration(up.monitored_s)}")
        c["Downtime"].set(duration(up.downtime_s), "Complete outages only")
        rate = f"{up.outages / (up.monitored_s / 86_400):.1f} per monitored day" if up.monitored_s >= 3600 else "Too little data for a daily rate"
        c["Failures"].set(str(up.outages), rate)
        self.outages.set_rows(outages)
        self.chart.set_series(series, start, end)

    def _targets(self) -> None:
        TargetsDialog(self).exec()
        self.refresh()


class TargetsDialog(QDialog):
    def __init__(self, page: InternetPage) -> None:
        super().__init__(page)
        self.setWindowTitle("Internet monitoring targets")
        self.resize(720, 380)
        self._ctx = page.ctx
        self.table = DataTable([
            Column("Name", lambda t: t.name, width=210), Column("Role", lambda t: ROLES[t.role], width=80),
            Column("Address", lambda t: "Detected automatically" if t.target_address == AUTO_GATEWAY else t.target_address, width=160),
            Column("Interval", lambda t: f"{t.interval_seconds:g} s", width=70), Column("Enabled", lambda t: "Yes" if t.is_enabled else "No")],
            key=lambda t: t.id, empty="No targets")
        self.table.activated_row.connect(self._edit)
        layout = QVBoxLayout(self)
        layout.addWidget(label("Use at least two independent external targets, so that a single failing endpoint is not mistaken for an outage.", "muted", True))
        layout.addWidget(self.table, 1)
        layout.addLayout(row(button("Add", lambda: self._edit(None)), button("Edit", lambda: self._selected(self._edit)),
                             button("Enable / disable", lambda: self._selected(self._toggle)), button("Delete", lambda: self._selected(self._delete)), None, button("Close", self.accept)))
        self._load()

    def _load(self) -> None:
        self.table.set_rows(self._ctx.repos.targets.by_role("gateway", "external", "dns"))
        self._ctx.engine.reload()

    def _selected(self, action) -> None:
        if rows := self.table.selected():
            action(rows[0])

    def _toggle(self, target) -> None:
        self._ctx.repos.targets.update(target.id, is_enabled=not target.is_enabled)
        self._load()

    def _delete(self, target) -> None:
        from PySide6.QtWidgets import QMessageBox
        if QMessageBox.question(self, "Delete target", f"Delete {target.name} and its stored measurements?") is QMessageBox.StandardButton.Yes:
            self._ctx.repos.targets.delete(target.id)
            self._load()

    def _edit(self, target) -> None:
        name, address = QLineEdit(target.name if target else ""), QLineEdit(target.target_address if target else "")
        role, interval = QComboBox(), QSpinBox()
        for key, text in ROLES.items():
            role.addItem(text, key)
        role.setCurrentIndex(role.findData(target.role if target else "external"))
        interval.setRange(1, 3600)
        interval.setSuffix(" s")
        interval.setValue(int(target.interval_seconds) if target else 5)

        def submit() -> None:
            kind, text = role.currentData(), address.text().strip()
            if kind != "gateway" or text != AUTO_GATEWAY:
                text = validate_host(text)
            if kind == "dns" and is_ip(text):
                raise ValidationError("A DNS target must be a domain name.")
            values = dict(name=name.text().strip() or text, role=kind, target_address=text, monitoring_method="dns" if kind == "dns" else "icmp",
                          interval_seconds=interval.value())
            if target:
                self._ctx.repos.targets.update(target.id, **values)
            else:
                self._ctx.repos.targets.add(MonitoringTarget(timeout_seconds=2, retry_count=0, **values))

        dialog = FormDialog(self, "Edit target" if target else "Add target", submit)
        address.setPlaceholderText(f"Address, domain name, or {AUTO_GATEWAY}")
        for text, widget in (("Name", name), ("Role", role), ("Address", address), ("Interval", interval)):
            dialog.form.addRow(text, widget)
        if dialog.exec():
            self._load()
