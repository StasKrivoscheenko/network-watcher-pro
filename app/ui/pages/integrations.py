from __future__ import annotations

import json

from PySide6.QtWidgets import QCheckBox, QComboBox, QFileDialog, QFormLayout, QGridLayout, QLineEdit, QMessageBox, QPlainTextEdit, QSpinBox, QTabWidget, QVBoxLayout, QWidget

from app.core.dependency_manager import has
from app.core.secrets import SecretError, protect, unprotect
from app.core.validation import validate_host
from app.database.models import IntegrationProfile
from app.integrations.mikrotik.routeros_client import READ_COMMANDS, RouterOsClient, RouterOsConfig
from app.integrations.snmp.snmp_client import AUTH_PROTOCOLS, PRIV_PROTOCOLS, SnmpConfig, SnmpSnapshot, poll, rates
from app.integrations.ssh.ssh_client import PRESETS, SshConfig, UnknownHostKeyError, run_preset, trust_host
from app.services.formatting import DASH, bitrate, duration, pct, size
from app.ui.common import Page, button, label, row
from app.ui.widgets.device_table import Column, DataTable
from app.ui.widgets.metric_card import MetricCard
from app.ui.workers import Task


def secret_edit() -> QLineEdit:
    edit = QLineEdit()
    edit.setEchoMode(QLineEdit.EchoMode.Password)
    return edit


class _Tab(QWidget):
    """Connection form with saved profiles. Secrets are encrypted with Windows data protection."""

    kind = ""

    def __init__(self, page: IntegrationsPage) -> None:
        super().__init__()
        self.page, self.ctx = page, page.ctx
        self.task: Task | None = None
        self.fields: dict[str, QWidget] = {}
        self.secrets: dict[str, QLineEdit] = {}
        self.form = QFormLayout()
        self.form.setVerticalSpacing(8)
        self.profiles = QComboBox()
        self.profiles.activated.connect(lambda _i: self._apply())
        left = QVBoxLayout()
        left.addLayout(row(self.profiles, button("Save", self._save), button("Delete", self._delete)))
        left.addLayout(self.form)
        self.controls = QVBoxLayout()
        left.addLayout(self.controls)
        left.addStretch()
        side = QWidget()
        side.setLayout(left)
        side.setFixedWidth(360)
        left.setContentsMargins(0, 0, 12, 0)
        self.right = QVBoxLayout()
        layout = row(side)
        layout.addLayout(self.right, 1)
        layout.setContentsMargins(0, 12, 0, 0)
        self.setLayout(layout)
        self.build()
        self._reload()

    def build(self) -> None:
        raise NotImplementedError

    def field(self, name: str, text: str, widget: QWidget) -> None:
        self.fields[name] = widget
        self.form.addRow(text, widget)

    def secret(self, name: str, text: str) -> None:
        self.secrets[name] = secret_edit()
        self.form.addRow(text, self.secrets[name])

    def port(self, value: int) -> QSpinBox:
        box = QSpinBox()
        box.setRange(1, 65535)
        box.setValue(value)
        return box

    def value(self, name: str):
        w = self.fields[name]
        return w.value() if isinstance(w, QSpinBox) else w.currentText() if isinstance(w, QComboBox) else w.isChecked() if isinstance(w, QCheckBox) else w.text().strip()

    def _reload(self) -> None:
        self.profiles.clear()
        self.profiles.addItem("New connection", None)
        for p in self.ctx.repos.integrations.of_kind(self.kind):
            self.profiles.addItem(p.name, p)

    def _apply(self) -> None:
        profile = self.profiles.currentData()
        if profile is None:
            return
        try:
            secrets = json.loads(unprotect(profile.secrets_protected) or "{}")
        except SecretError as exc:
            self.page.error(f"The saved credentials cannot be read by this Windows account: {exc}")
            secrets = {}
        for name, value in json.loads(profile.config_json).items():
            w = self.fields.get(name)
            if isinstance(w, QSpinBox):
                w.setValue(value)
            elif isinstance(w, QComboBox):
                w.setCurrentText(value)
            elif isinstance(w, QCheckBox):
                w.setChecked(value)
            elif isinstance(w, QLineEdit):
                w.setText(value)
        for name, edit in self.secrets.items():
            edit.setText(secrets.get(name, ""))

    def _save(self) -> None:
        try:
            host = validate_host(self.value("host"))
            config = json.dumps({n: self.value(n) for n in self.fields})
            secrets = protect(json.dumps({n: e.text() for n, e in self.secrets.items()}))
        except (ValueError, SecretError) as exc:
            self.page.error(exc)
            return
        profile = self.profiles.currentData()
        if profile is not None:
            self.ctx.repos.integrations.update(profile.id, name=host, config_json=config, secrets_protected=secrets)
        else:
            self.ctx.repos.integrations.add(IntegrationProfile(kind=self.kind, name=host, config_json=config, secrets_protected=secrets))
        self._reload()
        self.profiles.setCurrentIndex(self.profiles.findText(host))

    def _delete(self) -> None:
        profile = self.profiles.currentData()
        if profile is not None and self.page.confirm(f"Delete the saved connection {profile.name}?"):
            self.ctx.repos.integrations.delete(profile.id)
            self._reload()

    def run(self, function, on_result, on_error=None) -> None:
        if self.task is None or not self.task.active:
            self.task = Task(lambda _t, _e: function(), on_result, on_error=on_error or self.page.error)


class SnmpTab(_Tab):
    kind = "snmp"

    def build(self) -> None:
        self._last: SnmpSnapshot | None = None
        self._source: SnmpConfig | None = None
        self._rates: dict[int, tuple[float, float]] = {}
        version, auth, priv = QComboBox(), QComboBox(), QComboBox()
        version.addItems(["2c", "3"])
        auth.addItems(list(AUTH_PROTOCOLS))
        auth.setCurrentText("SHA256")
        priv.addItems(list(PRIV_PROTOCOLS))
        priv.setCurrentText("AES128")
        self.field("host", "Host", QLineEdit())
        self.field("port", "Port", self.port(161))
        self.field("version", "Version", version)
        self.secret("community", "Community (v2c)")
        self.field("username", "User (v3)", QLineEdit())
        self.field("auth", "Authentication (v3)", auth)
        self.secret("auth_key", "Authentication key")
        self.field("priv", "Privacy (v3)", priv)
        self.secret("priv_key", "Privacy key")

        def adapt() -> None:
            v3 = version.currentText() == "3"
            self.secrets["community"].setEnabled(not v3)
            for w in (self.fields["username"], auth, self.secrets["auth_key"], priv, self.secrets["priv_key"]):
                w.setEnabled(v3)
        version.currentIndexChanged.connect(lambda _i: adapt())
        adapt()
        self.auto = QCheckBox("Repeat every 10 seconds")
        self.controls.addLayout(row(button("Poll", self.poll, True), self.auto, None))
        self.controls.addWidget(label("SNMP v2c sends the community string without encryption. Prefer v3 where the device supports it." if has("snmp") else "The optional package 'pysnmp' is not installed.", "muted", True))
        grid = QGridLayout()
        grid.setSpacing(10)
        self.cards = {n: MetricCard(n) for n in ("Device", "Uptime", "CPU", "Memory")}
        for n, card in enumerate(self.cards.values()):
            grid.addWidget(card, 0, n)
        self.table = DataTable([
            Column("Interface", lambda i: i.name, width=170), Column("Status", lambda i: i.status, width=100, status=lambda i: i.status), Column("Speed", lambda i: bitrate(i.speed_bps / 8) if i.speed_bps else DASH, lambda i: i.speed_bps, 95, right=True),
            Column("In", lambda i: bitrate(self._rates[i.index][0]) if i.index in self._rates else DASH, lambda i: self._rates.get(i.index, (None,))[0], 95, right=True),
            Column("Out", lambda i: bitrate(self._rates[i.index][1]) if i.index in self._rates else DASH, lambda i: self._rates.get(i.index, (0, None))[1], 95, right=True),
            Column("Received", lambda i: size(i.in_octets), lambda i: i.in_octets, 90, right=True), Column("Sent", lambda i: size(i.out_octets), lambda i: i.out_octets, 90, right=True),
            Column("Errors in / out", lambda i: f"{DASH if i.in_errors is None else i.in_errors} / {DASH if i.out_errors is None else i.out_errors}")], key=lambda i: i.index, empty="Enter a device and press Poll. Rates appear after the second poll.")
        self.right.addLayout(grid)
        self.right.addWidget(self.table, 1)
        self.startTimer(10_000)

    def timerEvent(self, _event) -> None:
        if self.auto.isChecked() and self.isVisible() and self._last is not None:
            self.poll()

    def poll(self) -> None:
        try:
            config = SnmpConfig(validate_host(self.value("host")), self.value("port"), self.value("version"), self.secrets["community"].text(), self.value("username"), self.value("auth"),
                                self.secrets["auth_key"].text(), self.value("priv"), self.secrets["priv_key"].text())
        except ValueError as exc:
            self.page.error(exc)
            return
        self.run(lambda: poll(config), lambda s: self._show(config, s), self._failed)

    def _failed(self, error: Exception) -> None:
        self.auto.setChecked(False)
        self.page.error(error)

    def _show(self, config: SnmpConfig, s: SnmpSnapshot) -> None:
        self._rates = rates(self._last, s) if self._last is not None and config == self._source else {}
        self._last, self._source = s, config
        self.cards["Device"].set(s.system.get("name") or config.host, s.system.get("description", "")[:160])
        self.cards["Uptime"].set(duration(s.uptime_s))
        self.cards["CPU"].set(pct(s.cpu_pct, 0), "" if s.cpu_pct is not None else "Not offered by this device")
        if s.memory_total and s.memory_used is not None:
            self.cards["Memory"].set(pct(100 * s.memory_used / s.memory_total, 0), f"{size(s.memory_used)} of {size(s.memory_total)}")
        else:
            self.cards["Memory"].set(DASH, "Not offered by this device")
        self.table.set_rows(s.interfaces)


class MikrotikTab(_Tab):
    kind = "mikrotik"

    def build(self) -> None:
        tls, verify = QCheckBox("Encrypted (api-ssl)"), QCheckBox("Verify certificate")
        tls.setChecked(True)
        verify.setChecked(True)
        self.field("host", "Host", QLineEdit())
        self.field("tls", "", tls)
        self.field("verify", "", verify)
        self.field("port", "Port", self.port(8729))
        self.field("username", "User", QLineEdit())
        self.secret("password", "Password")

        def adapt(on: bool) -> None:
            verify.setEnabled(on)
            if self.fields["port"].value() in (8728, 8729):
                self.fields["port"].setValue(8729 if on else 8728)
        tls.toggled.connect(adapt)
        self.command = QComboBox()
        self.command.addItems(list(READ_COMMANDS))
        self.controls.addLayout(row(self.command, button("Read", self.read, True)))
        self.link = button("Add neighbours to topology", self._import)
        self.link.setEnabled(False)
        self.controls.addWidget(self.link)
        self.controls.addWidget(label("Read-only. Create a RouterOS user with the 'read' and 'api' policies for this purpose. Without encryption the password is sent in plain text.", "muted", True))
        self._rows: list[dict[str, str]] = []
        self._host = ""
        self.output = QVBoxLayout()
        self.table: DataTable | None = None
        self.right.addLayout(self.output, 1)
        self._show([])

    def read(self) -> None:
        try:
            host = validate_host(self.value("host"))
        except ValueError as exc:
            self.page.error(exc)
            return
        config = RouterOsConfig(host, self.value("username"), self.secrets["password"].text(), self.value("port"), self.value("tls"), self.value("verify"))
        name = self.command.currentText()

        def work():
            with RouterOsClient(config) as client:
                return client.read(READ_COMMANDS[name])

        def show(rows) -> None:
            self._host = host
            self._show(rows)
            self.link.setEnabled(name == "Neighbours" and bool(rows))
        self.run(work, show)

    def _show(self, rows: list[dict[str, str]]) -> None:
        self._rows = rows
        keys = list(dict.fromkeys(k for r in rows for k in r if k != ".id"))[:14] or ["Result"]
        if self.table is not None:
            self.table.deleteLater()
        self.table = DataTable([Column(k, lambda r, k=k: r.get(k, ""), width=130) for k in keys], empty="Choose what to read and press Read" if not self._host else "The router returned no entries")
        self.table.set_rows(rows)
        self.output.addWidget(self.table)

    def _import(self) -> None:
        try:
            count = self.ctx.topology.import_neighbours(self._host, self._rows)
        except LookupError as exc:
            self.page.error(exc)
            return
        self.page.window_.notify("Topology updated", f"{count} neighbour connections were added for devices in the inventory.", "ok")


class SshTab(_Tab):
    kind = "ssh"

    def build(self) -> None:
        self.field("host", "Host", QLineEdit())
        self.field("port", "Port", self.port(22))
        self.field("username", "User", QLineEdit())
        self.secret("password", "Password or key passphrase")
        key = QLineEdit()
        key.setPlaceholderText("Optional private key file")
        self.fields["key_file"] = key
        self.form.addRow("Key file", row(key, button("…", lambda: key.setText(QFileDialog.getOpenFileName(self, "Private key")[0] or key.text()))))
        self.preset = QComboBox()
        self.preset.addItems(list(PRESETS))
        self.controls.addLayout(row(self.preset, button("Run", self.start, True)))
        self.controls.addWidget(label("Only the listed read-only commands can be run. You confirm the fingerprint of each host once." if has("ssh") else "The optional package 'paramiko' is not installed.", "muted", True))
        self.output = QPlainTextEdit()
        self.output.setObjectName("console")
        self.output.setReadOnly(True)
        self.right.addWidget(self.output, 1)

    def start(self) -> None:
        try:
            config = SshConfig(validate_host(self.value("host")), self.value("username"), self.secrets["password"].text(), self.value("key_file"), self.value("port"))
        except ValueError as exc:
            self.page.error(exc)
            return
        preset, hosts = self.preset.currentText(), self.ctx.known_hosts
        self.output.setPlainText("Connecting …")

        def failed(error: Exception) -> None:
            self.output.clear()
            if not isinstance(error, UnknownHostKeyError):
                self.page.error(error)
                return
            question = f"{error}\n\nCompare the fingerprint with the one shown on the device. Do you trust this host?"
            if QMessageBox.question(self, "Unknown host", question, defaultButton=QMessageBox.StandardButton.No) is QMessageBox.StandardButton.Yes:
                trust_host(config, hosts, error)
                self.start()
        self.run(lambda: run_preset(config, preset, hosts), self.output.setPlainText, failed)


class IntegrationsPage(Page):
    title = "Integrations"
    subtitle = "Optional read-only access to network equipment. This application never changes the configuration of a device."

    def build(self) -> None:
        tabs = QTabWidget()
        for text, kind in (("SNMP", SnmpTab), ("MikroTik RouterOS", MikrotikTab), ("SSH diagnostics", SshTab)):
            tabs.addTab(kind(self), text)
        self.body.addWidget(tabs, 1)
