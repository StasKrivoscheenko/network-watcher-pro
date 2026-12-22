"""Writes tables and reports to CSV, JSON, HTML and PDF files."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any

from app import APP_NAME, __version__
from app.services.charts import to_svg
from app.services.formatting import when
from app.services.report_service import Report


def _cell(value: Any) -> Any:
    """Neutralise text that a spreadsheet would execute as a formula (names come from the network)."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        try:
            float(value)
        except ValueError:
            return "'" + value
    return value


def write_csv(path: Path, columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows([_cell(v) for v in row] for row in rows)


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def write_table(path: Path, columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
    """CSV or JSON, chosen by the file extension."""
    if path.suffix.lower() == ".json":
        write_json(path, [dict(zip(columns, row, strict=True)) for row in rows])
    else:
        write_csv(path, columns, rows)


_CSS = """
body{font-family:'Segoe UI',sans-serif;color:#191919;margin:32px auto;max-width:1000px;font-size:13px}
h1{font-size:22px;margin:0 0 4px} h2{font-size:15px;margin:24px 0 8px} .meta{color:#666}
table{border-collapse:collapse;width:100%} th{text-align:left;background:#eef1f4} th,td{padding:5px 8px;border-bottom:1px solid #dde2e7;vertical-align:top}
.note{color:#666} li{margin:3px 0}
"""


def report_html(report: Report, chart_tags: list[str] | None = None, max_rows: int | None = None) -> str:
    """Self-contained HTML. ``chart_tags`` replaces the embedded SVG charts, e.g. for PDF rendering.
    ``max_rows`` shortens long tables and says so."""
    tags = [to_svg(c) for c in report.charts] if chart_tags is None else chart_tags
    h = [f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>{escape(report.title)}</title><style>{_CSS}</style></head><body>",
         f"<h1>{escape(report.title)}</h1><p class='meta'>Period: {when(report.start)} to {when(report.end)} (local time)<br>"
         f"Generated {when(report.generated_at)} by {APP_NAME} {__version__}</p>",
         "<h2>Summary</h2><ul>", *(f"<li>{escape(s)}</li>" for s in report.summary), "</ul>",
         "<h2>Detected problems</h2><ul>", *(f"<li>{escape(p)}</li>" for p in report.problems or ["None in the stored data."]), "</ul>"]
    if report.targets:
        h.append(f"<h2>Monitoring targets</h2><p>{escape(', '.join(report.targets))}</p>")
    if tags:
        h.append("<h2>Charts</h2>")
        h.extend(f"<p>{tag}</p>" for tag in tags)
    for section in report.sections:
        h.append(f"<h2>{escape(section.title)}</h2>")
        if section.note:
            h.append(f"<p class='note'>{escape(section.note)}</p>")
        if not section.rows:
            h.append("<p class='note'>No stored data in this period.</p>")
            continue
        h.append("<table cellspacing='0'><thead><tr>" + "".join(f"<th>{escape(c)}</th>" for c in section.columns) + "</tr></thead><tbody>")
        h.extend("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in row) + "</tr>" for row in section.rows[:max_rows])
        h.append("</tbody></table>")
        if max_rows is not None and len(section.rows) > max_rows:
            h.append(f"<p class='note'>The first {max_rows} of {len(section.rows):,} rows are shown here. An export contains all of them.</p>")
    h.append("</body></html>")
    return "".join(h)


def export_report(report: Report, path: Path) -> None:
    suffix = path.suffix.lower()
    if suffix == ".html":
        path.write_text(report_html(report), encoding="utf-8")
    elif suffix == ".json":
        write_json(path, {**asdict(report), "generated_by": f"{APP_NAME} {__version__}",
                          "period_utc": [datetime.fromtimestamp(t, UTC).isoformat() for t in (report.start, report.end)]})
    elif suffix == ".csv":
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer)
        writer.writerow([report.title])
        writer.writerow(["Period", when(report.start), when(report.end)])
        writer.writerows([["Summary", _cell(s)] for s in report.summary])
        writer.writerows([["Problem", _cell(p)] for p in report.problems])
        for section in report.sections:
            writer.writerow([])
            writer.writerow([section.title])
            writer.writerow(section.columns)
            writer.writerows([_cell(v) for v in row] for row in section.rows)
        path.write_text(buffer.getvalue(), encoding="utf-8-sig", newline="")
    elif suffix == ".pdf":
        _write_pdf(report, path)
    else:
        raise ValueError(f"Unsupported report format '{suffix}'")


def build_document(report: Report, max_rows: int | None = None):
    """QTextDocument with rendered charts, for the PDF export and the preview."""
    from PySide6.QtCore import QByteArray, Qt, QUrl
    from PySide6.QtGui import QImage, QPainter, QTextDocument
    from PySide6.QtSvg import QSvgRenderer

    document = QTextDocument()
    tags = []
    for n, chart in enumerate(report.charts):
        renderer = QSvgRenderer(QByteArray(to_svg(chart).encode()))
        image = QImage(renderer.defaultSize() * 2, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.white)
        painter = QPainter(image)
        renderer.render(painter)
        painter.end()
        document.addResource(QTextDocument.ResourceType.ImageResource, QUrl(f"chart{n}"), image)
        tags.append(f"<img src='chart{n}' width='700'>")
    document.setHtml(report_html(report, tags, max_rows))
    return document


def _write_pdf(report: Report, path: Path) -> None:
    """Render through Qt, which needs a running QGuiApplication."""
    from PySide6.QtCore import QBuffer, QIODevice, QMarginsF, QSizeF
    from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter

    document = build_document(report)
    font = document.defaultFont()
    font.setPointSizeF(8)
    document.setDefaultFont(font)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QPdfWriter(buffer)
    writer.setTitle(report.title)
    writer.setCreator(APP_NAME)
    writer.setResolution(96)
    wide = any(len(s.columns) > 6 for s in report.sections)
    orientation = QPageLayout.Orientation.Landscape if wide else QPageLayout.Orientation.Portrait
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.PageSizeId.A4), orientation, QMarginsF(12, 12, 12, 12), QPageLayout.Unit.Millimeter))
    document.setPageSize(QSizeF(writer.width(), writer.height()))
    document.print_(writer)
    del writer  # finishes the PDF
    path.write_bytes(bytes(buffer.data()))
