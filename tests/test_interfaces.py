import pytest

from app.core.event_bus import EventBus, Topic
from app.core.tasks import CancellationToken, CancelledError
from app.core.validation import ValidationError
from app.network import native_commands
from app.network.interface_manager import InterfaceInfo, list_interfaces, primary_interface
from app.network.routing_table import list_routes
from app.network.subnet_detector import local_subnets
from app.network.traffic_monitor import TrafficMonitor, counter_delta


def interface(name="eth", ip="192.168.1.5", prefix=24, up=True, gateways=("192.168.1.1",), kind="Ethernet"):
    return InterfaceInfo(1, name, name, "", kind, up, 0, 1500, ((ip, prefix),), (("fe80::1%3", 64),), gateways, (), 10)


def test_subnet_detection_skips_unusable_interfaces():
    items = [interface(), interface("down", "10.0.0.1", up=False), interface("apipa", "169.254.1.1", 16), interface("lo", "127.0.0.1", 8, kind="Loopback")]
    subnets = local_subnets(items)
    assert [(str(s.network), s.gateway) for s in subnets] == [("192.168.1.0/24", "192.168.1.1")]
    assert items[0].netmasks == ["255.255.255.0"]


def test_primary_interface_needs_a_gateway():
    assert primary_interface([interface(gateways=())]) is None
    assert primary_interface([interface("a", up=False), interface("b")]).name == "b"


@pytest.mark.integration
def test_real_interfaces_and_routes():
    interfaces = list_interfaces()
    loopback = next(i for i in interfaces if i.is_loopback)
    assert ("127.0.0.1", 8) in loopback.ipv4 and all(i.name for i in interfaces)
    routes = list_routes()
    assert any(r.destination == "127.0.0.0" and r.netmask == "255.0.0.0" and r.route_type == "Loopback" for r in routes)
    assert {r.version for r in routes} >= {4}


class Counters:
    def __init__(self, rx, tx):
        self.bytes_recv, self.bytes_sent, self.packets_recv, self.packets_sent = rx, tx, rx // 100, tx // 100
        self.errin = self.errout = self.dropin = self.dropout = 0


def test_counter_reset_is_not_negative_traffic():
    assert counter_delta(Counters(5000, 100), Counters(300, 150))["bytes_recv"] == 300
    assert counter_delta(Counters(5000, 100), Counters(5300, 150))["bytes_sent"] == 50


def test_traffic_is_measured_and_stored(repos, monkeypatch):
    values = iter([{"eth": Counters(1000, 0), "idle": Counters(5, 5)}, {"eth": Counters(3000, 500), "idle": Counters(5, 5)}])
    clock = iter([100.0, 102.0, 104.0, 104.0])
    monkeypatch.setattr("app.network.traffic_monitor.psutil.net_io_counters", lambda pernic: next(values))
    monkeypatch.setattr("app.network.traffic_monitor.time.monotonic", lambda: next(clock, 110.0))
    bus, published = EventBus(), []
    bus.subscribe(Topic.TRAFFIC, published.append)
    monitor = TrafficMonitor(repos.traffic, bus, store_every_s=1000)
    monitor.sample()
    sample = monitor.sample()["eth"]
    assert (sample.rx_bps, sample.tx_bps) == (1000, 250) and len(published) == 1
    monitor.flush()
    totals = repos.traffic.totals(0, 9e12)
    assert [(t["interface"], t["bytes_received"], t["bytes_sent"]) for t in totals] == [("eth", 2000, 500)]


def test_native_commands_are_allow_listed_and_validated():
    with pytest.raises(ValidationError):
        native_commands.build_arguments("format c:")
    with pytest.raises(ValidationError):
        native_commands.build_arguments("tracert", "8.8.8.8 & calc")
    arguments = native_commands.build_arguments("tracert", "8.8.8.8", ("-d",))
    assert arguments[0].lower().endswith("tracert.exe") and arguments[1:] == ["-d", "8.8.8.8"]


@pytest.mark.integration
def test_native_command_runs_and_can_be_cancelled():
    assert "127.0.0.1" in native_commands.run_native("route print")
    token = CancellationToken()
    with pytest.raises(CancelledError):
        native_commands.run_native("ping", "127.0.0.1", ("-n", "100"), on_line=lambda line: "=" in line and token.cancel(), token=token)
