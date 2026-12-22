from __future__ import annotations

import json
import re
import socket
import time
from collections import deque

from PySide6.QtWidgets import QCheckBox, QComboBox, QLineEdit, QSpinBox, QTabWidget

from app.core.validation import ValidationError, validate_host
from app.database.models import PingSession
from app.monitoring.statistics import PingStats, abnormal_threshold
from app.network.icmp_monitor import Outcome, ProbeResult, ping_once
from app.services.formatting import ms, pct, when
from app.ui.common import NativeConsole, Page, button, label, row
from app.ui.widgets.device_table import Column, DataTable
from app.ui.widgets.network_chart import NetworkChart
from app.ui.workers import Task

FAMILIES = {"Automatic": 0, "IPv4": socket.AF_INET, "IPv6": socket.AF_INET6}


class TargetRun:
    """Results of one target in the current run. Local errors are kept apart from lost packets."""

    def __init__(self, target: str) -> None:
        self.target = target
        self.address = ""
        self.started = time.time()
        self.samples: deque[tuple[float, float | None]] = deque(maxlen=20_000)
        self.errors = 0
        self.last = ""
        self.last_kind = "Unknown"
        self.abnormal = 0

    def add(self, r: ProbeResult) -> bool:
        """Store one result; returns True when the latency is abnormal."""
        self.address = r.address
        if r.is_online is None:
            self.errors += 1
            self.last, self.last_kind = f"Not sent: {r.message}", "Unknown"
            return False
        limit = abnormal_threshold(v for _, v in list(self.samples)[-60:])
        self.samples.append((r.timestamp, r.rtt_ms if r.ok else None))
        unusual = bool(r.ok and limit is not None and r.rtt_ms is not None and r.rtt_ms > limit)
        self.abnormal += unusual
        self.last_kind = "Degraded" if unusual else "Online" if r.ok else "Offline"
        self.last = f"{ms(r.rtt_ms)}{', unusually high' if unusual else ''}" if r.ok else r.message
        return unusual

    @property
    def stats(self) -> PingStats:
        return PingStats.from_samples([v for _, v in self.samples])


class PingPage(Page):
    title = "Ping Monitor"
    subtitle = "Compares several targets at once. 'Not sent' means a local problem or an unresolved name; it is not counted as packet loss."

    def build(self) -> None:
        self._runs: dict[str, TargetRun] = {}
        self._task: Task | None = None
        self._dirty = False
        self.targets = QLineEdit()
        self.targets.setPlaceholderText("Addresses or host names, separated by commas (up to 8)")
        self.targets.returnPressed.connect(lambda: self.start(False))
        self.stop_button = button("Stop", self.stop)
        self.stop_button.setEnabled(False)
        self.once = button("Ping once", lambda: self.start(True))
        self.go = button("Start", lambda: self.start(False), True)
        self.body.addLayout(row(self.targets, self.once, self.go, self.stop_button))
        self.count, self.interval, self.timeout, self.size = (QSpinBox() for _ in range(4))
        for box, low, high, value, suffix in ((self.count, 1, 10_000, 20, ""), (self.interval, 200, 60_000, 1000, " ms"), (self.timeout, 100, 30_000, 1000, " ms"), (self.size, 0, 8000, 32, " bytes")):
            box.setRange(low, high)
            box.setValue(value)
            box.setSuffix(suffix)
        self.continuous = QCheckBox("Continuous")
        self.continuous.setChecked(True)
        self.count.setEnabled(False)
        self.continuous.toggled.connect(lambda on: self.count.setEnabled(not on))
        self.family = QComboBox()
        self.family.addItems(list(FAMILIES))
        self.body.addLayout(row(self.continuous, label("Count"), self.count, label("Interval"), self.interval, label("Timeout"), self.timeout, label("Payload"), self.size, label("IP version"), self.family, None))
        self.chart = NetworkChart("Latency", ms, height=190)
        self.table = DataTable([
            Column("Target", lambda r: r.target, width=170), Column("Address", lambda r: r.address, width=130),
            Column("Last result", lambda r: r.last, width=200, status=lambda r: r.last_kind),
            *(Column(t, lambda r, a=a: str(getattr(r.stats, a)), lambda r, a=a: getattr(r.stats, a), 70, right=True) for t, a in (("Sent", "sent"), ("Received", "received"), ("Lost", "lost"))),
            Column("Loss", lambda r: pct(r.stats.loss_pct), lambda r: r.stats.loss_pct, 65, right=True),
            *(Column(t, lambda r, a=a: ms(getattr(r.stats, a)), lambda r, a=a: getattr(r.stats, a), 80, right=True) for t, a in (("Min", "min_ms"), ("Average", "avg_ms"), ("Max", "max_ms"), ("Jitter", "jitter_ms"))),
            Column("Abnormal", lambda r: str(r.abnormal), lambda r: r.abnormal, 75, right=True), Column("Not sent", lambda r: str(r.errors), lambda r: r.errors, 70, right=True)],
            key=lambda r: r.target, empty="Enter one or more targets and press Start")
        self.log = DataTable([
            Column("Time", lambda e: when(e[1].timestamp), lambda e: e[1].timestamp, 145), Column("Target", lambda e: e[0], width=170),
            Column("Result", lambda e: e[2], width=130, status=lambda e: e[3]), Column("RTT", lambda e: ms(e[1].rtt_ms) if e[1].ok else "–", lambda e: e[1].rtt_ms if e[1].ok else None, 85, right=True),
            Column("TTL", lambda e: str(e[1].ttl or ""), lambda e: e[1].ttl, 55, right=True), Column("Message", lambda e: e[1].message)], empty="No replies yet", sort=0, descending=True)
        self._entries: deque = deque(maxlen=1000)
        self.sessions = DataTable([
            Column("Started", lambda s: when(s.started_at), lambda s: s.started_at, 145), Column("Target", lambda s: s.target, width=180),
            Column("Sent", lambda s: str(s.sent), lambda s: s.sent, 65, right=True), Column("Loss", lambda s: pct(100 * (s.sent - s.received) / s.sent if s.sent else None), lambda s: s.sent - s.received, 70, right=True),
            *(Column(t, lambda s, a=a: ms(getattr(s, a)), lambda s, a=a: getattr(s, a), 85, right=True) for t, a in (("Min", "min_ms"), ("Average", "avg_ms"), ("Max", "max_ms"), ("Jitter", "jitter_ms")))],
            key=lambda s: s.id, empty="Finished runs are saved here. Select sessions to compare them in the chart.", sort=0, descending=True)
        self.sessions.selection_changed.connect(self._compare)
        tabs = QTabWidget()
        tabs.addTab(self.table, "Statistics")
        tabs.addTab(self.log, "Replies")
        tabs.addTab(self.sessions, "Saved sessions")
        tabs.addTab(NativeConsole([("Run Windows ping", "ping", ("-n", "4"))], lambda: self.targets.text().split(",")[0]), "Windows ping")
        self.body.addWidget(self.chart)
        self.body.addWidget(tabs, 1)
        self.actions_row.addWidget(button("Export statistics", lambda: self.export_table(self.table, "Ping statistics")))
        self.actions_row.addWidget(button("Export replies", lambda: self.export_table(self.log, "Ping replies")))
        self._timer = self.startTimer(500)

    def refresh(self) -> None:
        self.load("sessions", self.ctx.repos.pings.recent, self.sessions.set_rows)

    def set_target(self, address: str) -> None:
        self.targets.setText(address)

    def start(self, single: bool) -> None:
        if self._task is not None and self._task.active:
            return
        try:
            hosts = list(dict.fromkeys(validate_host(t) for t in re.split(r"[,;\s]+", self.targets.text()) if t))
            if not 1 <= len(hosts) <= 8:
                raise ValidationError("Enter between one and eight targets.")
        except ValidationError as exc:
            self.error(exc)
            return
        self._runs = {h: TargetRun(h) for h in hosts}
        self._entries.clear()
        self.sessions.clearSelection()
        limit = 1 if single else None if self.continuous.isChecked() else self.count.value()
        interval, timeout, size, family = self.interval.value() / 1000, self.timeout.value(), self.size.value(), FAMILIES[self.family.currentText()]

        def ping_host(host, token, emit) -> None:
            begin, n = time.monotonic(), 0
            while not token.cancelled and (limit is None or n < limit):
                emit((host, ping_once(host, timeout, size, family=family)))
                n += 1
                if limit is not None and n >= limit:
                    return
                n = max(n, int((time.monotonic() - begin) / interval)) if limit is None else n
                if token.wait(begin + n * interval - time.monotonic()):
                    return

        def work(token, emit):
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(len(hosts), thread_name_prefix="ping") as pool:
                for future in [pool.submit(ping_host, h, token, emit) for h in hosts]:
                    future.result()

        self._set_running(True)
        self._task = Task(work, on_item=self._item, on_error=self.error, on_done=self._finished)

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()

    def _set_running(self, running: bool) -> None:
        self.go.setEnabled(not running)
        self.once.setEnabled(not running)
        self.stop_button.setEnabled(running)

    def _item(self, item) -> None:
        host, result = item
        run = self._runs.get(host)
        if run is None:
            return
        unusual = run.add(result)
        text = {Outcome.REPLY: "High latency" if unusual else "Reply", Outcome.TIMEOUT: "Timeout", Outcome.UNREACHABLE: "Unreachable", Outcome.NAME_ERROR: "Name not resolved",
                Outcome.LOCAL_ERROR: "Not sent"}.get(result.outcome, result.outcome.value)
        self._entries.append((host, result, text, run.last_kind))
        self._dirty = True

    def timerEvent(self, _event) -> None:
        if self._dirty and self.isVisible():
            self._dirty = False
            self._draw()

    def _draw(self) -> None:
        self.table.set_rows(list(self._runs.values()))
        self.log.set_rows(list(self._entries))
        end = max(time.time() if self._task and self._task.active else 0, *(r.samples[-1][0] for r in self._runs.values() if r.samples), 1)
        start = max(min(r.started for r in self._runs.values()), end - 600)
        self.chart.set_title("Latency")
        self.chart.set_series([(r.target, [s for s in r.samples if s[0] >= start]) for r in self._runs.values()], start, max(end, start + 30))

    def _finished(self) -> None:
        self._set_running(False)
        self._draw()
        for run in self._runs.values():
            s = run.stats
            if s.sent:
                self.ctx.repos.pings.add(PingSession(target=run.target, started_at=run.started, ended_at=time.time(), sent=s.sent, received=s.received, min_ms=s.min_ms, avg_ms=s.avg_ms,
                                                     max_ms=s.max_ms, jitter_ms=s.jitter_ms, samples_json=json.dumps([(round(t, 3), v) for t, v in run.samples])))
        self.refresh()

    def _compare(self) -> None:
        chosen = self.sessions.selected()[:8]
        if not chosen or (self._task is not None and self._task.active):
            return
        series, longest = [], 10.0
        base = time.mktime(time.strptime("2000-01-01", "%Y-%m-%d"))
        for s in chosen:
            points = [(base + t - s.started_at, v) for t, v in json.loads(s.samples_json)]
            longest = max(longest, points[-1][0] - base if points else 0)
            series.append((f"{s.target} {when(s.started_at)[5:16]}", points))
        self.chart.set_title("Saved sessions by elapsed time")
        self.chart.set_series(series, base, base + longest)
