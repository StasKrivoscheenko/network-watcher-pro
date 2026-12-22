"""Time series chart with gaps, legend, crosshair and a readout of all series."""

from __future__ import annotations

import bisect
import time
from collections.abc import Callable, Sequence
from html import escape

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout

from app.services.charts import segments
from app.ui import theme

Points = Sequence[tuple[float, float | None]]


class _Axis(pg.AxisItem):
    def __init__(self, formatter: Callable[[float], str]) -> None:
        super().__init__("left")
        self._formatter = formatter
        self.setWidth(68)

    def tickStrings(self, values, _scale, _spacing):
        return [self._formatter(v) for v in values]


class _TimeAxis(pg.DateAxisItem):
    def tickStrings(self, values, _scale, spacing):
        style = "%H:%M:%S" if spacing < 60 else "%H:%M" if spacing < 86_400 else "%d %b"
        return [time.strftime(style, time.localtime(v)) for v in values]


class NetworkChart(QFrame):
    """``set_series`` accepts (name, points); ``slot`` keeps the colour of an entity stable."""

    def __init__(self, title: str, formatter: Callable[[float], str], top: float | None = None, height: int = 210) -> None:
        super().__init__()
        self.setObjectName("card")
        self._formatter = formatter
        self._top = top
        self._series: list[tuple[str, list[tuple[float, float | None]], str]] = []
        self._title = QLabel(title)
        self._title.setObjectName("section")
        self._legend = QLabel()
        self._legend.setObjectName("muted")
        self._legend.setTextFormat(Qt.TextFormat.RichText)
        self._legend.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._legend.setWordWrap(True)
        self.plot = pg.PlotWidget(axisItems={"bottom": _TimeAxis(), "left": _Axis(formatter)})
        self.plot.setMinimumHeight(height)
        self.plot.setMouseEnabled(False, False)
        self.plot.setMenuEnabled(False)
        self.plot.hideButtons()
        self.plot.showGrid(x=False, y=True, alpha=0.12)
        for side in ("left", "bottom"):
            axis = self.plot.getAxis(side)
            axis.setPen(pg.mkPen(theme.token("border")))
            axis.setTextPen(pg.mkPen(theme.token("muted")))
        self._cross = pg.InfiniteLine(angle=90, pen=pg.mkPen(theme.token("muted"), width=1, style=Qt.PenStyle.DashLine))
        self._cross.hide()
        self._readout = pg.TextItem(fill=pg.mkBrush(theme.token("raised")), border=pg.mkPen(theme.token("border")))
        self._readout.setZValue(20)
        self._readout.hide()
        self._empty = pg.TextItem("No measurements in this period", color=theme.token("muted"), anchor=(0.5, 0.5))
        head = QHBoxLayout()
        head.addWidget(self._title, 0, Qt.AlignmentFlag.AlignTop)
        head.addWidget(self._legend, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 8)
        layout.addLayout(head)
        layout.addWidget(self.plot)
        self.plot.scene().sigMouseMoved.connect(self._hover)
        self._range = (time.time() - 300, time.time())
        self._draw()

    def set_title(self, text: str) -> None:
        self._title.setText(text)

    def set_series(self, series: Sequence[tuple[str, Points]], start: float, end: float, slots: Sequence[int] | None = None) -> None:
        self._series = [(name, list(points), theme.series_color(slots[n] if slots else n)) for n, (name, points) in enumerate(series[:8])]
        self._range = (start, end)
        self._draw()
        legend = [f"<span style='color:{color}'>■</span>&nbsp;{_nowrap(name)}" for name, _points, color in self._series]
        self._legend.setText("&nbsp;&nbsp; ".join(legend) if len(legend) > 1 else "")

    def _draw(self) -> None:
        self.plot.clear()
        largest = 0.0
        for _name, points, color in self._series:
            parts = segments(points)
            xs, ys = [], []
            for part in parts:
                xs.extend([p[0] for p in part] + [part[-1][0]])
                ys.extend([p[1] for p in part] + [np.nan])  # NaN interrupts the line at a gap
                largest = max(largest, max(p[1] for p in part))
            if xs:
                self.plot.plot(np.array(xs), np.array(ys, dtype=float), pen=pg.mkPen(color, width=2), connect="finite")
            single = [p[0] for p in parts if len(p) == 1]
            if single:
                self.plot.plot([p[0] for p in single], [p[1] for p in single], pen=None, symbol="o", symbolSize=6, symbolBrush=color, symbolPen=None)
        self.plot.addItem(self._cross, ignoreBounds=True)
        self.plot.addItem(self._readout, ignoreBounds=True)
        start, end = self._range
        top = self._top if self._top is not None else max(largest * 1.15, 1.0)
        self.plot.setXRange(start, end, padding=0)
        self.plot.setYRange(0, top, padding=0.02)
        if not any(p[1] is not None for _, points, _ in self._series for p in points):
            self.plot.addItem(self._empty, ignoreBounds=True)
            self._empty.setPos((start + end) / 2, top / 2)

    def _show_readout(self, at: float) -> None:
        lines = [f"<span style='color:{theme.token('muted')}'>{time.strftime('%d %b %H:%M:%S', time.localtime(at))}</span>"]
        for name, points, color in self._series:
            if not points:
                continue
            times = [p[0] for p in points]
            n = bisect.bisect_left(times, at)
            nearest = min((i for i in (n - 1, n) if 0 <= i < len(points)), key=lambda i: abs(times[i] - at))
            value = points[nearest][1]
            near = abs(times[nearest] - at) <= (self._range[1] - self._range[0]) / 25
            text = self._formatter(value) if value is not None and near else "–"
            lines.append(f"<span style='color:{color}'>■</span> <span style='color:{theme.token('text')}'>{_nowrap(name)} <b>{text}</b></span>")
        self._readout.setHtml("<br>".join(lines))
        left = at < (self._range[0] + self._range[1]) / 2
        self._readout.setAnchor((-0.05 if left else 1.05, 0))
        self._readout.setPos(at, self.plot.getViewBox().viewRange()[1][1])
        self._readout.show()

    def _hide_readout(self) -> None:
        self._cross.hide()
        self._readout.hide()

    def _hover(self, position) -> None:
        box = self.plot.getViewBox()
        if self._series and box.sceneBoundingRect().contains(position):
            at = box.mapSceneToView(position).x()
            self._cross.setPos(at)
            self._cross.show()
            self._show_readout(at)
        else:
            self._hide_readout()

    def leaveEvent(self, event) -> None:
        self._hide_readout()
        super().leaveEvent(event)


def _nowrap(name: str) -> str:
    return escape(name).replace(" ", "&nbsp;").replace("-", "&#8209;")
