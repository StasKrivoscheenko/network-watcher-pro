"""Sortable, filterable table used by every page."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPoint, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableView

from app.services.export_service import write_table
from app.ui import theme


@dataclass(frozen=True)
class Column:
    title: str
    text: Callable[[Any], str]
    sort: Callable[[Any], Any] | None = None  # defaults to the text
    width: int = 120
    status: Callable[[Any], str] | None = None  # shows a coloured dot next to the text
    right: bool = False


class _Model(QAbstractTableModel):
    def __init__(self, columns: Sequence[Column], key: Callable[[Any], Any]) -> None:
        super().__init__()
        self.columns = list(columns)
        self.key = key
        self.rows: list[Any] = []
        self._dots: dict[str, QPixmap] = {}

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if orientation is not Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return self.columns[section].title
        if role == Qt.ItemDataRole.TextAlignmentRole:
            side = Qt.AlignmentFlag.AlignRight if self.columns[section].right else Qt.AlignmentFlag.AlignLeft
            return int(side | Qt.AlignmentFlag.AlignVCenter)
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        column, row = self.columns[index.column()], self.rows[index.row()]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return column.text(row)
        if role == Qt.ItemDataRole.UserRole:
            return column.sort(row) if column.sort else column.text(row).lower()
        if role == Qt.ItemDataRole.DecorationRole and column.status:
            return self._dot(theme.status_color(column.status(row)))
        if role == Qt.ItemDataRole.TextAlignmentRole and column.right:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    def _dot(self, name: str) -> QPixmap:
        if name not in self._dots:
            pixmap = QPixmap(20, 20)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(QColor(name))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPoint(10, 10), 8, 8)
            painter.end()
            pixmap.setDevicePixelRatio(2)
            self._dots[name] = pixmap
        return self._dots[name]


class _Proxy(QSortFilterProxyModel):
    predicate: Callable[[Any], bool] | None = None
    needle = ""

    def lessThan(self, left: QModelIndex, right: QModelIndex) -> bool:
        a, b = left.data(Qt.ItemDataRole.UserRole), right.data(Qt.ItemDataRole.UserRole)
        if a is None or b is None:  # missing values are always last
            ascending = self.sortOrder() is Qt.SortOrder.AscendingOrder
            return (b is None and a is not None) if ascending else (a is None and b is not None)
        try:
            return a < b
        except TypeError:
            return str(a) < str(b)

    def filterAcceptsRow(self, source_row: int, _parent: QModelIndex) -> bool:
        model: _Model = self.sourceModel()  # type: ignore[assignment]
        row = model.rows[source_row]
        if self.predicate is not None and not self.predicate(row):
            return False
        return not self.needle or any(self.needle in c.text(row).lower() for c in model.columns)


class DataTable(QTableView):
    """Rows are arbitrary objects. ``key`` identifies a row across updates."""

    selection_changed = Signal()
    activated_row = Signal(object)

    def __init__(self, columns: Sequence[Column], key: Callable[[Any], Any] = id, empty: str = "Nothing to show", sort: int | None = None,
                 descending: bool = False) -> None:
        super().__init__()
        self._model = _Model(columns, key)
        self._proxy = _Proxy()
        self._proxy.setSourceModel(self._model)
        self._proxy.setDynamicSortFilter(True)
        self.setModel(self._proxy)
        self._empty = empty
        self._default_keys: dict[Any, int] = {}
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(30)
        header = self.horizontalHeader()
        header.setHighlightSections(False)
        header.setStretchLastSection(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for n, column in enumerate(columns):
            self.setColumnWidth(n, column.width)
        self.setSortingEnabled(True)
        self.sortByColumn(-1 if sort is None else sort, Qt.SortOrder.DescendingOrder if descending else Qt.SortOrder.AscendingOrder)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.selectionModel().selectionChanged.connect(lambda *_: self.selection_changed.emit())
        self.doubleClicked.connect(self._activate)

    @property
    def rows(self) -> list[Any]:
        return self._model.rows

    def set_rows(self, rows: Sequence[Any]) -> None:
        """Replace the content. The selection survives; unchanged structure avoids a reset."""
        keys = [self._model.key(r) for r in rows]
        if keys == [self._model.key(r) for r in self._model.rows]:
            self._model.rows = list(rows)
            if rows:
                self._model.dataChanged.emit(self._model.index(0, 0), self._model.index(len(rows) - 1, len(self._model.columns) - 1))
            return
        selected = {self._model.key(r) for r in self.selected()}
        position = self.verticalScrollBar().value()
        self._model.beginResetModel()
        self._model.rows = list(rows)
        self._default_keys = {k: n for n, k in enumerate(keys)}
        self._model.endResetModel()
        if selected:
            self.select_keys(selected)
        self.verticalScrollBar().setValue(position)

    def upsert(self, row: Any) -> None:
        key = self._model.key(row)
        if len(self._default_keys) != len(self._model.rows):
            self._default_keys = {self._model.key(r): n for n, r in enumerate(self._model.rows)}
        position = self._default_keys.get(key)
        if position is None:
            position = len(self._model.rows)
            self._model.beginInsertRows(QModelIndex(), position, position)
            self._model.rows.append(row)
            self._default_keys[key] = position
            self._model.endInsertRows()
        else:
            self._model.rows[position] = row
            self._model.dataChanged.emit(self._model.index(position, 0), self._model.index(position, len(self._model.columns) - 1))

    def select_keys(self, keys: set[Any]) -> None:
        selection = self.selectionModel()
        flags = selection.SelectionFlag.Select | selection.SelectionFlag.Rows
        for n in range(self._proxy.rowCount()):
            index = self._proxy.index(n, 0)
            if self._model.key(self._model.rows[self._proxy.mapToSource(index).row()]) in keys:
                selection.select(index, flags)

    def selected(self) -> list[Any]:
        return [self._model.rows[self._proxy.mapToSource(i).row()] for i in self.selectionModel().selectedRows()]

    def visible_rows(self) -> list[Any]:
        return [self._model.rows[self._proxy.mapToSource(self._proxy.index(n, 0)).row()] for n in range(self._proxy.rowCount())]

    def set_filter(self, text: str = "", predicate: Callable[[Any], bool] | None = None) -> None:
        self._proxy.beginFilterChange()
        self._proxy.needle, self._proxy.predicate = text.strip().lower(), predicate
        self._proxy.endFilterChange()
        self.viewport().update()

    def export(self, path: Path) -> None:
        """Write the visible rows in their current order."""
        columns = self._model.columns
        write_table(path, [c.title for c in columns], [[c.text(r) for c in columns] for r in self.visible_rows()])

    def _activate(self, index: QModelIndex) -> None:
        self.activated_row.emit(self._model.rows[self._proxy.mapToSource(index).row()])

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._proxy.rowCount() == 0:
            painter = QPainter(self.viewport())
            painter.setPen(theme.color("muted"))
            text = self._empty if not self._model.rows else "No row matches the filter"
            painter.drawText(self.viewport().rect().adjusted(16, 16, -16, -16), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, text)
