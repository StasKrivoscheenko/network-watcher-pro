"""ICMP echo probes with explicit outcomes, plus a parser for the native ``ping`` fallback."""

from __future__ import annotations

import re
import socket
import time
from dataclasses import dataclass
from enum import Enum

from app.core.validation import is_ip
from app.network import winapi

# Windows ends ICMP waits on a 500 ms timer tick, up to one tick early. Waiting one tick longer and
# applying the requested limit to the measured time prevents slow replies being counted as lost.
_TIMER_SLACK_MS = 500


class Outcome(str, Enum):
    REPLY = "reply"
    TIMEOUT = "timeout"
    UNREACHABLE = "unreachable"
    TTL_EXPIRED = "ttl_expired"
    NAME_ERROR = "name_error"  # the host name could not be resolved
    LOCAL_ERROR = "local_error"  # this computer could not send the request


@dataclass(frozen=True)
class ProbeResult:
    timestamp: float
    address: str
    outcome: Outcome
    rtt_ms: float | None = None
    responder: str = ""
    ttl: int | None = None
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.outcome is Outcome.REPLY

    @property
    def is_online(self) -> bool | None:
        """None when a local problem prevented the measurement."""
        if self.outcome in (Outcome.LOCAL_ERROR, Outcome.NAME_ERROR):
            return None
        return self.ok


def resolve(host: str, family: int = 0) -> str:
    """Resolve to one address, preferring IPv4 when ``family`` is 0. Raises ``socket.gaierror``."""
    if is_ip(host):
        if family and (family == socket.AF_INET6) != (":" in host):
            raise socket.gaierror(socket.EAI_NONAME, "The address does not belong to the selected IP version")
        return host
    infos = socket.getaddrinfo(host, None, family, socket.SOCK_STREAM)
    infos.sort(key=lambda info: info[0] != socket.AF_INET)
    return infos[0][4][0]


def ping_once(host: str, timeout_ms: int = 1000, payload_size: int = 32, ttl: int = 128, family: int = 0) -> ProbeResult:
    """Send one echo request. Never raises for network conditions."""
    now = time.time()
    try:
        address = resolve(host, family)
    except OSError as exc:
        return ProbeResult(now, host, Outcome.NAME_ERROR, message=f"Name resolution failed: {exc.strerror or exc}")
    now = time.time()
    begin = time.perf_counter()
    reply = winapi.icmp_echo(address, timeout_ms + _TIMER_SLACK_MS, payload_size, ttl)
    elapsed = (time.perf_counter() - begin) * 1000
    # Windows reports whole milliseconds. The wall-clock measurement adds the missing fraction;
    # it is only used when it agrees with the kernel value, i.e. the thread was not descheduled.
    rtt = round(elapsed, 2) if reply.rtt_ms <= elapsed < reply.rtt_ms + 1.5 else float(reply.rtt_ms)
    if reply.status in (0, winapi.IP_TTL_EXPIRED_TRANSIT) and rtt > timeout_ms:
        return ProbeResult(now, address, Outcome.TIMEOUT, message=f"Reply after {rtt:.0f} ms, beyond the timeout")
    text = winapi.error_text(reply.status) if reply.status else ""
    if reply.status == 0:
        return ProbeResult(now, address, Outcome.REPLY, rtt, reply.responder, reply.ttl)
    if reply.status in (winapi.IP_TTL_EXPIRED_TRANSIT, winapi.IP_TTL_EXPIRED_REASSEM):
        return ProbeResult(now, address, Outcome.TTL_EXPIRED, rtt, reply.responder, message=text)
    if reply.status == winapi.IP_REQ_TIMED_OUT:
        return ProbeResult(now, address, Outcome.TIMEOUT, message=text)
    if reply.status in winapi.UNREACHABLE_CODES:
        return ProbeResult(now, address, Outcome.UNREACHABLE, responder=reply.responder, message=text)
    return ProbeResult(now, address, Outcome.LOCAL_ERROR, message=text)


@dataclass(frozen=True)
class NativePingSummary:
    replies_ms: list[float]
    sent: int
    received: int

    @property
    def loss_pct(self) -> float | None:
        return 100.0 * (self.sent - self.received) / self.sent if self.sent else None


# "time=14ms TTL=55", "time<1ms", "час=14мс TTL=55": match structure, not words.
_REPLY = re.compile(r"[=<]\s*(\d+)\s*[^\W\d_]{1,3}(?:\s+TTL=\d+)?\s*$", re.IGNORECASE)
_COUNTS = re.compile(r"=\s*(\d+)\s*,[^=]*=\s*(\d+)\s*,[^=]*=\s*(\d+)")


def parse_native_ping(output: str) -> NativePingSummary:
    """Parse ``ping.exe`` output in any Windows display language."""
    replies: list[float] = []
    sent = received = 0
    for line in output.splitlines():
        counts = _COUNTS.search(line)
        if counts and int(counts[1]) == int(counts[2]) + int(counts[3]):
            sent, received = int(counts[1]), int(counts[2])
        elif ":" in line and line.count("=") <= 3 and "," not in line and (match := _REPLY.search(line)):
            replies.append(float(match[1]))
    return NativePingSummary(replies, sent, received)
