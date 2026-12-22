import socket
import threading
import time

import pytest

from app.core.tasks import CancellationToken
from app.network import port_checker
from app.network.icmp_monitor import Outcome
from app.network.port_checker import PortResult, check_port, compare_scans, scan_ports
from app.network.tcp_monitor import PortStatus, tcp_connect, tcp_probe


@pytest.fixture
def listener():
    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            with client:
                client.sendall(b"SSH-2.0-Mock\r\n")

    threading.Thread(target=serve, daemon=True).start()
    yield server.getsockname()[1]
    server.close()


@pytest.fixture
def closed_port():
    with socket.create_server(("127.0.0.1", 0)) as s:
        return s.getsockname()[1]


def test_open_port_and_banner(listener, monkeypatch):
    monkeypatch.setattr(port_checker, "_GREETING", {listener})
    result = check_port("127.0.0.1", listener)
    assert result.status is PortStatus.OPEN and result.detail == "SSH-2.0-Mock" and result.response_ms is not None


def test_closed_port_is_reported_quickly_and_not_as_filtered(closed_port):
    begin = time.perf_counter()
    assert check_port("127.0.0.1", closed_port, 1000).status is PortStatus.CLOSED
    assert time.perf_counter() - begin < 0.9


def test_error_classification(monkeypatch):
    def failing(error):
        class Fake(socket.socket):
            def connect(self, _address):
                raise error
        monkeypatch.setattr("app.network.tcp_monitor.socket.socket", Fake)
        return tcp_connect("192.0.2.1", 80, 100)[0]
    assert failing(TimeoutError()) is PortStatus.FILTERED
    assert failing(OSError(10065, "no route")) is PortStatus.UNREACHABLE
    assert failing(OSError(10013, "denied")) is PortStatus.UNKNOWN


def test_monitoring_probe(listener, closed_port):
    assert tcp_probe("127.0.0.1", listener, 1000).ok
    refused = tcp_probe("127.0.0.1", closed_port, 1000)
    assert refused.is_online is False and refused.outcome is Outcome.UNREACHABLE


def test_ntp_is_checked_over_udp(monkeypatch):
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))
    port = server.getsockname()[1]
    real = socket.socket

    class Redirect(real):
        def connect(self, address):
            super().connect((address[0], port))

    def answer():
        _data, peer = server.recvfrom(100)
        server.sendto(b"\x24\x02" + bytes(38) + int(time.time() + 2_208_988_800).to_bytes(4, "big") + bytes(4), peer)

    threading.Thread(target=answer, daemon=True).start()
    monkeypatch.setattr(port_checker.socket, "socket", Redirect)
    result = check_port("127.0.0.1", 123)
    server.close()
    assert result.status is PortStatus.OPEN and result.protocol == "UDP" and "Stratum 2" in result.detail


def test_scan_order_progress_and_bounded_concurrency(monkeypatch):
    lock, running, peak, progress = threading.Lock(), 0, 0, []

    def fake(ip, port, _timeout, _identify):
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.005)
        with lock:
            running -= 1
        return PortResult(ip, port, "TCP", PortStatus.CLOSED, "", 1.0, "")

    monkeypatch.setattr(port_checker, "check_port", fake)
    results = scan_ports(["10.0.0.2", "10.0.0.1"], list(range(1, 31)), concurrency=4, on_progress=lambda d, t: progress.append((d, t)))
    assert peak <= 4 and len(results) == 60 and progress[-1] == (60, 60)
    assert [(r.ip, r.port) for r in results[:2]] == [("10.0.0.2", 1), ("10.0.0.2", 2)]


def test_scan_cancellation(monkeypatch):
    token = CancellationToken()
    monkeypatch.setattr(port_checker, "check_port", lambda ip, port, *_: (time.sleep(0.002), PortResult(ip, port, "TCP", PortStatus.OPEN, "", 1, ""))[1])
    results = scan_ports(["10.0.0.1"], list(range(1, 501)), concurrency=2, token=token, on_result=lambda _r: token.cancel())
    assert 0 < len(results) < 20


def test_compare_scans():
    old = [{"ip": "a", "port": 22, "status": "Open"}, {"ip": "a", "port": 80, "status": "Open"}]
    new = [{"ip": "a", "port": 22, "status": "Closed"}, {"ip": "a", "port": 80, "status": "Open"}, {"ip": "a", "port": 443, "status": "Open"}]
    assert [(c["port"], c["before"], c["after"]) for c in compare_scans(old, new)] == [(22, "Open", "Closed"), (443, "Not checked", "Open")]
