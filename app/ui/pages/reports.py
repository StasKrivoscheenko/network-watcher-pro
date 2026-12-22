from __future__ import annotations

from PySide6.QtWidgets import QComboBox, QTextBrowser

from app.services.export_service import build_document, export_report
from app.services.report_service import REPORT_TYPES, Report
from app.ui.common import Page, RangeSelector, ask_path, button, row
from app.ui.workers import Task


class ReportsPage(Page):
    title = "Reports"
    subtitle = "Reports contain only measurements stored in the local database."

    def build(self) -> None:
        self._report: Report | None = None
        self._task: Task | None = None
        self.kind = QComboBox()
        for key, title in REPORT_TYPES.items():
            self.kind.addItem(title, key)
        self.kind.setMinimumWidth(240)
        self.range = RangeSelector(86_400)
        self.range.changed.connect(self.create)
        self.kind.activated.connect(lambda _i: self.create())
        self.body.addLayout(row(self.kind, self.range, button("Create", self.create, True), None))
        self.preview = QTextBrowser()
        self.preview.setObjectName("paper")
        self.body.addWidget(self.preview, 1)
        for text, suffix in (("Export PDF", "PDF (*.pdf)"), ("HTML", "HTML (*.html)"), ("CSV", "CSV (*.csv)"), ("JSON", "JSON (*.json)")):
            self.actions_row.addWidget(button(text, lambda s=suffix: self._export(s)))

    def refresh(self) -> None:
        if self._report is None:
            self.create()

    def show_report(self, kind: str) -> None:
        self.kind.setCurrentIndex(self.kind.findData(kind))
        self.create()

    def create(self) -> None:
        kind, (start, end) = self.kind.currentData(), self.range.period()
        self._task = Task(lambda _t, _e: self.ctx.reports.build(kind, start, end), self._show, on_error=self.error)

    def _show(self, report: Report) -> None:
        if report.kind != self.kind.currentData():
            return  # an older request finished late
        self._report = report
        document = build_document(report, max_rows=40)
        document.setParent(self.preview)
        document.setDocumentMargin(24)
        self.preview.setDocument(document)

    def _export(self, filters: str) -> None:
        if self._report is None:
            return
        report = self._report
        path = ask_path(self, report.title, filters)
        if path is not None:
            self._task = Task(lambda _t, _e: export_report(report, path), lambda _r: self.window_.notify("Export finished", str(path), "ok"), on_error=self._failed)

    def _failed(self, error: Exception) -> None:
        self.error(f"The report could not be written: {error}" if isinstance(error, OSError) else error)
