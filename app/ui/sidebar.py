"""Collapsible navigation."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtWidgets import QButtonGroup, QLabel, QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget

from app import APP_NAME
from app.ui import theme

WIDE, NARROW = 216, 56


class Sidebar(QWidget):
    page_selected = Signal(str)
    collapsed_changed = Signal(bool)

    def __init__(self, items: list[tuple[str, str]], collapsed: bool) -> None:
        super().__init__()
        self.setObjectName("sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._titles = dict(items)
        self._buttons: dict[str, QToolButton] = {}
        self._group = QButtonGroup(self)
        self._toggle = QToolButton()
        self._toggle.setObjectName("nav")
        self._toggle.setIcon(theme.icon("menu"))
        self._toggle.setIconSize(QSize(20, 20))
        self._toggle.setToolTip("Collapse or expand the navigation")
        self._toggle.setAccessibleName("Collapse or expand the navigation")
        self._toggle.setText(APP_NAME)
        self._toggle.clicked.connect(lambda: self.set_collapsed(not self.collapsed))
        inner = QWidget()
        inner.setObjectName("sidebarInner")
        menu = QVBoxLayout(inner)
        menu.setContentsMargins(0, 0, 0, 0)
        menu.setSpacing(1)
        for key, title in items:
            button = QToolButton()
            button.setObjectName("nav")
            button.setCheckable(True)
            button.setIcon(theme.icon(key))
            button.setIconSize(QSize(20, 20))
            button.setText(f"  {title}")
            button.setAccessibleName(title)
            button.clicked.connect(lambda _c=False, k=key: self.page_selected.emit(k))
            self._group.addButton(button)
            self._buttons[key] = button
            menu.addWidget(button)
        menu.addStretch()
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(inner)
        self.footer = QLabel()
        self.footer.setObjectName("muted")
        self.footer.setContentsMargins(16, 6, 8, 10)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 1, 0)
        layout.setSpacing(8)
        layout.addWidget(self._toggle)
        layout.addWidget(area, 1)
        layout.addWidget(self.footer)
        for button in (self._toggle, *self._buttons.values()):
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._status = ("", "neutral")
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(140)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(lambda v: self.setFixedWidth(int(v)))
        self.collapsed = collapsed
        self._apply()
        self.setFixedWidth(NARROW if collapsed else WIDE)

    def _apply(self) -> None:
        style = Qt.ToolButtonStyle.ToolButtonIconOnly if self.collapsed else Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        self._toggle.setToolButtonStyle(style)
        for key, button in self._buttons.items():
            button.setToolButtonStyle(style)
            button.setToolTip(self._titles[key] if self.collapsed else "")
        self.set_status(*self._status)

    def set_collapsed(self, collapsed: bool) -> None:
        self.collapsed = collapsed
        self._apply()
        self._animation.stop()
        self._animation.setStartValue(self.width())
        self._animation.setEndValue(NARROW if collapsed else WIDE)
        self._animation.start()
        self.collapsed_changed.emit(collapsed)

    def select(self, key: str) -> None:
        self._buttons[key].setChecked(True)

    def set_badge(self, key: str, count: int) -> None:
        self._buttons[key].setText(f"  {self._titles[key]}" + (f"  ({count})" if count else ""))

    def set_status(self, text: str, role: str) -> None:
        self._status = (text, role)
        self.footer.setText(f"<span style='color:{theme.token(role)}'>●</span>" + ("" if self.collapsed else f" {text}"))
        self.footer.setToolTip(text)
