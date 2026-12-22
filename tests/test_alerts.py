import http.server
import json
import threading

import pytest

from app.alerts.alert_engine import AlertEngine, AlertNotice
from app.alerts.notification_service import NotificationService, post_webhook, validate_webhook
from app.core.event_bus import Topic
from app.core.secrets import protect
from app.core.settings import AppSettings
from app.core.validation import ValidationError
from app.database.models import AlertRule, Device, MonitoringTarget
from app.monitoring.metrics_collector import MetricsCollector, Thresholds
from tests.test_monitoring import Internet, m, spec


class Rig:
    def __init__(self, repos, bus):
        self.repos, self.bus, self.now = repos, bus, 10_000.0
        self.device = repos.devices.add(Device(ip_address="10.0.0.1"))
        target = repos.targets.add(MonitoringTarget(device_id=self.device.id, target_address="10.0.0.1"))
        self.spec = spec(target.id, device_id=self.device.id)
        self.collector = MetricsCollector(Thresholds(offline_after=3))
        self.alerts = AlertEngine(repos, bus, self.collector.metrics, clock=lambda: self.now)

    def feed(self, *results, ms=10.0):
        for ok in results:
            self.now += 1
            x = m(self.spec.id, ok, ms, self.now)
            change = self.collector.add(self.spec, x)
            self.bus.publish(Topic.MEASUREMENT, (self.spec, x))
            if change:
                self.bus.publish(Topic.STATE_CHANGED, change)

    def types(self):
        return [a.alert_type for a in reversed(self.repos.alerts.recent())]

    def rule(self, kind, **values):
        rule = next(r for r in self.repos.alert_rules.all() if r.alert_type == kind)
        self.repos.alert_rules.update(rule.id, **values)
        self.alerts.reload_rules()


@pytest.fixture
def rig(repos, bus):
    r = Rig(repos, bus)
    r.rule("packet_loss", is_enabled=False)
    return r


def test_offline_fires_once_then_recovery(rig):
    rig.feed(True, False, False)
    assert rig.types() == []
    rig.feed(False, False, False)
    assert rig.types() == ["device_offline"]
    rig.feed(True)
    assert rig.types() == ["device_offline", "device_online"]
    assert {e.event_type for e in rig.repos.events.search(device_id=rig.device.id, end=1e12)} == {"device_offline", "device_online"}


def test_cooldown_limits_flapping_and_later_reports_a_persistent_problem(rig):
    rig.rule("target_unstable", is_enabled=False)
    rig.rule("device_online", is_enabled=False)
    for _ in range(5):
        rig.feed(True, False, False, False)
    assert rig.types() == ["device_offline"]
    rig.now += 400
    rig.feed(False)
    assert rig.types() == ["device_offline"] * 2


def test_latency_needs_consecutive_measurements(rig):
    rig.rule("high_latency", threshold=100, consecutive=3)
    rig.feed(True, True, ms=500)
    rig.feed(True, ms=10)
    assert rig.types() == []
    rig.feed(True, True, True, ms=500)
    assert rig.types().count("high_latency") == 1


def test_target_rule_overrides_general_rule(rig):
    rig.repos.alert_rules.add(AlertRule(alert_type="device_offline", target_id=rig.spec.id, severity="info", consecutive=1, is_enabled=False))
    rig.alerts.reload_rules()
    rig.feed(True, False, False, False, False)
    assert rig.types() == []


def test_unknown_measurements_do_not_alert(rig):
    rig.feed(None, None, None, None)
    assert rig.types() == []


def test_packet_loss_alert(rig):
    rig.rule("packet_loss", is_enabled=True, threshold=20, consecutive=1)
    rig.rule("device_offline", is_enabled=False)
    rig.feed(True, True, True, False, False)
    assert "packet_loss" in rig.types()


def test_outage_alerts(repos, bus):
    AlertEngine(repos, bus, lambda _i: MetricsCollector().metrics(0))
    net = Internet(repos, bus)
    net.round(True, True, True, True)
    net.round(False, False, False, False)
    net.round(False, False, False, False)
    kinds = {a.alert_type for a in repos.alerts.recent()}
    assert {"internet_lost", "gateway_unavailable"} <= kinds


def test_acknowledge(rig):
    rig.feed(False, False, False)
    assert rig.repos.alerts.active_count() == 1
    rig.repos.alerts.acknowledge()
    assert rig.repos.alerts.active_count() == 0


def notice(n):
    return AlertNotice(n, "device_offline", "Device goes offline", "critical", f"device {n}", 0.0)


@pytest.fixture
def hook():
    received = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(500 if self.path == "/fail" else 302 if self.path == "/move" else 204)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *_a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", received
    server.shutdown()
    server.server_close()


def test_notifications_are_grouped_and_sent_to_the_webhook(bus, wait_for, hook):
    url, received = hook
    settings = AppSettings(webhook_enabled=True, webhook_url_protected=protect(url))
    shown = []
    service = NotificationService(bus, lambda: settings, group_seconds=0.1)
    service.desktop = lambda *a: shown.append(a)
    for n in range(6):
        bus.publish(Topic.ALERT, notice(n))
    assert wait_for(lambda: received)
    service.close()
    assert len(shown) == 1 and shown[0][0] == "6 network alerts" and "and 2 more" in shown[0][1]
    assert len(received) == 1 and len(received[0]["alerts"]) == 6


def test_webhook_failures_do_not_expose_the_address(hook):
    url, _ = hook
    for path in ("/fail", "/move"):
        with pytest.raises(RuntimeError) as error:
            post_webhook(f"{url}{path}", [notice(1)])
        assert "127.0.0.1" not in str(error.value)
    for bad in ("file:///c:/x", "ftp://x", "nonsense"):
        with pytest.raises(ValidationError):
            validate_webhook(bad)
