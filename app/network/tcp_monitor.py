"""TCP reachability checks."""

from __future__ import annotations

import ctypes
import errno
import socket
import struct
import time
from ctypes import wintypes
from enum import Enum

from app.network.icmp_monitor import Outcome, ProbeResult, resolve


class PortStatus(str, Enum):
    OPEN = "Open"
    CLOSED = "Closed"
    FILTERED = "Filtered / timeout"
    UNREACHABLE = "Unreachable"
    UNKNOWN = "Unknown"


_UNREACHABLE = {errno.ENETUNREACH, errno.EHOSTUNREACH, 10051, 10065}


_SIO_TCP_INITIAL_RTO = 0x98000011
_NO_SYN_RETRANSMISSIONS = 0xFE
_ws2 = ctypes.WinDLL("ws2_32", use_last_error=True)
_ws2.WSAIoctl.argtypes = [ctypes.c_size_t, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, ctypes.c_void_p]


def _report_refusals_immediately(sock: socket.socket, timeout_ms: int) -> None:
    """By default Windows retries a refused connection for two seconds, which makes closed ports look
    filtered. Without SYN retransmission the refusal is reported at once; callers repeat on timeout."""
    parameters = struct.pack("<HBx", min(max(timeout_ms, 300), 60_000), _NO_SYN_RETRANSMISSIONS)
    returned = wintypes.DWORD()
    _ws2.WSAIoctl(sock.fileno(), _SIO_TCP_INITIAL_RTO, parameters, 4, None, 0, ctypes.byref(returned), None, None)
    # On failure the socket keeps the system defaults, which are slower but still correct.


def tcp_connect(address: str, port: int, timeout_ms: int) -> tuple[PortStatus, float, str, socket.socket | None]:
    """Full TCP connect. The caller owns the returned socket when the status is OPEN."""
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(timeout_ms / 1000)
    _report_refusals_immediately(sock, timeout_ms)
    begin = time.perf_counter()
    try:
        sock.connect((address, port))
        return PortStatus.OPEN, (time.perf_counter() - begin) * 1000, "", sock
    except TimeoutError:
        status, text = PortStatus.FILTERED, "No answer before the timeout"
    except ConnectionRefusedError:
        status, text = PortStatus.CLOSED, "Connection refused"
    except OSError as exc:
        code = getattr(exc, "winerror", None) or exc.errno
        status = PortStatus.UNREACHABLE if code in _UNREACHABLE else PortStatus.UNKNOWN
        text = exc.strerror or str(exc)
    elapsed = (time.perf_counter() - begin) * 1000
    sock.close()
    return status, elapsed, text, None


def tcp_probe(host: str, port: int, timeout_ms: int) -> ProbeResult:
    """Service probe for monitoring: only an accepted connection counts as online."""
    now = time.time()
    try:
        address = resolve(host)
    except OSError as exc:
        return ProbeResult(now, host, Outcome.NAME_ERROR, message=f"Name resolution failed: {exc.strerror or exc}")
    now = time.time()
    status, elapsed, text, sock = tcp_connect(address, port, timeout_ms)
    if sock is not None:
        sock.close()
        return ProbeResult(now, address, Outcome.REPLY, round(elapsed, 2), address)
    outcome = {PortStatus.FILTERED: Outcome.TIMEOUT, PortStatus.UNKNOWN: Outcome.LOCAL_ERROR}.get(status, Outcome.UNREACHABLE)
    return ProbeResult(now, address, outcome, message=f"TCP port {port}: {text}")
