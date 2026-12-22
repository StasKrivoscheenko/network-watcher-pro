import threading
import time

import pytest

from app.alerts.alert_engine import AlertEngine
from app.core.settings import SettingsManager
from app.core.tasks import CancellationToken
from app.core.validation import ValidationError, parse_ranges
from app.monitoring.metrics_collector import LiveMetrics
from app.monitoring.monitoring_engine import MonitoringEngine
from app.network import network_discovery as nd
from app.network.arp_discovery import ArpAnswer
from app.network.icmp_monitor import Outcome, ProbeResult
from app.network.network_discovery import DiscoveredHost, DiscoveryOptions, DiscoveryResult, NetworkDiscovery
from app.network.subnet_detector import LocalSubnet
from app.network.tcp_monitor import PortStatus
from app.network.vendor_lookup import classify, lookup_vendor
from app.services.device_service import DeviceService, MonitorConfig

SCAN = parse_ranges("10.9.0.0/29")


@pytest.fixture
def network(monkeypatch):
    """Simulated subnet: .1 answers ICMP, .2 only ARP, .3 only a TCP refusal behind stale ARP, .4 stale ARP only."""
    subnet = LocalSubnet(SCAN.networks[0], "eth", "10.9.0.6", "10.9.0.1", False)
    monkeypatch.setattr(nd, "local_subnets", lambda: [subnet])
    monkeypatch.setattr(nd, "ping_once", lambda ip, _t: ProbeResult(0, ip, Outcome.REPLY if ip == "10.9.0.1" else Outcome.TIMEOUT, 2.0 if ip == "10.9.0.1" else None))
    arp = {"10.9.0.1": ArpAnswer("08:55:31:00:00:01", True), "10.9.0.2": ArpAnswer("00:11:32:00:00:02", True),
           "10.9.0.3": ArpAnswer("00:50:56:00:00:03", False), "10.9.0.4": ArpAnswer("00:50:56:00:00:04", False)}
    monkeypatch.setattr(nd.arp_discovery, "resolve_arp", arp.get)
    monkeypatch.setattr(nd, "tcp_connect", lambda ip, port, _t: (PortStatus.CLOSED if ip == "10.9.0.3" else PortStatus.FILTERED, 1.0, "", None))
    monkeypatch.setattr(nd, "reverse_name", lambda ip: "")


def test_methods_are_combined_and_silence_is_not_offline(network):
    progress = []
    result = NetworkDiscovery(DiscoveryOptions(retries=0)).run(SCAN, on_progress=lambda d, t: progress.append((d, t)))
    hosts = {h.ip: h for h in result.hosts}
    assert list(hosts) == ["10.9.0.1", "10.9.0.2", "10.9.0.3", "10.9.0.4"]
    assert hosts["10.9.0.1"].device_type == "Router" and "ICMP" in hosts["10.9.0.1"].methods
    assert hosts["10.9.0.2"].status == "Online" and hosts["10.9.0.2"].vendor.startswith("Synology")
    assert hosts["10.9.0.3"].status == "Online" and hosts["10.9.0.3"].methods == ["TCP"]
    assert hosts["10.9.0.4"].status == "Unverified"
    assert (result.scanned, result.total, result.cancelled) == (6, 6, False) and progress[-1] == (6, 6)


def test_cancellation_stops_a_large_scan_quickly(monkeypatch):
    monkeypatch.setattr(nd, "local_subnets", list)
    monkeypatch.setattr(nd, "ping_once", lambda ip, _t: (time.sleep(0.01), ProbeResult(0, ip, Outcome.TIMEOUT))[1])
    token = CancellationToken()
    threading.Timer(0.15, token.cancel).start()
    begin = time.monotonic()
    result = NetworkDiscovery(DiscoveryOptions(use_tcp=False, concurrency=4)).run(parse_ranges("10.0.0.0/21"), token=token)
    assert result.cancelled and result.scanned < 500 and time.monotonic() - begin < 2


def test_missing_npcap_is_a_warning(network, monkeypatch):
    monkeypatch.setattr(nd.arp_discovery, "has", lambda _k: False)
    result = NetworkDiscovery(DiscoveryOptions(use_scapy=True, retries=0)).run(SCAN)
    assert "Npcap" in result.warnings[0] and result.hosts


def test_vendor_and_classification():
    assert "Synology" in lookup_vendor("00-11-32-AA-BB-CC")
    assert lookup_vendor("02:00:00:00:00:01").startswith("Locally administered")
    assert lookup_vendor("") == ""
    assert classify(True, "", "", set()) == "Router" and classify(False, "", "", {9100}) == "Printer"
    assert classify(False, "", "", set()) == "Unknown"


@pytest.fixture
def service(repos, bus):
    engine = MonitoringEngine(repos, bus)
    alerts = AlertEngine(repos, bus, lambda _i: LiveMetrics())
    return DeviceService(repos, bus, engine, alerts, SettingsManager(repos.settings))


def host(ip, mac="", **kw):
    return DiscoveredHost(ip, "Online", mac, methods=["ICMP"], **kw)


def merge(service, *hosts, cancelled=False):
    started = min((h.seen_at for h in hosts), default=time.time())
    return service.merge_discovery(SCAN, DiscoveryResult(list(hosts), 6, 6, cancelled, []), started)


def test_merge_new_updated_and_disappeared(service, repos):
    a, b = host("10.9.0.1", "08:55:31:00:00:01"), host("10.9.0.2")
    assert merge(service, a, b).new == 2
    assert repos.alerts.recent() == []  # the first scan is the baseline
    time.sleep(0.01)
    summary = merge(service, host("10.9.0.1", "08:55:31:00:00:01"), host("10.9.0.3"))
    assert (summary.new, summary.updated, summary.disappeared) == (1, 1, 1)
    assert sorted(a.alert_type for a in repos.alerts.recent()) == ["device_disappeared", "new_device"]
    time.sleep(0.01)
    assert merge(service, host("10.9.0.1"), host("10.9.0.3")).disappeared == 0  # reported once


def test_cancelled_scan_reports_nothing_missing(service):
    merge(service, host("10.9.0.1"), host("10.9.0.2"))
    assert merge(service, cancelled=True).disappeared == 0


def test_device_that_changed_its_address_is_followed(service, repos):
    merge(service, host("10.9.0.1", "08:55:31:00:00:01"))
    device = repos.devices.by_ip("10.9.0.1")
    service.monitor([device.id], True)
    merge(service, host("10.9.0.4", "08:55:31:00:00:01"))
    assert repos.devices.get(device.id).ip_address == "10.9.0.4"
    assert repos.targets.for_device(device.id).target_address == "10.9.0.4"


def test_inventory_editing(service, repos):
    device = service.add(ip_address="10.9.0.5", mac_address="00-11-32-aa-bb-cc", tags="a, b, a")
    assert device.vendor.startswith("Synology") and device.tags == "a, b"
    with pytest.raises(ValidationError):
        service.add(ip_address="10.9.0.5")
    with pytest.raises(ValidationError):
        service.add(ip_address="not valid!")
    service.monitor([device.id], True, MonitorConfig("tcp", 443, 5))
    service.edit(device.id, hostname="nas", ip_address="10.9.0.4")
    target = repos.targets.for_device(device.id)
    assert (target.name, target.target_address, target.port) == ("nas", "10.9.0.4", 443)
    service.monitor([device.id], False)
    assert not repos.targets.for_device(device.id).is_enabled
    service.delete([device.id])
    assert repos.devices.all() == [] and repos.targets.all() == []


def test_monitor_config_validation():
    for bad in (MonitorConfig("tcp"), MonitorConfig(interval_s=0.1), MonitorConfig(timeout_s=99), MonitorConfig("http")):
        with pytest.raises(ValidationError):
            bad.validate()
