"""Cards for single values and for the connectivity verdict."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout

from app.services.formatting import DASH
from app.ui import theme


class MetricCard(QFrame):
    def __init__(self, title: str, note: str = "") -> None:
        super().__init__()
        self.setObjectName("card")
        self._title = QLabel(title)
        self._title.setObjectName("cardTitle")
        self._dot = QLabel()
        self._value = QLabel(DASH)
        self._value.setObjectName("cardValue")
        self._note = QLabel(note)
        self._note.setObjectName("muted")
        self._note.setWordWrap(True)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self._dot)
        row.addWidget(self._value, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(3)
        layout.addWidget(self._title)
        layout.addLayout(row)
        layout.addWidget(self._note)
        layout.addStretch()
        self._dot.hide()

    def set(self, value: str, note: str | None = None, status: str | None = None) -> None:
        self._value.setText(value)
        if note is not None:
            self._note.setText(note)
        self._dot.setVisible(status is not None)
        if status is not None:
            self._dot.setText("●")
            self._dot.setStyleSheet(f"color: {theme.status_color(status)}; font-size: 15px;")


class StatusBanner(QFrame):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("banner")
        self._title = QLabel()
        self._title.setObjectName("section")
        self._text = QLabel()
        self._text.setObjectName("muted")
        self._text.setWordWrap(True)
        self._text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(3)
        layout.addWidget(self._title)
        layout.addWidget(self._text)

    def set(self, title: str, text: str, status: str) -> None:
        role = theme.STATUS_ROLE.get(status, "neutral")
        self._title.setText(title)
        self._text.setText(text)
        if self.property("state") != role:
            self.setProperty("state", role)
            self.style().unpolish(self)
            self.style().polish(self)
