"""Bridges between background threads and the GUI thread."""

from __future__ import annotations

import logging
import threading
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal, Slot

from app.core.event_bus import EventBus
from app.core.tasks import CancellationToken, CancelledError

log = logging.getLogger(__name__)
_running: set[Task] = set()


class Task(QObject):
    """Runs ``function(token, emit)`` on a thread and reports back on the GUI thread."""

    _item = Signal(object)
    _finished = Signal(object, object)  # result, exception

    def __init__(self, function: Callable[[CancellationToken, Callable[[Any], None]], Any], on_result: Callable[[Any], None] | None = None,
                 on_item: Callable[[Any], None] | None = None, on_error: Callable[[Exception], None] | None = None,
                 on_done: Callable[[], None] | None = None) -> None:
        super().__init__()
        self.token = CancellationToken()
        self._function, self._on_result, self._on_item, self._on_error, self._on_done = function, on_result, on_item, on_error, on_done
        self._item.connect(self._deliver_item, Qt.ConnectionType.QueuedConnection)
        self._finished.connect(self._deliver_result, Qt.ConnectionType.QueuedConnection)
        self.thread_ = threading.Thread(target=self._run, name="ui-task", daemon=True)
        _running.add(self)
        self.thread_.start()

    @property
    def active(self) -> bool:
        return self in _running

    def cancel(self) -> None:
        self.token.cancel()

    def _emit(self, signal, *args) -> None:
        try:
            signal.emit(*args)
        except RuntimeError:
            pass  # the application is closing and Qt already deleted this object

    def _run(self) -> None:
        try:
            result = self._function(self.token, lambda item: self._emit(self._item, item))
        except Exception as exc:
            self._emit(self._finished, None, exc)
        else:
            self._emit(self._finished, result, None)

    @Slot(object)
    def _deliver_item(self, item: Any) -> None:
        if self._on_item is not None and not self.token.cancelled:
            self._call(self._on_item, item)

    @Slot(object, object)
    def _deliver_result(self, result: Any, error: Exception | None) -> None:
        _running.discard(self)
        if self._on_done is not None:
            self._call(self._on_done)
        if error is None:
            if self._on_result is not None:
                self._call(self._on_result, result)
        elif not isinstance(error, CancelledError):
            log.warning("Background task failed: %s", error, exc_info=error)
            if self._on_error is not None:
                self._call(self._on_error, error)

    @staticmethod
    def _call(function: Callable, *args: Any) -> None:
        try:
            function(*args)
        except RuntimeError as exc:
            if "already deleted" not in str(exc):  # the page or dialog was closed meanwhile
                raise


def cancel_all(timeout: float = 3.0) -> None:
    for task in list(_running):
        task.cancel()
    for task in list(_running):
        task.thread_.join(timeout)


class EventBridge(QObject):
    """Delivers event bus messages on the GUI thread."""

    _received = Signal(str, object)

    def __init__(self, bus: EventBus) -> None:
        super().__init__()
        self._bus = bus
        self._handlers: dict[str, list[Callable[[Any], None]]] = defaultdict(list)
        self._unsubscribe: list[Callable[[], None]] = []
        self._received.connect(self._dispatch, Qt.ConnectionType.QueuedConnection)

    def on(self, topic: str, handler: Callable[[Any], None]) -> None:
        if topic not in self._handlers:
            self._unsubscribe.append(self._bus.subscribe(topic, lambda payload, t=topic: self._received.emit(t, payload)))
        self._handlers[topic].append(handler)

    def close(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._handlers.clear()

    @Slot(str, object)
    def _dispatch(self, topic: str, payload: Any) -> None:
        for handler in self._handlers.get(topic, ()):
            try:
                handler(payload)
            except Exception:
                log.exception("UI handler failed for %s", topic)
