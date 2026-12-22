"""Interactive topology graph based on Qt Graphics View."""

from __future__ import annotations

import networkx as nx
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import QGraphicsItem, QGraphicsPathItem, QGraphicsScene, QGraphicsView

from app.topology.topology_models import LinkKind, TopologyEdge, TopologyNode
from app.ui import theme

RADIUS = 22
EDGE_STYLE = {LinkKind.DISCOVERED: ("text", Qt.PenStyle.SolidLine, 2.0), LinkKind.INFERRED: ("neutral", Qt.PenStyle.DashLine, 1.4), LinkKind.MANUAL: ("accent", Qt.PenStyle.SolidLine, 2.0)}


class NodeItem(QGraphicsItem):
    def __init__(self, node: TopologyNode) -> None:
        super().__init__()
        self.node = node
        self.edges: list[EdgeItem] = []
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setZValue(2)
        self.set_node(node)

    def set_node(self, node: TopologyNode) -> None:
        self.node = node
        self.setToolTip(f"{node.label}\n{node.address}\n{node.device_type}, {node.status}" + (f"\nGroup: {node.group}" if node.group else ""))
        self.update()

    def boundingRect(self) -> QRectF:
        return QRectF(-95, -RADIUS - 6, 190, 2 * RADIUS + 48)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addEllipse(QPointF(0, 0), RADIUS + 3, RADIUS + 3)
        return path

    def paint(self, painter, _option, _widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.isSelected():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.color("selection"))
            painter.drawEllipse(QPointF(0, 0), RADIUS + 6, RADIUS + 6)
        painter.setBrush(theme.color("raised"))
        painter.setPen(QPen(QColor(theme.status_color(self.node.status)), 3))
        painter.drawEllipse(QPointF(0, 0), RADIUS, RADIUS)
        painter.drawPixmap(QRectF(-12, -12, 24, 24), theme.icon_pixmap(self.node.device_type, theme.token("text"), 24), QRectF(0, 0, 48, 48))
        metrics = painter.fontMetrics()
        detail = self.node.status if self.node.address == self.node.label else f"{self.node.address}  {self.node.status}"
        backdrop = theme.color("panel")
        backdrop.setAlpha(215)
        for text, name, top in ((self.node.label, "text", RADIUS + 5), (detail, "muted", RADIUS + 21)):
            text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, 184)
            width = metrics.horizontalAdvance(text) + 6
            painter.fillRect(QRectF(-width / 2, top, width, 16), backdrop)  # keeps labels readable over connections
            painter.setPen(theme.color(name))
            painter.drawText(QRectF(-95, top, 190, 16), Qt.AlignmentFlag.AlignCenter, text)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            for edge in self.edges:
                edge.update_path()
        return super().itemChange(change, value)


class EdgeItem(QGraphicsPathItem):
    def __init__(self, edge: TopologyEdge, a: NodeItem, b: NodeItem) -> None:
        super().__init__()
        self.edge, self.a, self.b = edge, a, b
        a.edges.append(self)
        b.edges.append(self)
        name, style, width = EDGE_STYLE[edge.kind]
        self.setPen(QPen(theme.color(name), width, style))
        origin = {LinkKind.DISCOVERED: "Discovered", LinkKind.INFERRED: "Inferred, physical path unknown", LinkKind.MANUAL: "Added manually"}[edge.kind]
        self.setToolTip(f"{origin}{': ' + edge.label if edge.label else ''}")
        self.setZValue(1)
        self.update_path()

    def update_path(self) -> None:
        path = QPainterPath(self.a.pos())
        path.lineTo(self.b.pos())
        self.setPath(path)

    def shape(self) -> QPainterPath:
        stroker = QPainterPathStroker()
        stroker.setWidth(10)
        return stroker.createStroke(self.path())


class TopologyView(QGraphicsView):
    node_opened = Signal(object)
    node_menu = Signal(object, object)  # node, global position
    layout_changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(theme.color("panel"))
        self.setMinimumHeight(260)
        self.nodes: dict[str, NodeItem] = {}
        self._structure: object = None
        self.show_groups = True

    def set_graph(self, graph: nx.Graph, positions: dict[str, tuple[float, float]]) -> None:
        """Update in place when only states changed, so that dragging and selection are not disturbed."""
        edges = [graph.edges[e]["edge"] for e in graph.edges]
        structure = (frozenset(graph.nodes), frozenset(edges))
        if structure == self._structure:
            for key, item in self.nodes.items():
                item.set_node(graph.nodes[key]["node"])
            self._scene.update()
            return
        first = self._structure is None
        self._structure = structure
        self._scene.clear()
        self.nodes = {}
        for key in graph.nodes:
            item = NodeItem(graph.nodes[key]["node"])
            item.setPos(*positions[key])
            self._scene.addItem(item)
            self.nodes[key] = item
        for edge in edges:
            self._scene.addItem(EdgeItem(edge, self.nodes[edge.source], self.nodes[edge.target]))
        bounds = self._scene.itemsBoundingRect()
        self._scene.setSceneRect(bounds.adjusted(-600, -600, 600, 600))
        if first:
            self.fit()

    def positions(self) -> dict[str, tuple[float, float]]:
        return {k: (i.pos().x(), i.pos().y()) for k, i in self.nodes.items()}

    def move_nodes(self, positions: dict[str, tuple[float, float]]) -> None:
        for key, (x, y) in positions.items():
            if key in self.nodes:
                self.nodes[key].setPos(x, y)
        self.fit()

    def apply_filter(self, accept) -> None:
        for item in self.nodes.values():
            item.setOpacity(1.0 if accept(item.node) else 0.15)
        self._scene.update()

    def focus_on(self, accept) -> None:
        item = next((i for i in self.nodes.values() if accept(i.node)), None)
        if item is not None:
            self._scene.clearSelection()
            item.setSelected(True)
            self.centerOn(item)

    def selected_nodes(self) -> list[TopologyNode]:
        return [i.node for i in self.nodes.values() if i.isSelected()]

    def fit(self) -> None:
        if self.nodes:
            bounds = self._bounds()
            self.fitInView(bounds, Qt.AspectRatioMode.KeepAspectRatio)
            if self.transform().m11() > 1.2:
                self.resetTransform()
                self.scale(1.2, 1.2)
                self.centerOn(bounds.center())

    def _bounds(self) -> QRectF:
        result = QRectF()
        for item in self.nodes.values():
            result = result.united(item.sceneBoundingRect())
        return result.adjusted(-40, -40, 40, 40)

    def save_image(self, path: str) -> bool:
        bounds = self._bounds()
        factor = min(2.0, 8000 / max(bounds.width(), bounds.height()))
        image = QImage(int(bounds.width() * factor), int(bounds.height() * factor), QImage.Format.Format_ARGB32)
        image.fill(theme.color("panel"))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._scene.render(painter, QRectF(image.rect()), bounds)
        painter.end()
        return image.save(path)

    def drawBackground(self, painter, rect) -> None:
        super().drawBackground(painter, rect)
        if not self.show_groups:
            return
        groups: dict[str, QRectF] = {}
        for item in self.nodes.values():
            if item.node.group:
                groups[item.node.group] = groups.get(item.node.group, QRectF()).united(item.sceneBoundingRect())
        for name, area in groups.items():
            area = area.adjusted(-10, -24, 10, 8)
            painter.setPen(QPen(theme.color("border"), 1.5))
            fill = theme.color("raised")
            fill.setAlpha(90)
            painter.setBrush(fill)
            painter.drawRoundedRect(area, 8, 8)
            painter.setPen(theme.color("muted"))
            painter.drawText(area.adjusted(10, 5, 0, 0), name)

    def wheelEvent(self, event) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        if 0.15 < self.transform().m11() * factor < 4:
            self.scale(factor, factor)

    def _node_at(self, position) -> NodeItem | None:
        return next((i for i in self.items(position) if isinstance(i, NodeItem)), None)

    def mousePressEvent(self, event) -> None:
        self._pressed = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        item = self._node_at(event.position().toPoint())
        if event.button() is Qt.MouseButton.LeftButton and item is not None:
            moved = (event.position().toPoint() - self._pressed).manhattanLength() > 4
            if moved:
                self.layout_changed.emit()
                self.viewport().update()
            elif not event.modifiers():
                self.node_opened.emit(item.node)

    def contextMenuEvent(self, event) -> None:
        item = self._node_at(event.pos())
        if item is not None:
            if not item.isSelected():
                self._scene.clearSelection()
                item.setSelected(True)
            self.node_menu.emit(item.node, event.globalPos())
