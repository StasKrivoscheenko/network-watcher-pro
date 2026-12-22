"""TCP service availability checks for authorized targets (full connects only)."""

from __future__ import annotations

import socket
import ssl
import struct
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from app.core.tasks import CancellationToken
from app.network.tcp_monitor import PortStatus, tcp_connect

COMMON_PORTS = {21: "FTP", 22: "SSH", 23: "Telnet", 25: "SMTP", 53: "DNS", 80: "HTTP", 110: "POP3", 123: "NTP",
                143: "IMAP", 443: "HTTPS", 445: "SMB", 3306: "MySQL", 3389: "RDP", 5432: "PostgreSQL",
                5900: "VNC", 8080: "HTTP alternative"}
_GREETING = {21, 22, 25, 110, 143, 587, 3306, 5900}
_TLS = {443, 465, 993, 995, 8443}
_HTTP = {80, 8000, 8008, 8080, 8888}


@dataclass(frozen=True)
class PortResult:
    ip: str
    port: int
    protocol: str
    status: PortStatus
    service: str
    response_ms: float | None
    detail: str  # service information, or the reason for the status


def service_name(port: int) -> str:
    if port in COMMON_PORTS:
        return COMMON_PORTS[port]
    try:
        return socket.getservbyport(port, "tcp")
    except OSError:
        return ""


def _printable(raw: bytes) -> str:
    text = raw.decode("latin-1").split("\r\n")[0].split("\n")[0]
    return "".join(c if c.isprintable() else "." for c in text).strip()[:120]


def _identify(sock: socket.socket, ip: str, port: int) -> str:
    """Read what a service volunteers, or send one standard harmless request. No credentials are sent."""
    sock.settimeout(1.5)
    try:
        if port in _TLS:
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE  # identification only; nothing is sent over this channel
            with context.wrap_socket(sock) as tls:
                return f"{tls.version()}, {tls.cipher()[0]}"
        if port in _HTTP:
            sock.sendall(f"HEAD / HTTP/1.0\r\nHost: {ip}\r\n\r\n".encode())
            raw = sock.recv(2048)
            server = next((line for line in raw.split(b"\r\n") if line.lower().startswith(b"server:")), b"")
            return ", ".join(filter(None, (_printable(raw), _printable(server))))
        if port in _GREETING:
            raw = sock.recv(256)
            if port == 3306 and len(raw) > 6 and raw[4] == 10:
                return f"MySQL protocol 10, version {_printable(raw[5:].split(bytes(1))[0])}"
            return _printable(raw)
    except (OSError, ValueError) as exc:
        return f"Connected; service gave no identification ({type(exc).__name__})"
    return ""


def _check_ntp(ip: str, timeout_ms: int) -> PortResult:
    """NTP uses UDP, so a TCP connect would say nothing about it. Send one client request instead."""
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    begin = time.perf_counter()
    with socket.socket(family, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout_ms / 1000)
        try:
            sock.connect((ip, 123))
            sock.send(b"\x23" + bytes(47))
            data = sock.recv(512)
            elapsed = round((time.perf_counter() - begin) * 1000, 2)
            if len(data) >= 48 and data[0] & 7 == 4:
                seconds = struct.unpack("!I", data[40:44])[0] - 2_208_988_800
                offset = seconds - time.time()
                return PortResult(ip, 123, "UDP", PortStatus.OPEN, "NTP", elapsed,
                                  f"Stratum {data[1]}, clock differs by about {offset:+.0f} s")
            return PortResult(ip, 123, "UDP", PortStatus.UNKNOWN, "NTP", elapsed, "Unexpected reply")
        except TimeoutError:
            return PortResult(ip, 123, "UDP", PortStatus.FILTERED, "NTP", None, "No NTP reply (closed, filtered or not NTP)")
        except ConnectionResetError:
            return PortResult(ip, 123, "UDP", PortStatus.CLOSED, "NTP", None, "ICMP port unreachable")
        except OSError as exc:
            return PortResult(ip, 123, "UDP", PortStatus.UNKNOWN, "NTP", None, exc.strerror or str(exc))


def check_port(ip: str, port: int, timeout_ms: int = 1500, identify: bool = True) -> PortResult:
    if port == 123:
        return _check_ntp(ip, timeout_ms)
    status, elapsed, text, sock = tcp_connect(ip, port, timeout_ms)
    if status is PortStatus.FILTERED:  # one lost packet must not be reported as a filter
        status, elapsed, text, sock = tcp_connect(ip, port, timeout_ms)
    if sock is not None:
        with sock:
            text = _identify(sock, ip, port) if identify else ""
    timed = status in (PortStatus.OPEN, PortStatus.CLOSED)
    return PortResult(ip, port, "TCP", status, service_name(port), round(elapsed, 2) if timed else None, text)


def scan_ports(hosts: list[str], ports: list[int], timeout_ms: int = 1500, concurrency: int = 16,
               identify: bool = True, on_result: Callable[[PortResult], None] | None = None,
               on_progress: Callable[[int, int], None] | None = None,
               token: CancellationToken | None = None) -> list[PortResult]:
    """Check every host/port pair. Hosts must be IP addresses inside the authorized scope."""
    token = token or CancellationToken()
    total = len(hosts) * len(ports)
    results: list[PortResult] = []

    def task(ip: str, port: int) -> PortResult | None:
        return None if token.cancelled else check_port(ip, port, timeout_ms, identify)

    with ThreadPoolExecutor(max_workers=max(1, min(64, concurrency)), thread_name_prefix="ports") as pool:
        futures = [pool.submit(task, ip, port) for port in ports for ip in hosts]
        for count, future in enumerate(as_completed(futures), start=1):
            item = future.result()
            if item is not None:
                results.append(item)
                if on_result is not None:
                    on_result(item)
            if on_progress is not None:
                on_progress(count, total)
    order = {ip: n for n, ip in enumerate(hosts)}
    return sorted(results, key=lambda r: (order[r.ip], r.port))


def compare_scans(old: list[dict], new: list[dict]) -> list[dict]:
    """Differences between two stored scans, including ports present in only one of them."""
    before = {(r["ip"], r["port"]): r["status"] for r in old}
    after = {(r["ip"], r["port"]): r["status"] for r in new}
    changes = []
    for key in sorted(before.keys() | after.keys()):
        a, b = before.get(key, "Not checked"), after.get(key, "Not checked")
        if a != b:
            changes.append({"ip": key[0], "port": key[1], "service": service_name(key[1]), "before": a, "after": b})
    return changes
