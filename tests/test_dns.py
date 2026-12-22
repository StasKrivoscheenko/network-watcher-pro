import socket
import threading

import dns.flags
import dns.message
import dns.rcode
import dns.rrset
import pytest

from app.core.validation import ValidationError
from app.network import dns_resolver
from app.network.dns_resolver import DnsResult, dns_query, propagation_verdict

ZONE = {("host.test.", "A"): ["192.0.2.10", "192.0.2.11"], ("host.test.", "AAAA"): ["2001:db8::1"], ("host.test.", "MX"): ["10 mail.test."],
        ("host.test.", "TXT"): ['"v=spf1 -all"'], ("host.test.", "NS"): ["ns.test."],
        ("host.test.", "SOA"): ["ns.test. admin.test. 1 2 3 4 5"], ("10.2.0.192.in-addr.arpa.", "PTR"): ["host.test."]}


@pytest.fixture
def server():
    """Authoritative mock server on the loopback interface."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                data, peer = sock.recvfrom(4096)
            except OSError:
                return
            query = dns.message.from_wire(data)
            q = query.question[0]
            name, kind = q.name.to_text(), dns.rdatatype.to_text(q.rdtype)
            reply = dns.message.make_response(query)
            if name == "silent.test.":
                continue
            if name == "broken.test.":
                reply.set_rcode(dns.rcode.SERVFAIL)
            elif name == "alias.test.":
                reply.answer.append(dns.rrset.from_text(name, 60, "IN", "CNAME", "host.test."))
                reply.answer.append(dns.rrset.from_text("host.test.", 30, "IN", "A", "192.0.2.10"))
            elif (name, kind) in ZONE:
                reply.answer.append(dns.rrset.from_text(name, 300, "IN", kind, *ZONE[name, kind]))
            elif not any(n == name for n, _ in ZONE):
                reply.set_rcode(dns.rcode.NXDOMAIN)
            sock.sendto(reply.to_wire(), peer)

    threading.Thread(target=serve, daemon=True).start()
    yield sock.getsockname()[1]
    sock.close()


def ask(port, name, kind="A", timeout=2000):
    return dns_query(name, kind, "127.0.0.1", timeout, port)


@pytest.mark.parametrize("kind,expected", [("A", "192.0.2.10"), ("AAAA", "2001:db8::1"), ("MX", "10 mail.test."), ("NS", "ns.test."), ("TXT", '"v=spf1 -all"')])
def test_record_types(server, kind, expected):
    result = ask(server, "host.test", kind)
    assert result.status == "OK" and expected in result.records and result.ttl == 300 and result.response_ms is not None


def test_soa_and_reverse_lookup(server):
    assert ask(server, "host.test", "SOA").status == "OK"
    assert ask(server, "192.0.2.10", "PTR").records == ["host.test."]


def test_alias_is_shown_with_its_target(server):
    result = ask(server, "alias.test")
    assert result.records == ["CNAME → host.test.", "192.0.2.10"] and result.ttl == 30


def test_failures_are_distinguished(server):
    assert ask(server, "missing.test").status == "NXDOMAIN"
    assert ask(server, "host.test", "CNAME").status == "No records"
    assert ask(server, "broken.test").status == "SERVFAIL"
    silent = ask(server, "silent.test", timeout=200)
    assert silent.status == "Timeout" and silent.response_ms is None and not silent.server_answered


def test_missing_system_dns_is_a_local_error(monkeypatch):
    monkeypatch.setattr(dns_resolver, "system_dns_servers", list)
    assert dns_query("host.test").status == "Error"


def test_invalid_input():
    for args in (("host.test", "ANY"), ("192.0.2.1", "A"), ("bad host", "A"), ("host.test", "A", "not-an-ip")):
        with pytest.raises(ValidationError):
            dns_query(*args)


def test_propagation_verdict():
    def r(status, *records):
        return DnsResult("x", "A", "s", status, list(records))
    assert "agree" in propagation_verdict([r("OK", "1", "2"), r("OK", "2", "1")])
    assert "different answers" in propagation_verdict([r("OK", "1"), r("OK", "2"), r("Timeout")])
    assert "No resolver answered" in propagation_verdict([r("Timeout")])
