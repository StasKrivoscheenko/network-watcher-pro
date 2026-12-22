"""Building blocks shared by the pages."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QDateTime, Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QDateTimeEdit, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget)

from app.core.application import AppContext
from app.core.validation import ScanRange, ScopeError, ValidationError, check_scope, safe_filename
from app.network.native_commands import run_native
from app.ui.widgets.device_table import DataTable
from app.ui.workers import EventBridge, Task

if TYPE_CHECKING:
    from app.ui.main_window import MainWindow


def button(text: str, slot: Callable[[], Any], primary: bool = False, tip: str = "") -> QPushButton:
    widget = QPushButton(text)
    if primary:
        widget.setObjectName("primary")
    if tip:
        widget.setToolTip(tip)
    widget.clicked.connect(lambda _checked=False: slot())
    return widget


def label(text: str, name: str = "", wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(wrap)
    return widget


def row(*items: Any, margins: tuple[int, int, int, int] = (0, 0, 0, 0)) -> QHBoxLayout:
    """Horizontal layout from widgets, layouts, and None for a stretch."""
    layout = QHBoxLayout()
    layout.setContentsMargins(*margins)
    layout.setSpacing(8)
    for item in items:
        if item is None:
            layout.addStretch()
        elif isinstance(item, QWidget):
            layout.addWidget(item)
        else:
            layout.addLayout(item)
    return layout


def boxed(layout) -> QWidget:
    widget = QWidget()
    layout.setContentsMargins(0, 0, 0, 0)
    widget.setLayout(layout)
    return widget


class Page(QWidget):
    """Base page. ``refresh`` runs when the page is shown and, with ``refresh_ms``, periodically while visible."""

    title = ""
    subtitle = ""
    refresh_ms = 0
    scrolls = False

    def __init__(self, ctx: AppContext, bridge: EventBridge, window: MainWindow) -> None:
        super().__init__()
        self.setObjectName("page")
        self.ctx, self.bridge, self.window_ = ctx, bridge, window
        self._loading: dict[str, Task] = {}
        self.actions_row = QHBoxLayout()
        self.actions_row.setSpacing(8)
        head = row(label(self.title, "title"), None, self.actions_row)
        self.body = QVBoxLayout()
        self.body.setSpacing(12)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 18, 24, 18)
        outer.setSpacing(10)
        outer.addLayout(head)
        if self.subtitle:
            outer.addWidget(label(self.subtitle, "muted", True))
        if self.scrolls:
            inner = QWidget()
            inner.setObjectName("page")
            self.body.setContentsMargins(0, 0, 8, 0)
            inner.setLayout(self.body)
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            area.setWidget(inner)
            outer.addWidget(area, 1)
        else:
            outer.addLayout(self.body, 1)
        self.build()

    def build(self) -> None:
        raise NotImplementedError

    def refresh(self) -> None:
        """Update the content; called on the GUI thread."""

    def load(self, name: str, function: Callable[[], Any], on_result: Callable[[Any], None]) -> None:
        """Run a query in the background. A request is skipped while the previous one is still running."""
        running = self._loading.get(name)
        if running is None or not running.active:
            self._loading[name] = Task(lambda _t, _e: function(), on_result, on_error=lambda e: self.window_.notify("Could not load data", str(e), "warning"))

    def error(self, message: object) -> None:
        QMessageBox.warning(self, self.title, str(message))

    def confirm(self, message: str) -> bool:
        return QMessageBox.question(self, self.title, message) is QMessageBox.StandardButton.Yes

    def export_table(self, table: DataTable, name: str) -> None:
        path = ask_path(self, name, "CSV (*.csv);;JSON (*.json)")
        if path is not None:
            try:
                table.export(path)
            except OSError as exc:
                self.error(f"The file could not be written: {exc.strerror}")
            else:
                self.window_.notify("Export finished", str(path), "ok")


def ask_path(parent: QWidget, name: str, filters: str) -> Path | None:
    first = filters.split("*")[1].split(")")[0]
    default = Path.home() / "Documents" / (safe_filename(f"{name} {time.strftime('%Y-%m-%d %H%M')}") + first)
    text, chosen = QFileDialog.getSaveFileName(parent, "Export", str(default), filters)
    if not text:
        return None
    path = Path(text)
    return path if path.suffix else path.with_suffix(chosen.split("*")[1].split(")")[0])


def ensure_scope(parent: QWidget, ctx: AppContext, scan: ScanRange) -> bool:
    """Ask for explicit authorization of networks that are not in the scope list yet."""
    try:
        check_scope(scan, ctx.settings.current.authorized_scopes)
        return True
    except ScopeError as exc:
        networks = exc.networks
    public = any(n.is_global for n in networks)
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("Confirm authorization")
    box.setText("Scan only networks that you own or are explicitly permitted to test.")
    box.setInformativeText(("These are public internet addresses that probably belong to someone else.\n\n" if public else "")
                           + "Not in your authorized scope yet:\n" + "\n".join(map(str, networks[:12]))
                           + (f"\nand {len(networks) - 12} more" if len(networks) > 12 else ""))
    accept = box.addButton("I am authorized, add to scope", QMessageBox.ButtonRole.AcceptRole)
    cancel = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(cancel)
    box.exec()
    if box.clickedButton() is not accept:
        return False
    ctx.update_settings(authorized_scopes=[*ctx.settings.current.authorized_scopes, *map(str, networks)])
    return True


class FormDialog(QDialog):
    """Dialog whose ``submit`` callback may raise ``ValidationError`` to keep it open."""

    def __init__(self, parent: QWidget, title: str, submit: Callable[[], None], accept_text: str = "Save") -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(460)
        self._submit = submit
        self.form = QFormLayout()
        self.form.setVerticalSpacing(9)
        self.form.setHorizontalSpacing(14)
        self._message = label("", wrap=True)
        self._message.setStyleSheet("color: #ee5a5b;")
        self._message.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setText(accept_text)
        save.setObjectName("primary")
        buttons.accepted.connect(self._try)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(14)
        layout.addLayout(self.form)
        layout.addWidget(self._message)
        layout.addWidget(buttons)

    def _try(self) -> None:
        try:
            self._submit()
        except (ValidationError, ValueError, LookupError) as exc:
            self._message.setText(str(exc))
            self._message.show()
            return
        self.accept()


RANGES = (("5 min", 300), ("15 min", 900), ("1 hour", 3600), ("24 hours", 86_400), ("7 days", 604_800))


class RangeSelector(QWidget):
    changed = Signal()

    def __init__(self, default: int = 900) -> None:
        super().__init__()
        self._seconds: int | None = default
        self._custom = (time.time() - 3600, time.time())
        self._group = QButtonGroup(self)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        for text, seconds in (*RANGES, ("Custom…", None)):
            item = QPushButton(text)
            item.setCheckable(True)
            item.setProperty("segment", True)
            item.setChecked(seconds == default)
            item.clicked.connect(lambda _c=False, s=seconds: self._choose(s))
            self._group.addButton(item, seconds or 0)
            layout.addWidget(item)

    @property
    def live(self) -> bool:
        return self._seconds is not None

    def period(self) -> tuple[float, float]:
        if self._seconds is None:
            return self._custom
        now = time.time()
        return now - self._seconds, now

    def _choose(self, seconds: int | None) -> None:
        if seconds is None:
            start, end = (QDateTimeEdit(QDateTime.fromSecsSinceEpoch(int(t))) for t in self.period())
            for edit in (start, end):
                edit.setCalendarPopup(True)
                edit.setDisplayFormat("yyyy-MM-dd HH:mm")

            def submit() -> None:
                a, b = start.dateTime().toSecsSinceEpoch(), end.dateTime().toSecsSinceEpoch()
                if b <= a:
                    raise ValidationError("The end must be after the start.")
                self._custom = (float(a), float(b))

            dialog = FormDialog(self, "Custom time range", submit, "Apply")
            dialog.form.addRow("From", start)
            dialog.form.addRow("To", end)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                self._group.button(self._seconds or 0).setChecked(True)
                return
        self._seconds = seconds
        self.changed.emit()


class NativeConsole(QWidget):
    """Runs an allow-listed Windows command and shows its raw output."""

    def __init__(self, commands: list[tuple[str, str, tuple[str, ...]]], host: Callable[[], str] | None = None) -> None:
        """``commands`` holds (button text, command name, extra arguments)."""
        super().__init__()
        self._task: Task | None = None
        self._host = host
        self.output = QPlainTextEdit()
        self.output.setObjectName("console")
        self.output.setReadOnly(True)
        self.output.setMaximumBlockCount(20_000)
        self.output.setPlaceholderText("Output of the Windows command appears here.")
        self._buttons = [button(text, lambda n=name, x=extra: self.run(n, x)) for text, name, extra in commands]
        self._stop = button("Stop", self.stop)
        self._stop.setEnabled(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.addLayout(row(*self._buttons, self._stop, None))
        layout.addWidget(self.output, 1)

    def run(self, name: str, extra: tuple[str, ...] = ()) -> None:
        self.output.clear()
        host = self._host() if self._host else None
        self._set_running(True)
        self._task = Task(lambda token, emit: run_native(name, host, extra, emit, token), on_item=self.output.appendPlainText,
                          on_error=lambda e: self.output.appendPlainText(f"The command could not be run: {e}"), on_done=lambda: self._set_running(False))

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()

    def _set_running(self, running: bool) -> None:
        for item in self._buttons:
            item.setEnabled(not running)
        self._stop.setEnabled(running)


def search_box(placeholder: str, on_change: Callable[[str], None], width: int = 240) -> QLineEdit:
    edit = QLineEdit()
    edit.setPlaceholderText(placeholder)
    edit.setClearButtonEnabled(True)
    edit.setFixedWidth(width)
    edit.textChanged.connect(on_change)
    return edit
