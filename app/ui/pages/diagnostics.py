from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QFrame, QLabel, QVBoxLayout

from app.diagnostics.diagnostic_engine import DiagnosticRun
from app.diagnostics.diagnostic_report import export_diagnostics
from app.diagnostics.diagnostic_rules import Finding
from app.services.formatting import when
from app.ui import theme
from app.ui.common import Page, ask_path, button, label, row
from app.ui.workers import Task


class FindingCard(QFrame):
    def __init__(self, finding: Finding) -> None:
        super().__init__()
        self.setObjectName("banner")
        self.setProperty("state", theme.STATUS_ROLE.get(finding.severity, "neutral"))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)
        severity = {"ok": "No problem"}.get(finding.severity, finding.severity.capitalize())
        layout.addLayout(row(label(finding.title, "section"), None, label(f"{severity}  ·  {finding.confidence} confidence", "muted")))
        layout.addWidget(self._text(finding.explanation))
        layout.addWidget(self._text(f"What to do: {finding.suggestion}"))
        if finding.evidence:
            layout.addWidget(self._text("Evidence\n" + "\n".join(f"•  {e}" for e in finding.evidence), True))
        if finding.uncertainty:
            layout.addWidget(self._text(f"Uncertainty: {finding.uncertainty}", True))

    @staticmethod
    def _text(text: str, muted: bool = False) -> QLabel:
        widget = label(text, "muted" if muted else "", True)
        widget.setTextFormat(Qt.TextFormat.PlainText)
        widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return widget


class DiagnosticsPage(Page):
    title = "Diagnostics Assistant"
    subtitle = "Applies fixed rules to real measurements on this computer. Findings are likely explanations with their evidence, not confirmed causes."
    scrolls = True

    def build(self) -> None:
        self._run: DiagnosticRun | None = None
        self._task: Task | None = None
        self.period = QComboBox()
        for text, minutes in (("Last 5 minutes", 5), ("Last 15 minutes", 15), ("Last hour", 60), ("Last 24 hours", 1440)):
            self.period.addItem(text, minutes)
        self.period.setCurrentIndex(1)
        self.analyse = button("Analyse measurements", self._history)
        self.active = button("Run active check", self._active, True, "Probes all enabled targets now")
        self.actions_row.addWidget(button("Export", self._export))
        self.body.addLayout(row(self.period, self.analyse, self.active, None))
        self.status = label("", "muted")
        self.body.addWidget(self.status)
        self.cards = QVBoxLayout()
        self.cards.setSpacing(10)
        self.body.addLayout(self.cards)
        self.body.addStretch()

    def refresh(self) -> None:
        if self._run is None:
            self._history()

    def _history(self) -> None:
        minutes = self.period.currentData()
        self._start(lambda _token: self.ctx.diagnostics.from_history(minutes), "Analysing stored measurements …")

    def _active(self) -> None:
        self._start(lambda token: self.ctx.diagnostics.active_check(token=token), "Probing all enabled targets …")

    def _start(self, function, text: str) -> None:
        if self._task is not None and self._task.active:
            return
        self.status.setText(text)
        for item in (self.analyse, self.active):
            item.setEnabled(False)
        self._task = Task(lambda token, _emit: function(token), self._show, on_error=self.error, on_done=lambda: [i.setEnabled(True) for i in (self.analyse, self.active)])

    def _show(self, run: DiagnosticRun) -> None:
        self._run = run
        self.status.setText(f"{run.mode}, {when(run.timestamp)}, {len([r for r in run.data.readings if r.sent])} measured targets")
        while item := self.cards.takeAt(0):
            item.widget().deleteLater()
        for finding in run.findings:
            self.cards.addWidget(FindingCard(finding))

    def _export(self) -> None:
        if self._run is None:
            return
        path = ask_path(self, "Diagnostic results", "Text (*.txt);;HTML (*.html);;JSON (*.json)")
        if path is not None:
            try:
                export_diagnostics(self._run, path)
            except OSError as exc:
                self.error(f"The file could not be written: {exc.strerror}")
            else:
                self.window_.notify("Export finished", str(path), "ok")
