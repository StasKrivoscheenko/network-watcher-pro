from __future__ import annotations

import time
from dataclasses import asdict

from PySide6.QtWidgets import QComboBox, QLineEdit, QTabWidget

from app.core.validation import ValidationError, is_ip, validate_host
from app.network.dns_resolver import RECORD_TYPES, DnsResult, dns_query, propagation, propagation_verdict
from app.network.interface_manager import system_dns_servers
from app.services.formatting import DASH, ms, when
from app.ui.common import NativeConsole, Page, button, label, row
from app.ui.widgets.device_table import Column, DataTable
from app.ui.workers import Task

STATUS = {"OK": "Online", "No records": "Unknown", "NXDOMAIN": "Degraded"}
PUBLIC = ("1.1.1.1", "8.8.8.8", "9.9.9.9", "208.67.222.222")


class DnsPage(Page):
    title = "DNS Tools"

    def build(self) -> None:
        self._task: Task | None = None
        self._results: list[DnsResult] = []
        self.name = QLineEdit()
        self.name.setPlaceholderText("Domain name, or an IP address for a reverse lookup")
        self.name.returnPressed.connect(self.lookup)
        self.kind = QComboBox()
        self.kind.addItems([*RECORD_TYPES, "All types"])
        self.server = QComboBox()
        self.server.setEditable(True)
        self.server.setMinimumWidth(200)
        self.server.addItem("System DNS", None)
        for address in PUBLIC[:2]:
            self.server.addItem(address, address)
        self.server.lineEdit().setPlaceholderText("Address of a DNS server")
        self.server.setToolTip("Choose a server or type the address of another one")
        self.go = button("Look up", self.lookup, True)
        self.spread = button("Compare resolvers", self.compare, tip="Ask the system DNS and several public resolvers for the same record")
        self.body.addLayout(row(self.name, self.kind, label("Server"), self.server, self.go, self.spread))
        self.verdict = label("Lookups are sent directly to the selected server and are stored for the DNS report.", "muted", True)
        self.body.addWidget(self.verdict)
        self.table = DataTable([
            Column("Time", lambda r: when(r.timestamp), lambda r: r.timestamp, 145), Column("Query", lambda r: r.query, width=170), Column("Type", lambda r: r.record_type, width=60),
            Column("Status", lambda r: r.status, width=105, status=lambda r: STATUS.get(r.status, "Offline")), Column("Result", lambda r: "; ".join(r.records) or DASH, width=330),
            Column("TTL", lambda r: str(r.ttl) if r.ttl is not None else DASH, lambda r: r.ttl, 65, right=True), Column("Server", lambda r: r.server, width=120),
            Column("Response", lambda r: ms(r.response_ms), lambda r: r.response_ms, 85, right=True), Column("Error", lambda r: r.error)], empty="No lookups yet", sort=0, descending=True)
        tabs = QTabWidget()
        tabs.addTab(self.table, "Results")
        tabs.addTab(NativeConsole([("Run nslookup", "nslookup", ())], self.name.text), "Windows nslookup")
        self.body.addWidget(tabs, 1)
        self.actions_row.addWidget(button("DNS report", lambda: self.window_.open_report("dns")))
        self.actions_row.addWidget(button("Export", lambda: self.export_table(self.table, "DNS lookups")))
        self.actions_row.addWidget(button("Clear", self._clear))

    def _clear(self) -> None:
        self._results.clear()
        self.table.set_rows([])

    def _input(self) -> tuple[str, list[str], str | None]:
        name = validate_host(self.name.text())
        kind = self.kind.currentText()
        if is_ip(name):
            kinds = ["PTR"]
        elif kind == "All types":
            kinds = [k for k in RECORD_TYPES if k != "PTR"]
        elif kind == "PTR":
            raise ValidationError("A reverse lookup needs an IP address.")
        else:
            kinds = [kind]
        text = self.server.currentText().strip()
        server = None if text == "System DNS" else text
        if server is not None and not is_ip(server):
            raise ValidationError("The DNS server must be given as an IP address.")
        return name, kinds, server

    def lookup(self) -> None:
        self._start(lambda name, kinds, server: [dns_query(name, k, server) for k in kinds], False)

    def compare(self) -> None:
        def work(name, kinds, _server):
            servers = list(dict.fromkeys([*system_dns_servers(), *PUBLIC]))[:8]
            return propagation(name, kinds[0], servers)
        self._start(work, True)

    def _start(self, function, verdict: bool) -> None:
        if self._task is not None and self._task.active:
            return
        try:
            arguments = self._input()
        except ValidationError as exc:
            self.error(exc)
            return
        started = time.time()

        def work(_token, _emit):
            results = function(*arguments)
            good = sum(r.status == "OK" for r in results)
            self.ctx.repos.scans.record("dns", arguments[0], started, "Completed", f"{good} of {len(results)} lookups returned records", [asdict(r) for r in results])
            return results

        for item in (self.go, self.spread):
            item.setEnabled(False)
        self._task = Task(work, lambda r: self._show(r, verdict), on_error=self.error, on_done=lambda: [i.setEnabled(True) for i in (self.go, self.spread)])

    def _show(self, results: list[DnsResult], verdict: bool) -> None:
        self._results.extend(results)
        self.table.set_rows(self._results)
        good = sum(r.status == "OK" for r in results)
        self.verdict.setText(propagation_verdict(results) if verdict else f"{good} of {len(results)} lookups returned records.")
