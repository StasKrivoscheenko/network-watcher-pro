"""Static SVG line charts for reports, without any user interface dependency."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from html import escape

SERIES_COLORS = ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647")
MAX_SERIES = len(SERIES_COLORS)
_W, _H, _L, _R, _T, _B = 760, 260, 64, 16, 40, 30


@dataclass(frozen=True)
class Chart:
    title: str
    unit: str
    start: float
    end: float
    series: list[tuple[str, list[tuple[float, float | None]]]]


def nice_ceiling(value: float) -> float:
    if value <= 0:
        return 1.0
    power = 10 ** math.floor(math.log10(value))
    return next(step * power for step in (1, 2, 2.5, 5, 10) if value <= step * power * 1.0000001)


def segments(points: list[tuple[float, float | None]]) -> list[list[tuple[float, float]]]:
    """Split at missing values and at pauses, so that gaps are not drawn as measurements."""
    steps = sorted(b[0] - a[0] for a, b in zip(points, points[1:], strict=False))
    limit = 4 * steps[len(steps) // 2] if steps else 0
    result: list[list[tuple[float, float]]] = [[]]
    last = None
    for t, v in points:
        if v is None or (last is not None and t - last > limit):
            result.append([])
        if v is not None:
            result[-1].append((t, v))
        last = t
    return [s for s in result if s]


def to_svg(chart: Chart) -> str:
    values = [v for _, points in chart.series for _, v in points if v is not None]
    top = 100.0 if chart.unit == "%" else nice_ceiling(max(values, default=1.0))
    span = max(chart.end - chart.start, 1.0)

    def x(t: float) -> float:
        return _L + (t - chart.start) / span * (_W - _L - _R)

    def y(v: float) -> float:
        return _H - _B - v / top * (_H - _T - _B)

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_W} {_H}" width="{_W}" height="{_H}" '
           f'font-family="Segoe UI, sans-serif" font-size="11"><rect width="{_W}" height="{_H}" fill="#ffffff"/>']
    title = f"{chart.title} ({chart.unit})"
    out.append(f'<text x="{_L}" y="16" font-size="13" font-weight="600" fill="#191919">{escape(title)}</text>')
    for n in range(5):
        value = top * n / 4
        out.append(f'<line x1="{_L}" x2="{_W - _R}" y1="{y(value):.1f}" y2="{y(value):.1f}" stroke="#e4e4e4"/>'
                   f'<text x="{_L - 8}" y="{y(value) + 4:.1f}" text-anchor="end" fill="#666666">{value:g}</text>')
    pattern = "%H:%M:%S" if span < 600 else "%H:%M" if span <= 86_400 else "%d %b %H:%M"
    for n in range(5):
        t = chart.start + span * n / 4
        anchor = "start" if n == 0 else "end" if n == 4 else "middle"
        out.append(f'<text x="{x(t):.1f}" y="{_H - 10}" text-anchor="{anchor}" fill="#666666">'
                   f'{time.strftime(pattern, time.localtime(t))}</text>')
    legend_x = float(_L)
    for (name, points), color in zip(chart.series, SERIES_COLORS, strict=False):
        for part in segments(points):
            if len(part) == 1:
                out.append(f'<circle cx="{x(part[0][0]):.1f}" cy="{y(part[0][1]):.1f}" r="2.5" fill="{color}"/>')
            else:
                path = " ".join(f"{x(t):.1f},{y(v):.1f}" for t, v in part)
                out.append(f'<polyline points="{path}" fill="none" stroke="{color}" stroke-width="2" stroke-linejoin="round"/>')
        if len(chart.series) > 1:
            label = name if len(name) <= 22 else name[:21] + "…"
            out.append(f'<rect x="{legend_x:.0f}" y="24" width="10" height="3" fill="{color}"/>'
                       f'<text x="{legend_x + 14:.0f}" y="30" fill="#666666">{escape(label)}</text>')
            legend_x += 26 + 6.2 * len(label)
    if not values:
        out.append(f'<text x="{_W / 2}" y="{_H / 2}" text-anchor="middle" fill="#666666">No measurements in this period</text>')
    out.append("</svg>")
    return "".join(out)
