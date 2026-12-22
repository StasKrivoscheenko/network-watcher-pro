from __future__ import annotations

import copy
import time
from dataclasses import asdict

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QCheckBox, QComboBox, QLabel, QLineEdit, QScrollArea, QSpinBox, QTabWidget, QWidget

from app.core.validation import ValidationError, validate_host
from app.network.traceroute_engine import Hop, traceroute
from app.services.formatting import DASH, ms, pct
from app.ui import theme
from app.ui.common import NativeConsole, Page, button, label, row
from app.ui.pages.ping_monitor import FAMILIES
from app.ui.widgets.device_table import Column, DataTable
from app.ui.workers import Task

STATUS = {"Responding": "Online", "Destination": "Online", "Unreachable": "Offline", "No response": "Unknown", "Error": "Offline"}


class RouteView(QWidget):
    """Route from this computer to the destination, one node per hop."""

    STEP = 130

    def __init__(self) -> None:
        super().__init__()
        self.hops: list[Hop] = []
        self.setMinimumHeight(128)

    def set_hops(self, hops: list[Hop]) -> None:
        self.hops = hops
        self.setMinimumWidth((len(hops) + 1) * self.STEP)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        y, r = 46, 13
        nodes = [("This PC", "", "", "Online")] + [(str(h.number), h.address or "No response", ms(h.avg_ms) if h.avg_ms is not None else "", STATUS[h.status]) for h in self.hops]
        for n, (name, address, timing, status) in enumerate(nodes):
            x = self.STEP // 2 + n * self.STEP
            if n:
                style = Qt.PenStyle.DashLine if "Unknown" in (status, nodes[n - 1][3]) else Qt.PenStyle.SolidLine
                painter.setPen(QPen(theme.color("neutral"), 2, style))
                painter.drawLine(x - self.STEP + r + 3, y, x - r - 3, y)
                painter.setPen(theme.color("muted"))
                painter.drawText(QRectF(x - self.STEP, y - 24, self.STEP, 18), Qt.AlignmentFlag.AlignCenter, timing)
            painter.setPen(QPen(theme.color("neutral") if status == "Unknown" else QColor(theme.status_color(status)), 2, Qt.PenStyle.DashLine if status == "Unknown" else Qt.PenStyle.SolidLine))
            painter.setBrush(theme.color("raised"))
            painter.drawEllipse(x - r, y - r, 2 * r, 2 * r)
            painter.setPen(theme.color("text"))
            painter.drawText(QRectF(x - r, y - r, 2 * r, 2 * r), Qt.AlignmentFlag.AlignCenter, name if n else "PC")
            painter.setPen(theme.color("muted"))
            metrics = painter.fontMetrics()
            lines = [address if n else "This computer", self.hops[n - 1].hostname if n else ""]
            for k, text in enumerate(lines):
                painter.drawText(QRectF(x - self.STEP / 2 + 3, y + r + 6 + 18 * k, self.STEP - 6, 18), Qt.AlignmentFlag.AlignCenter, metrics.elidedText(text, Qt.TextElideMode.ElideMiddle, self.STEP - 8))


class TraceroutePage(Page):
    title = "Traceroute"
    subtitle = "Routers often ignore or rate-limit diagnostic probes. A silent hop does not prove that the route is broken."

    def build(self) -> None:
        self._task: Task | None = None
        self._hops: dict[int, Hop] = {}
        self.target = QLineEdit()
        self.target.setPlaceholderText("Address or host name")
        self.target.returnPressed.connect(self.start)
        self.go, self.stop_button = button("Trace", self.start, True), button("Stop", self.stop)
        self.stop_button.setEnabled(False)
        self.hops, self.timeout, self.probes = QSpinBox(), QSpinBox(), QSpinBox()
        for box, low, high, value, suffix in ((self.hops, 1, 64, 30, ""), (self.timeout, 100, 10_000, 1000, " ms"), (self.probes, 1, 10, 3, "")):
            box.setRange(low, high)
            box.setValue(value)
            box.setSuffix(suffix)
        self.family = QComboBox()
        self.family.addItems(list(FAMILIES))
        self.names = QCheckBox("Resolve names")
        self.names.setChecked(True)
        self.body.addLayout(row(self.target, self.go, self.stop_button))
        self.body.addLayout(row(label("Maximum hops"), self.hops, label("Timeout"), self.timeout, label("Probes per hop"), self.probes, label("IP version"), self.family, self.names, None))
        self.view = RouteView()
        area = QScrollArea()
        area.setObjectName("route")
        area.setWidget(self.view)
        area.setWidgetResizable(True)
        area.setFixedHeight(146)
        self.body.addWidget(area)
        self.conclusion = QLabel("")
        self.conclusion.setObjectName("muted")
        self.conclusion.setWordWrap(True)
        self.body.addWidget(self.conclusion)
        self.table = DataTable([
            Column("Hop", lambda h: str(h.number), lambda h: h.number, 70, right=True), Column("Status", lambda h: h.status, width=120, status=lambda h: STATUS[h.status]),
            Column("Address", lambda h: h.address or DASH, width=170), Column("Hostname", lambda h: h.hostname or DASH, width=280),
            Column("Average", lambda h: ms(h.avg_ms), lambda h: h.avg_ms, 85, right=True), Column("Unanswered", lambda h: pct(h.loss_pct, 0), lambda h: h.loss_pct, 90, right=True),
            Column("Response times", lambda h: "   ".join("*" if t is None else ms(t) for t in h.times_ms), width=230), Column("Note", lambda h: h.note)],
            key=lambda h: h.number, empty="Enter a destination and press Trace", sort=0)
        tabs = QTabWidget()
        tabs.addTab(self.table, "Hops")
        tabs.addTab(NativeConsole([("Run tracert", "tracert", ()), ("Run tracert without names", "tracert", ("-d",)), ("Run pathping (several minutes)", "pathping", ())], self.target.text), "Windows tracert")
        self.body.addWidget(tabs, 1)
        self.actions_row.addWidget(button("Export", lambda: self.export_table(self.table, f"Traceroute {self.target.text()}")))

    def set_target(self, address: str) -> None:
        self.target.setText(address)

    def start(self) -> None:
        if self._task is not None and self._task.active:
            return
        try:
            host = validate_host(self.target.text())
        except ValidationError as exc:
            self.error(exc)
            return
        self._hops.clear()
        self.table.set_rows([])
        self.view.set_hops([])
        self.conclusion.setText(f"Tracing the route to {host} …")
        self._running(True)
        arguments = (host, self.hops.value(), self.timeout.value(), self.probes.value(), FAMILIES[self.family.currentText()], self.names.isChecked())
        started = time.time()

        def work(token, emit):
            result = traceroute(*arguments, on_hop=lambda h: emit(copy.copy(h)), token=token)
            self.ctx.repos.scans.record("traceroute", host, started, "Completed", result.conclusion, [asdict(h) for h in result.hops])
            return result

        self._task = Task(work, self._finished, self._hop, self._failed, lambda: self._running(False))

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self.conclusion.setText("Stopped. The route is incomplete.")

    def _running(self, on: bool) -> None:
        self.go.setEnabled(not on)
        self.stop_button.setEnabled(on)

    def _hop(self, hop: Hop) -> None:
        self._hops[hop.number] = hop
        self.table.upsert(hop)
        self.view.set_hops([self._hops[n] for n in sorted(self._hops)])

    def _finished(self, result) -> None:
        self.table.set_rows(result.hops)
        self.view.set_hops(result.hops)
        self.conclusion.setText(result.conclusion)

    def _failed(self, error: Exception) -> None:
        text = f"The name could not be resolved: {error}" if isinstance(error, OSError) else str(error)
        self.conclusion.setText(text + " The Windows tracert tab offers an alternative.")
