"""Main window: navigation, page lifecycle, notifications and the tray icon."""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QHBoxLayout, QMainWindow, QMenu, QStackedWidget, QSystemTrayIcon, QWidget

from app import APP_NAME
from app.core.application import AppContext
from app.core.event_bus import Topic
from app.ui import theme
from app.ui.common import Page
from app.ui.pages.alerts import AlertsPage
from app.ui.pages.dashboard import DashboardPage
from app.ui.pages.devices import DeviceDetails, DevicesPage
from app.ui.pages.diagnostics import DiagnosticsPage
from app.ui.pages.discovery import DiscoveryPage
from app.ui.pages.dns_tools import DnsPage
from app.ui.pages.history import HistoryPage
from app.ui.pages.integrations import IntegrationsPage
from app.ui.pages.interfaces import InterfacesPage
from app.ui.pages.internet_monitor import InternetPage
from app.ui.pages.monitoring import MonitoringPage
from app.ui.pages.ping_monitor import PingPage
from app.ui.pages.port_scanner import PortScannerPage
from app.ui.pages.reports import ReportsPage
from app.ui.pages.routing_table import RoutingPage
from app.ui.pages.settings import SettingsPage
from app.ui.pages.topology import TopologyPage
from app.ui.pages.traceroute import TraceroutePage
from app.ui.sidebar import Sidebar
from app.ui.widgets.alert_widget import ToastArea
from app.ui.workers import EventBridge, Task, cancel_all

log = logging.getLogger(__name__)
PAGES: dict[str, type[Page]] = {
    "dashboard": DashboardPage, "discovery": DiscoveryPage, "devices": DevicesPage, "monitoring": MonitoringPage, "internet": InternetPage, "ping": PingPage,
    "traceroute": TraceroutePage, "ports": PortScannerPage, "dns": DnsPage, "interfaces": InterfacesPage, "routing": RoutingPage, "topology": TopologyPage,
    "alerts": AlertsPage, "diagnostics": DiagnosticsPage, "integrations": IntegrationsPage, "reports": ReportsPage, "history": HistoryPage, "settings": SettingsPage}


class _DesktopNotifier(QObject):
    """Receives notifications on a worker thread and shows them on the GUI thread."""

    requested = Signal(str, str, str)


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.bridge = EventBridge(ctx.bus)
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(theme.app_icon())
        self.resize(1360, 860)
        self.setMinimumSize(900, 600)
        self.pages: dict[str, Page] = {}
        self._details: dict[int, DeviceDetails] = {}
        self._quitting = False
        self._tray_hint = False
        self._toggling: Task | None = None
        self.stack = QStackedWidget()
        self.sidebar = Sidebar([(k, p.title) for k, p in PAGES.items()], ctx.settings.current.sidebar_collapsed)
        self.sidebar.page_selected.connect(self.open_page)
        self.sidebar.collapsed_changed.connect(lambda c: ctx.update_settings(sidebar_collapsed=c))
        center = QWidget()
        layout = QHBoxLayout(center)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.sidebar)
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(center)
        self.toasts = ToastArea(center, lambda: self.open_page("alerts"))
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)
        self._build_tray()
        self._notifier = _DesktopNotifier()
        self._notifier.requested.connect(self._desktop, Qt.ConnectionType.QueuedConnection)
        ctx.notifications.desktop = self._notifier.requested.emit
        self.bridge.on(Topic.ALERT, self._alert)
        self.bridge.on(Topic.CONNECTIVITY, lambda _s: self._update_status())
        self._status_timer = QTimer(self)
        self._status_timer.timeout.connect(self._update_status)
        self._status_timer.start(2000)
        self._update_status()
        self.update_alert_count()
        self.open_page("dashboard")

    # --- navigation ---------------------------------------------------------------------------

    def page(self, key: str) -> Page:
        if key not in self.pages:
            self.pages[key] = PAGES[key](self.ctx, self.bridge, self)
            self.stack.addWidget(self.pages[key])
        return self.pages[key]

    def open_page(self, key: str) -> None:
        page = self.page(key)
        self.stack.setCurrentWidget(page)
        self.sidebar.select(key)
        self._timer.stop()
        if page.refresh_ms:
            self._timer.start(page.refresh_ms)
        page.setFocus()
        page.refresh()

    def _refresh(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self.stack.currentWidget().refresh()

    def open_tool(self, key: str, address: str) -> None:
        self.open_page(key)
        self.pages[key].set_target(address)

    def open_report(self, kind: str) -> None:
        self.open_page("reports")
        self.pages["reports"].show_report(kind)

    def open_device(self, device_id: int) -> None:
        dialog = self._details.get(device_id)
        if dialog is None:
            dialog = DeviceDetails(self, self.ctx, device_id)
            dialog.destroyed.connect(lambda *_: self._details.pop(device_id, None))
            self._details[device_id] = dialog
        dialog.show()
        dialog.raise_()

    def open_device_by_ip(self, address: str) -> None:
        device = self.ctx.repos.devices.by_ip(address)
        if device is not None:
            self.open_device(device.id)

    # --- monitoring and notifications ---------------------------------------------------------

    def toggle_monitoring(self) -> None:
        if self._toggling is not None and self._toggling.active:
            return
        action = self.ctx.stop_monitoring if self.ctx.engine.running else self.ctx.start_monitoring

        def done() -> None:
            self._update_status()
            self._refresh()
        self._toggling = Task(lambda _t, _e: action(), on_done=done, on_error=lambda e: self.notify("Monitoring", str(e), "critical"))

    def _update_status(self) -> None:
        running = self.ctx.engine.running
        status = self.ctx.outages.state.status.value
        self.sidebar.set_status(f"Internet: {status}" if running else "Monitoring stopped", theme.STATUS_ROLE.get(status, "neutral") if running else "neutral")
        if self.tray is not None:
            self.tray.setToolTip(f"{APP_NAME}\n" + (f"Internet: {status}" if running else "Monitoring stopped"))
            self._tray_toggle.setText("Stop monitoring" if running else "Start monitoring")

    def update_alert_count(self) -> None:
        self.sidebar.set_badge("alerts", self.ctx.repos.alerts.active_count())

    def notify(self, title: str, text: str, status: str = "info") -> None:
        self.toasts.show(title, text, status)

    def _alert(self, notice) -> None:
        self.update_alert_count()
        if self.isVisible():
            self.toasts.alert(notice)

    def _desktop(self, title: str, text: str, severity: str) -> None:
        settings = self.ctx.settings.current
        if settings.alert_sound:
            QApplication.beep()
        if settings.desktop_notifications and self.tray is not None and not self.isActiveWindow():
            kind = {"critical": QSystemTrayIcon.MessageIcon.Critical, "warning": QSystemTrayIcon.MessageIcon.Warning}.get(severity, QSystemTrayIcon.MessageIcon.Information)
            self.tray.showMessage(title, text, kind, 8000)

    # --- window and tray ----------------------------------------------------------------------

    def _build_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        self._tray_toggle = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(theme.app_icon(), self)
        self._menu = QMenu()
        self._menu.addAction("Open", self.restore)
        self._tray_toggle = self._menu.addAction("Stop monitoring", self.toggle_monitoring)
        self._menu.addSeparator()
        self._menu.addAction("Quit", self.quit)
        self.tray.setContextMenu(self._menu)
        self.tray.activated.connect(lambda reason: reason is QSystemTrayIcon.ActivationReason.Trigger and self.restore())
        self.tray.messageClicked.connect(lambda: (self.restore(), self.open_page("alerts")))
        self.tray.show()

    def restore(self) -> None:
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()
        self._refresh()

    def quit(self) -> None:
        self._quitting = True
        self.close()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.toasts.arrange()

    def closeEvent(self, event) -> None:
        if not self._quitting and self.tray is not None and self.ctx.settings.current.close_to_tray:
            event.ignore()
            self.hide()
            if not self._tray_hint:
                self._tray_hint = True
                self.tray.showMessage(APP_NAME, "Monitoring continues in the notification area. Use the icon there to quit.", QSystemTrayIcon.MessageIcon.Information, 5000)
            return
        event.accept()
        self._timer.stop()
        self._status_timer.stop()
        self.ctx.notifications.desktop = None
        self.bridge.close()
        cancel_all()
        if self.tray is not None:
            self.tray.hide()
        QApplication.quit()
