"""DNS queries with explicit resolvers and unambiguous failure reasons."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import dns.exception
import dns.flags
import dns.message
import dns.query
import dns.rcode
import dns.rdatatype
import dns.reversename

from app.core.validation import ValidationError, is_ip, validate_host
from app.network.interface_manager import system_dns_servers

RECORD_TYPES = ("A", "AAAA", "MX", "NS", "TXT", "CNAME", "SOA", "PTR")


@dataclass(frozen=True)
class DnsResult:
    query: str
    record_type: str
    server: str
    status: str  # OK | No records | NXDOMAIN | Timeout | SERVFAIL | ... | Error
    records: list[str] = field(default_factory=list)
    ttl: int | None = None
    response_ms: float | None = None
    error: str = ""
    timestamp: float = 0.0

    @property
    def server_answered(self) -> bool:
        """The server is working even when the requested record does not exist."""
        return self.status in ("OK", "No records", "NXDOMAIN")


def dns_query(name: str, record_type: str = "A", server: str | None = None, timeout_ms: int = 2000,
              port: int = 53) -> DnsResult:
    """Query one server directly (``None``: the first system server). Raises only for invalid input."""
    if record_type not in RECORD_TYPES:
        raise ValidationError(f"Unsupported record type {record_type}.")
    name = validate_host(name)
    if record_type == "PTR" and is_ip(name):
        question = dns.reversename.from_address(name).to_text()
    elif is_ip(name):
        raise ValidationError("Use a PTR (reverse) lookup for an IP address.")
    else:
        question = name
    now = time.time()
    if server is None:
        servers = system_dns_servers()
        if not servers:
            return DnsResult(name, record_type, "system", "Error", error="No DNS server is configured on a connected interface",
                             timestamp=now)
        server = servers[0]
    if not is_ip(server):
        raise ValidationError(f"DNS server '{server}' must be an IP address.")
    message = dns.message.make_query(question, record_type, use_edns=0, payload=1232)
    begin = time.perf_counter()

    def result(status: str, records: list[str] | None = None, ttl: int | None = None, error: str = "",
               timed: bool = True) -> DnsResult:
        elapsed = round((time.perf_counter() - begin) * 1000, 2) if timed else None
        return DnsResult(name, record_type, server or "", status, records or [], ttl, elapsed, error, now)

    try:
        reply, _tcp = dns.query.udp_with_fallback(message, server, timeout=timeout_ms / 1000, port=port)
    except dns.exception.Timeout:
        return result("Timeout", error="The server did not answer in time", timed=False)
    except (OSError, dns.exception.DNSException) as exc:
        return result("Error", error=str(exc) or type(exc).__name__, timed=False)
    code = reply.rcode()
    if code != dns.rcode.NOERROR:
        text = dns.rcode.to_text(code)
        explanation = {"NXDOMAIN": "The name does not exist", "SERVFAIL": "The server failed to complete the lookup",
                       "REFUSED": "The server refused the query"}.get(text, f"Response code {text}")
        return result(text, error=explanation)
    wanted = dns.rdatatype.from_text(record_type)
    records: list[str] = []
    ttl = None
    for rrset in reply.answer:
        if rrset.rdtype == wanted:
            records.extend(item.to_text() for item in rrset)
            ttl = rrset.ttl if ttl is None else min(ttl, rrset.ttl)
        elif rrset.rdtype == dns.rdatatype.CNAME:
            records.extend(f"CNAME → {item.to_text()}" for item in rrset)
    if ttl is None:
        return result("No records", records, error=f"The name exists but has no {record_type} record")
    return result("OK", records, ttl)


def propagation(name: str, record_type: str, servers: list[str], timeout_ms: int = 2000) -> list[DnsResult]:
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(servers))), thread_name_prefix="dns") as pool:
        return list(pool.map(lambda server: dns_query(name, record_type, server, timeout_ms), servers))


def propagation_verdict(results: list[DnsResult]) -> str:
    answered = [r for r in results if r.server_answered]
    if not answered:
        return "No resolver answered; propagation cannot be judged."
    groups = {(r.status, tuple(sorted(r.records))) for r in answered}
    skipped = len(results) - len(answered)
    note = f" {skipped} resolver(s) gave no usable answer." if skipped else ""
    if len(groups) == 1:
        return f"All {len(answered)} answering resolvers agree.{note}"
    return (f"Resolvers returned {len(groups)} different answers. This can mean propagation is in progress, but "
            f"load-balanced and location-aware domains also answer differently by design.{note}")
