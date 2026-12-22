"""Traceroute with ICMP echo requests of increasing TTL, and a ``tracert`` parser as fallback."""

from __future__ import annotations

import re
import socket
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from app.core.tasks import CancellationToken
from app.network.icmp_monitor import Outcome, ping_once, resolve


@dataclass
class Hop:
    number: int
    address: str = ""
    hostname: str = ""
    times_ms: list[float | None] = field(default_factory=list)
    status: str = "No response"  # Responding | Destination | Unreachable | No response | Error
    note: str = ""

    @property
    def loss_pct(self) -> float:
        return 100.0 * sum(t is None for t in self.times_ms) / len(self.times_ms) if self.times_ms else 100.0

    @property
    def avg_ms(self) -> float | None:
        values = [t for t in self.times_ms if t is not None]
        return sum(values) / len(values) if values else None


@dataclass
class TraceResult:
    target: str
    address: str
    hops: list[Hop]
    reached: bool
    conclusion: str


def reverse_name(address: str) -> str:
    try:
        name = socket.getnameinfo((address, 0), socket.NI_NAMEREQD)[0]
        return name if name != address else ""
    except OSError:
        return ""  # no PTR record: an expected condition, shown as an empty name


def describe(hops: list[Hop], reached: bool) -> str:
    silent = [h.number for h in hops if h.status == "No response"]
    if reached:
        text = f"Destination reached in {len(hops)} hops."
        if silent:
            text += (f" Hop(s) {', '.join(map(str, silent))} did not answer, but later hops did: those routers "
                     "forward traffic and only ignore or rate-limit diagnostic probes.")
        return text
    last = next((h for h in reversed(hops) if h.address), None)
    where = f"The last responding hop was {last.number} ({last.address})." if last else "No hop responded."
    return (f"Destination did not answer. {where} This does not prove that the route is broken: the destination or a "
            "firewall may drop ICMP. Check a TCP port of the destination to confirm.")


def traceroute(target: str, max_hops: int = 30, timeout_ms: int = 1000, probes: int = 3, family: int = 0,
               resolve_names: bool = True, on_hop: Callable[[Hop], None] | None = None,
               token: CancellationToken | None = None) -> TraceResult:
    """Trace the route. ``on_hop`` is called for each hop, and again when its name is known."""
    token = token or CancellationToken()
    address = resolve(target, family)
    hops: list[Hop] = []
    reached = False
    pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="trace")
    names = []

    def name_hop(hop: Hop) -> None:
        hop.hostname = reverse_name(hop.address)
        if hop.hostname and on_hop is not None and not token.cancelled:
            on_hop(hop)

    try:
        for number in range(1, max_hops + 1):
            hop = Hop(number)
            for result in pool.map(lambda _i, n=number: ping_once(address, timeout_ms, ttl=n), range(probes)):
                token.raise_if_cancelled()
                answered = result.outcome in (Outcome.REPLY, Outcome.TTL_EXPIRED)
                hop.times_ms.append(result.rtt_ms if answered else None)
                if answered:
                    hop.address = hop.address or result.responder
                    if result.ok:
                        hop.status, reached = "Destination", True
                    elif hop.status != "Destination":
                        hop.status = "Responding"
                elif result.outcome is Outcome.UNREACHABLE and hop.status == "No response":
                    hop.address, hop.status, hop.note = result.responder, "Unreachable", result.message
                elif result.outcome is Outcome.LOCAL_ERROR and hop.status == "No response":
                    hop.status, hop.note = "Error", result.message
            hops.append(hop)
            if on_hop is not None:
                on_hop(hop)
            if hop.address and resolve_names:
                names.append(pool.submit(name_hop, hop))
            if reached or hop.status in ("Unreachable", "Error"):
                break
        for future in names:
            while not future.done():
                if token.wait(0.05):
                    token.raise_if_cancelled()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return TraceResult(target, address, hops, reached, describe(hops, reached))


_HOP_LINE = re.compile(r"^\s*(\d{1,3})\s+((?:(?:<?\s*\d+\s+[^\W\d_]{1,3}|\*)\s+){1,10})(.*)$")
_PROBE = re.compile(r"\*|(<)?\s*(\d+)\s+[^\W\d_]{1,3}")
_ADDRESS = re.compile(r"\[?((?:\d{1,3}\.){3}\d{1,3}|[0-9A-Fa-f]*:[0-9A-Fa-f:]+(?:%\d+)?)\]?\s*$")


def parse_tracert(output: str) -> list[Hop]:
    """Parse ``tracert.exe`` output in any Windows display language."""
    hops = []
    for line in output.splitlines():
        match = _HOP_LINE.match(line)
        if not match:
            continue
        times = [None if m[0] == "*" else float(m[2]) for m in _PROBE.finditer(match[2])]
        rest = match[3].strip()
        address = _ADDRESS.search(rest)
        name = rest[:address.start()].strip() if address and "[" in rest else ""
        answered = any(t is not None for t in times)
        hops.append(Hop(int(match[1]), address[1] if address else "", name, times,
                        "Responding" if answered else "No response"))
    return hops
