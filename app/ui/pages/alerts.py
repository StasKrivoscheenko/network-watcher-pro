from __future__ import annotations

from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QSpinBox, QTabWidget, QVBoxLayout, QWidget

from app.alerts.alert_rules import ALERT_TYPES, SEVERITIES
from app.core.event_bus import Topic
from app.core.validation import ValidationError
from app.database.models import AlertRule
from app.services.formatting import DASH, duration, when
from app.ui.common import FormDialog, Page, button, label, row, search_box
from app.ui.widgets.device_table import Column, DataTable


class AlertsPage(Page):
    title = "Alerts"
    subtitle = "An alert fires once per incident. The cooldown limits repetitions, and alerts that arrive together are grouped into one notification."

    def build(self) -> None:
        self._names: dict[int, str] = {}
        self.table = DataTable([
            Column("Severity", lambda a: a.severity.capitalize(), lambda a: SEVERITIES.index(a.severity), 95, status=lambda a: a.severity), Column("Time", lambda a: when(a.created_at), lambda a: a.created_at, 145),
            Column("Alert", lambda a: ALERT_TYPES[a.alert_type].title, width=190), Column("Message", lambda a: a.message, width=470),
            Column("Acknowledged", lambda a: when(a.acknowledged_at), lambda a: a.acknowledged_at)], key=lambda a: a.id, empty="No alerts", sort=1, descending=True)
        self.only_active = QCheckBox("Active only")
        self.only_active.toggled.connect(lambda _on: self.refresh())
        history = QWidget()
        layout = QVBoxLayout(history)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.addLayout(row(search_box("Search alerts …", lambda t: self.table.set_filter(t)), self.only_active, None, button("Acknowledge selected", self._acknowledge), button("Acknowledge all", self._acknowledge_all)))
        layout.addWidget(self.table, 1)
        self.rules = DataTable([
            Column("Alert", lambda r: ALERT_TYPES[r.alert_type].title, width=220), Column("Target", lambda r: self._names.get(r.target_id, "Deleted target") if r.target_id else "All", width=170),
            Column("Enabled", lambda r: "Yes" if r.is_enabled else "No", width=75, status=lambda r: "Online" if r.is_enabled else "Unknown"), Column("Severity", lambda r: r.severity.capitalize(), width=85),
            Column("Threshold", lambda r: f"{r.threshold:g} {ALERT_TYPES[r.alert_type].unit}" if r.threshold is not None else DASH, width=150),
            Column("Consecutive", lambda r: str(r.consecutive) if ALERT_TYPES[r.alert_type].uses_consecutive else DASH, width=95), Column("Cooldown", lambda r: duration(r.cooldown_seconds))],
            key=lambda r: r.id, empty="No rules")
        self.rules.activated_row.connect(self._edit)
        editor = QWidget()
        layout = QVBoxLayout(editor)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.addWidget(label("A rule for one target replaces the general rule of the same type for that target.", "muted", True))
        layout.addLayout(row(button("Edit", lambda: self._selected(self._edit)), button("Enable / disable", lambda: self._selected(self._toggle)), button("Add rule for a target", lambda: self._edit(None)),
                             button("Delete", lambda: self._selected(self._delete)), None))
        layout.addWidget(self.rules, 1)
        tabs = QTabWidget()
        tabs.addTab(history, "Alert history")
        tabs.addTab(editor, "Rules")
        self.body.addWidget(tabs, 1)
        self.actions_row.addWidget(button("Notification settings", lambda: self.window_.open_page("settings")))
        self.actions_row.addWidget(button("Export", lambda: self.export_table(self.table, "Alerts")))
        self.bridge.on(Topic.ALERT, lambda _n: self.isVisible() and self.refresh())

    def refresh(self) -> None:
        active, repos = self.only_active.isChecked(), self.ctx.repos

        def query():
            return repos.alerts.recent(active), repos.alert_rules.all(), {t.id: t.name or t.target_address for t in repos.targets.all()}

        def show(data) -> None:
            self._names = data[2]
            self.table.set_rows(data[0])
            self.rules.set_rows(data[1])
            self.window_.update_alert_count()
        self.load("alerts", query, show)

    def _acknowledge(self) -> None:
        self.ctx.repos.alerts.acknowledge([a.id for a in self.table.selected()])
        self.refresh()

    def _acknowledge_all(self) -> None:
        self.ctx.repos.alerts.acknowledge()
        self.refresh()

    def _selected(self, action) -> None:
        if rows := self.rules.selected():
            action(rows[0])
        else:
            self.error("Select a rule first.")

    def _changed(self) -> None:
        self.ctx.alerts.reload_rules()
        self.refresh()

    def _toggle(self, rule: AlertRule) -> None:
        self.ctx.repos.alert_rules.update(rule.id, is_enabled=not rule.is_enabled)
        self._changed()

    def _delete(self, rule: AlertRule) -> None:
        if rule.target_id is None:
            self.error("General rules cannot be deleted. Disable the rule instead.")
        elif self.confirm("Delete this rule? The general rule applies to the target again."):
            self.ctx.repos.alert_rules.delete(rule.id)
            self._changed()

    def _edit(self, rule: AlertRule | None) -> None:
        kind, target, severity = QComboBox(), QComboBox(), QComboBox()
        for t in ALERT_TYPES.values():
            if rule is not None or t.per_target:
                kind.addItem(t.title, t.key)
        target.addItem("All targets", None)
        for t in self.ctx.repos.targets.all():
            target.addItem(t.name or t.target_address, t.id)
        severity.addItems(SEVERITIES)
        threshold, consecutive, cooldown = QDoubleSpinBox(), QSpinBox(), QSpinBox()
        threshold.setRange(0, 100_000)
        threshold.setDecimals(1)
        consecutive.setRange(1, 1000)
        cooldown.setRange(0, 86_400)
        cooldown.setSuffix(" s")
        enabled = QCheckBox("Enabled")
        enabled.setChecked(rule.is_enabled if rule else True)

        def adapt() -> None:
            info = ALERT_TYPES[kind.currentData()]
            threshold.setEnabled(info.threshold is not None)
            threshold.setSuffix(f" {info.unit}" if info.unit else "")
            consecutive.setEnabled(info.uses_consecutive)
            if rule is None:
                threshold.setValue(info.threshold or 0)
                consecutive.setValue(info.consecutive)
                severity.setCurrentText(info.severity)
                cooldown.setValue(300)

        kind.currentIndexChanged.connect(lambda _i: adapt())
        if rule is not None:
            kind.setCurrentIndex(kind.findData(rule.alert_type))
            target.setCurrentIndex(target.findData(rule.target_id))
            severity.setCurrentText(rule.severity)
            threshold.setValue(rule.threshold or 0)
            consecutive.setValue(rule.consecutive)
            cooldown.setValue(rule.cooldown_seconds)
            kind.setEnabled(False)
            target.setEnabled(False)
        adapt()

        def submit() -> None:
            info = ALERT_TYPES[kind.currentData()]
            values = dict(severity=severity.currentText(), threshold=threshold.value() if info.threshold is not None else None, consecutive=consecutive.value(), cooldown_seconds=cooldown.value(), is_enabled=enabled.isChecked())
            if rule is not None:
                self.ctx.repos.alert_rules.update(rule.id, **values)
                return
            if target.currentData() is None:
                raise ValidationError("Choose the target to which the rule applies.")
            if any(r.alert_type == info.key and r.target_id == target.currentData() for r in self.ctx.repos.alert_rules.all()):
                raise ValidationError("This target already has a rule of this type. Edit that rule instead.")
            self.ctx.repos.alert_rules.add(AlertRule(alert_type=info.key, target_id=target.currentData(), **values))

        dialog = FormDialog(self, "Edit rule" if rule else "Add rule for a target", submit)
        for text, widget in (("Alert", kind), ("Target", target), ("Severity", severity), ("Threshold", threshold), ("Consecutive failures or measurements", consecutive), ("Cooldown", cooldown), ("", enabled)):
            dialog.form.addRow(text, widget)
        if dialog.exec():
            self._changed()
