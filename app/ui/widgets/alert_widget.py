"""In-app alert notifications stacked in the lower right corner of the window."""

from __future__ import annotations

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

from app.alerts.alert_engine import AlertNotice
from app.ui import theme


class Toast(QFrame):
    closed = Signal(object)
    clicked = Signal()

    def __init__(self, parent: QWidget, title: str, text: str, status: str, seconds: int) -> None:
        super().__init__(parent)
        self.setObjectName("banner")
        self.setProperty("state", theme.STATUS_ROLE.get(status, "neutral"))
        self.setFixedWidth(360)
        heading, body = QLabel(title), QLabel(text)
        heading.setObjectName("section")
        body.setWordWrap(True)
        close = QToolButton()
        close.setObjectName("flat")
        close.setIcon(theme.icon("close"))
        close.setToolTip("Dismiss")
        close.clicked.connect(lambda: self.closed.emit(self))
        head = QHBoxLayout()
        head.addWidget(heading, 1)
        head.addWidget(close)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 6, 10)
        layout.addLayout(head)
        layout.addWidget(body)
        QTimer.singleShot(seconds * 1000, self, lambda: self.closed.emit(self))

    def mouseReleaseEvent(self, _event) -> None:
        self.clicked.emit()


class ToastArea:
    """At most three toasts are visible; the alert history keeps the rest."""

    def __init__(self, parent: QWidget, on_click) -> None:
        self._parent = parent
        self._on_click = on_click
        self._toasts: list[Toast] = []

    def alert(self, notice: AlertNotice) -> None:
        self.show(notice.title, notice.message, notice.severity, 12 if notice.severity == "critical" else 7, self._on_click)

    def show(self, title: str, text: str, status: str = "info", seconds: int = 6, on_click=None) -> None:
        while len(self._toasts) >= 3:
            self._remove(self._toasts[0])
        toast = Toast(self._parent, title, text, status, seconds)
        toast.closed.connect(self._remove)
        if on_click is not None:
            toast.clicked.connect(on_click)
        self._toasts.append(toast)
        toast.show()
        self.arrange()

    def _remove(self, toast: Toast) -> None:
        if toast in self._toasts:
            self._toasts.remove(toast)
            toast.hide()
            toast.deleteLater()
            self.arrange()

    def arrange(self) -> None:
        bottom = self._parent.height() - 16
        for toast in reversed(self._toasts):
            toast.adjustSize()
            bottom -= toast.height()
            toast.move(self._parent.width() - toast.width() - 20, bottom)
            toast.raise_()
            bottom -= 8
