import socket

import pytest

from app.monitoring.statistics import PingStats, abnormal_threshold, jitter, packet_loss
from app.network import icmp_monitor, winapi
from app.network.icmp_monitor import Outcome, parse_native_ping, ping_once

ENGLISH = """
Pinging 8.8.8.8 with 32 bytes of data:
Reply from 8.8.8.8: bytes=32 time=14ms TTL=119
Reply from 8.8.8.8: bytes=32 time<1ms TTL=119
Request timed out.
Reply from 192.168.1.5: Destination host unreachable.

Ping statistics for 8.8.8.8:
    Packets: Sent = 4, Received = 2, Lost = 2 (50% loss),
Approximate round trip times in milli-seconds:
    Minimum = 13ms, Maximum = 14ms, Average = 13ms
"""
UKRAINIAN = """
Обмін пакетами з 8.8.8.8 по 32 байтів даних:
Відповідь від 8.8.8.8: байтів=32 час=24мс TTL=119
Відповідь від 8.8.8.8: байтів=32 час<1мс TTL=119

Статистика Ping для 8.8.8.8:
    Пакетів: надіслано = 2, отримано = 2, втрачено = 0
    (0% втрат)
    Найменший = 1мс, найбільший = 24мс, середній = 12мс
"""
IPV6 = """
Reply from ::1: time<1ms
Reply from ::1: time=3ms
    Packets: Sent = 2, Received = 2, Lost = 0 (0% loss),
"""


@pytest.mark.parametrize("text,replies,sent,received", [
    (ENGLISH, [14, 1], 4, 2), (UKRAINIAN, [24, 1], 2, 2), (IPV6, [1, 3], 2, 2), ("", [], 0, 0)])
def test_native_ping_parsing(text, replies, sent, received):
    result = parse_native_ping(text)
    assert (result.replies_ms, result.sent, result.received) == (replies, sent, received)


def test_packet_loss_and_jitter():
    assert packet_loss(4, 3) == 25 and packet_loss(0, 0) is None
    assert jitter([10, 20, 15]) == 7.5
    assert jitter([10, None, 20]) == 10
    assert jitter([10]) is None and jitter([None, None]) is None


def test_ping_statistics():
    s = PingStats.from_samples([10.0, None, 20.0, 30.0])
    assert (s.sent, s.received, s.lost, s.loss_pct, s.min_ms, s.avg_ms, s.max_ms, s.jitter_ms) == (4, 3, 1, 25, 10, 20, 30, 10)
    empty = PingStats.from_samples([None, None])
    assert empty.loss_pct == 100 and empty.avg_ms is None


def test_abnormal_latency_threshold():
    assert abnormal_threshold([10] * 5) is None
    limit = abnormal_threshold([10, 11, 12] * 10 + [300])
    assert 30 < limit < 60


@pytest.mark.parametrize("status,outcome,online", [
    (0, Outcome.REPLY, True), (11010, Outcome.TIMEOUT, False), (11003, Outcome.UNREACHABLE, False),
    (11013, Outcome.TTL_EXPIRED, False), (1231, Outcome.LOCAL_ERROR, None), (5, Outcome.LOCAL_ERROR, None)])
def test_outcomes_separate_failure_from_local_errors(monkeypatch, status, outcome, online):
    monkeypatch.setattr(winapi, "icmp_echo", lambda *a: winapi.EchoResult(status, "10.0.0.1", 0, 64))
    result = ping_once("10.0.0.1")
    assert result.outcome is outcome and result.is_online is online


def test_reply_after_the_requested_timeout_counts_as_timeout(monkeypatch):
    monkeypatch.setattr(winapi, "icmp_echo", lambda *a: winapi.EchoResult(0, "10.0.0.1", 900, 64))
    assert ping_once("10.0.0.1", timeout_ms=500).outcome is Outcome.TIMEOUT


def test_unresolvable_name_is_unknown_not_offline(monkeypatch):
    def fail(*_a, **_k):
        raise socket.gaierror(11001, "not found")
    monkeypatch.setattr(icmp_monitor.socket, "getaddrinfo", fail)
    result = ping_once("no-such-host")
    assert result.outcome is Outcome.NAME_ERROR and result.is_online is None


@pytest.mark.integration
@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
def test_loopback(address):
    result = ping_once(address)
    assert result.ok and result.rtt_ms < 500
