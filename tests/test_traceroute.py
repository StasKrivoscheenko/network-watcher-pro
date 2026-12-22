import pytest

from app.core.tasks import CancellationToken, CancelledError
from app.network import traceroute_engine as te
from app.network.icmp_monitor import Outcome, ProbeResult

TRACERT = """
Tracing route to dns.google [8.8.8.8]
over a maximum of 30 hops:

  1    <1 ms    <1 ms     1 ms  192.168.1.1
  2     *        *        *     Request timed out.
  3    13 ms     *       12 ms  core.example.net [10.0.0.3]
  4    24 ms    23 ms    25 ms  2001:db8::8

Trace complete.
"""
LOCALIZED = "  1     1 мс    <1 мс    <1 мс  router.lan [192.168.1.1] \n  2     *        *        *     Перевищено інтервал очікування.\n"


def test_tracert_parsing():
    hops = te.parse_tracert(TRACERT)
    assert [h.number for h in hops] == [1, 2, 3, 4]
    assert hops[0].address == "192.168.1.1" and hops[0].times_ms == [1, 1, 1]
    assert hops[1].status == "No response" and hops[1].loss_pct == 100 and hops[1].address == ""
    assert (hops[2].hostname, hops[2].address, hops[2].times_ms) == ("core.example.net", "10.0.0.3", [13, None, 12])
    assert hops[3].address == "2001:db8::8"


def test_localized_tracert_parsing():
    hops = te.parse_tracert(LOCALIZED)
    assert (hops[0].hostname, hops[0].address) == ("router.lan", "192.168.1.1")
    assert hops[1].times_ms == [None] * 3


def fake_path(silent=(), length=4, reachable=True):
    def ping(address, _timeout, ttl):
        if ttl in silent:
            return ProbeResult(0, address, Outcome.TIMEOUT)
        if ttl >= length:
            return ProbeResult(0, address, Outcome.REPLY, 9.0, address) if reachable else ProbeResult(0, address, Outcome.TIMEOUT)
        return ProbeResult(0, address, Outcome.TTL_EXPIRED, float(ttl), f"10.0.0.{ttl}")
    return ping


def test_silent_hop_is_not_a_broken_route(monkeypatch):
    monkeypatch.setattr(te, "ping_once", fake_path(silent=(2,)))
    seen = []
    result = te.traceroute("192.0.2.9", resolve_names=False, on_hop=lambda h: seen.append(h.number))
    assert result.reached and seen == [1, 2, 3, 4]
    assert result.hops[1].status == "No response" and result.hops[-1].status == "Destination"
    assert "forward traffic" in result.conclusion


def test_unanswered_destination_is_explained_with_uncertainty(monkeypatch):
    monkeypatch.setattr(te, "ping_once", fake_path(reachable=False))
    result = te.traceroute("192.0.2.9", max_hops=6, resolve_names=False)
    assert not result.reached and len(result.hops) == 6
    assert "does not prove" in result.conclusion and "10.0.0.3" in result.conclusion


def test_cancellation(monkeypatch):
    token = CancellationToken()
    monkeypatch.setattr(te, "ping_once", fake_path(length=99))
    with pytest.raises(CancelledError):
        te.traceroute("192.0.2.9", resolve_names=False, token=token, on_hop=lambda h: h.number == 3 and token.cancel())


@pytest.mark.integration
def test_loopback_trace():
    result = te.traceroute("127.0.0.1", resolve_names=False)
    assert result.reached and len(result.hops) == 1
