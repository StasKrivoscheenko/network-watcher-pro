from __future__ import annotations

from PySide6.QtWidgets import QCheckBox, QComboBox, QInputDialog, QLineEdit, QMenu

from app.core.event_bus import Topic
from app.database.models import DEVICE_TYPES
from app.topology.topology_models import HOST_KEY, LinkKind
from app.ui.common import FormDialog, Page, ask_path, button, label, row, search_box
from app.ui.widgets.device_table import Column, DataTable
from app.ui.widgets.topology_view import TopologyView


class TopologyPage(Page):
    title = "Network Topology"
    refresh_ms = 4000

    def build(self) -> None:
        self.view = TopologyView()
        self.search = search_box("Find a device …", self._search, 200)
        self.kind = QComboBox()
        self.kind.addItems(["All types", *DEVICE_TYPES])
        self.kind.currentIndexChanged.connect(lambda _i: self._filter())
        groups = QCheckBox("Show groups")
        groups.setChecked(True)
        groups.toggled.connect(self._groups)
        self.body.addLayout(row(self.search, self.kind, groups, None, button("Connections …", self._links), button("Fit", self.view.fit), button("Arrange", self._arrange)))
        self.body.addWidget(self.view, 1)
        self.body.addWidget(label("Solid neutral line: discovered (routing table or neighbour protocol).  Dashed: inferred from the subnet, the physical path is unknown.  Solid blue: added by you.\n"
                                  "Ring: green online, yellow degraded, red offline, gray not monitored or unknown.  Click a device for details, right-click for tools, drag to arrange.", "muted", True))
        self.actions_row.addWidget(button("Export image", self._export))
        self.view.node_opened.connect(lambda n: n.device_id is not None and self.window_.open_device(n.device_id))
        self.view.node_menu.connect(self._menu)
        self.view.layout_changed.connect(lambda: self.ctx.repos.topology.save_positions(self.view.positions()))
        self.bridge.on(Topic.DEVICES_CHANGED, lambda _p: self.isVisible() and self.refresh())

    def refresh(self) -> None:
        shown = self.view.positions()  # nodes that are already placed stay where they are

        def query():
            graph = self.ctx.topology.build()
            return graph, self.ctx.topology.layout(graph, shown | self.ctx.repos.topology.positions())
        self.load("graph", query, self._show)

    def _show(self, data) -> None:
        self.view.set_graph(*data)
        self._filter()

    def _filter(self) -> None:
        kind = self.kind.currentText() if self.kind.currentIndex() else None
        self.view.apply_filter(lambda n: kind is None or n.device_type == kind)

    def _groups(self, on: bool) -> None:
        self.view.show_groups = on
        self.view.viewport().update()

    def _search(self, text: str) -> None:
        needle = text.strip().lower()
        if needle:
            self.view.focus_on(lambda n: needle in n.label.lower() or needle in n.address)

    def _arrange(self) -> None:
        def query():
            return self.ctx.topology.layout(self.ctx.topology.build())

        def apply(positions) -> None:
            self.view.move_nodes(positions)
            self.ctx.repos.topology.save_positions(positions)
        self.load("arrange", query, apply)

    def _menu(self, node, position) -> None:
        menu = QMenu(self)
        if node.device_id is not None:
            menu.addAction("Details", lambda: self.window_.open_device(node.device_id))
            for text, tool in (("Ping", "ping"), ("Traceroute", "traceroute"), ("Check ports", "ports")):
                menu.addAction(text, lambda t=tool: self.window_.open_tool(t, node.address))
            menu.addSeparator()
            menu.addAction("Set group …", lambda: self._set_group(node))
        menu.addAction("Connect to …", lambda: self._add_link(node.key))
        menu.exec(position)

    def _set_group(self, node) -> None:
        chosen = {n.device_id for n in self.view.selected_nodes() if n.device_id is not None} | {node.device_id}
        name, ok = QInputDialog.getText(self, "Set group", f"Group name for {len(chosen)} device(s), empty to remove", text=node.group)
        if ok:
            for device_id in chosen:
                self.ctx.devices.edit(device_id, group_name=name.strip())

    def _names(self) -> list[tuple[str, str]]:
        return sorted(((i.node.key, f"{i.node.label} ({i.node.address})") for i in self.view.nodes.values()), key=lambda x: x[1].lower())

    def _add_link(self, source: str | None = None, parent=None) -> None:
        first, second, text = QComboBox(), QComboBox(), QLineEdit()
        for key, name in self._names():
            first.addItem(name, key)
            second.addItem(name, key)
        first.setCurrentIndex(max(0, first.findData(source or HOST_KEY)))
        text.setPlaceholderText("Optional, for example: port 3")
        dialog = FormDialog(parent or self, "Add connection", lambda: self.ctx.repos.topology.add_link(first.currentData(), second.currentData(), "manual", text.text().strip()))
        for title, widget in (("From", first), ("To", second), ("Label", text)):
            dialog.form.addRow(title, widget)
        if dialog.exec():
            self.refresh()

    def _links(self) -> None:
        names = dict(self._names())
        dialog = FormDialog(self, "Known connections", lambda: None, "Close")
        dialog.resize(700, 380)
        table = DataTable([Column("From", lambda x: names.get(x.source, x.source), width=210), Column("To", lambda x: names.get(x.target, x.target), width=210),
                           Column("Origin", lambda x: LinkKind(x.kind).value.capitalize(), width=90), Column("Label", lambda x: x.label)], key=lambda x: x.id, empty="No manual or discovered connections")

        def reload() -> None:
            table.set_rows(self.ctx.repos.topology.links())
            self.refresh()

        def add() -> None:
            self._add_link(parent=dialog)
            reload()

        def remove() -> None:
            for link in table.selected():
                self.ctx.repos.topology.delete_link(link.source, link.target)
            reload()

        dialog.form.addRow(label("Inferred connections are derived automatically and disappear when you add the real one.", "muted", True))
        dialog.form.addRow(table)
        dialog.form.addRow(row(button("Add", add), button("Delete selected", remove), None))
        reload()
        dialog.exec()

    def _export(self) -> None:
        path = ask_path(self, "Network topology", "PNG image (*.png)")
        if path is not None:
            if self.view.save_image(str(path)):
                self.window_.notify("Export finished", str(path), "ok")
            else:
                self.error("The image could not be written.")
