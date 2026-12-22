"""UI smoke tests on Qt's offscreen platform. Only loopback is measured."""

from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel

from app.core.application import AppContext
from app.ui import theme
from app.ui.main_window import PAGES, MainWindow


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    theme.apply_theme(instance, "dark")
    return instance


def wait_for(app, condition, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def window(app, tmp_path):
    ctx = AppContext(tmp_path)
    ctx.update_settings(autostart_monitoring=False, close_to_tray=False, desktop_notifications=False, authorized_scopes=["127.0.0.0/8"])
    for target in ctx.repos.targets.all():  # the defaults reach the internet
        ctx.repos.targets.delete(target.id)
    ctx.start()
    result = MainWindow(ctx)
    result.show()
    yield result
    result.quit()
    ctx.shutdown()


def test_every_page_opens_without_errors(app, window, caplog):
    for key in PAGES:
        window.open_page(key)
        wait_for(app, lambda: False, 0.25)
        assert window.stack.currentWidget() is window.pages[key]
    assert [r.message for r in caplog.records if r.levelname in ("ERROR", "CRITICAL")] == []


def test_port_scan_from_the_page_finds_a_local_listener(app, window):
    import socket

    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        window.open_tool("ports", "127.0.0.1")
        page = window.pages["ports"]
        page.ports.setText(str(port))
        page.start()
        assert wait_for(app, lambda: any("Finished: 1 open" in w.text() for w in page.findChildren(QLabel)))


def test_monitoring_state_and_events_reach_the_ui(app, window):
    device = window.ctx.devices.add(ip_address="127.0.0.1", hostname="loopback")
    window.ctx.devices.monitor([device.id], True)
    window.toggle_monitoring()
    window.open_page("devices")
    assert wait_for(app, lambda: any(r.status == "Online" for r in window.pages["devices"].table.visible_rows()), 15)
    window.toggle_monitoring()
    assert wait_for(app, lambda: not window.ctx.engine.running)


def test_dashboard_customization_is_stored(app, window):
    window.ctx.update_settings(dashboard_widgets=["latency", "status"])
    page = window.pages["dashboard"]
    page._create()
    assert list(page.widgets) == ["latency", "status"]


def test_topology_export_and_navigation(app, window, tmp_path):
    window.ctx.devices.add(ip_address="127.0.0.1", hostname="loopback")
    window.open_page("topology")
    view = window.pages["topology"].view
    assert wait_for(app, lambda: len(view.nodes) >= 1)
    assert view.save_image(str(tmp_path / "map.png")) and (tmp_path / "map.png").stat().st_size > 500


def test_gui_stays_responsive_with_many_targets(app, window):
    ids = [window.ctx.devices.add(ip_address=f"127.0.{n // 250}.{n % 250 + 1}").id for n in range(200)]
    window.ctx.devices.monitor(ids, True)
    window.toggle_monitoring()
    window.open_page("monitoring")
    longest, end = 0.0, time.monotonic() + 6
    while time.monotonic() < end:
        before = time.perf_counter()
        app.processEvents()
        longest = max(longest, time.perf_counter() - before)
        time.sleep(0.005)
    assert longest < 0.5


def test_starts_on_the_dashboard_and_stays_there(app, window):
    wait_for(app, lambda: False, 3)
    assert window.stack.currentWidget() is window.pages["dashboard"]
    assert list(window.pages) == ["dashboard"]
