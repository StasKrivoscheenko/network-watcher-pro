"""Local network discovery combining ICMP, ARP and TCP evidence."""

from __future__ import annotations

import ipaddress
import logging
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field

from app.core.tasks import CancellationToken
from app.core.validation import ScanRange
from app.network import arp_discovery
from app.network.icmp_monitor import ping_once
from app.network.subnet_detector import local_subnets
from app.network.tcp_monitor import PortStatus, tcp_connect
from app.network.traceroute_engine import reverse_name
from app.network.vendor_lookup import classify, lookup_vendor

log = logging.getLogger(__name__)
DISCOVERY_PORTS = (443, 80, 445, 22, 3389, 9100, 554)

# name -> (concurrency factor, delay between new hosts in seconds)
SPEEDS = {"Gentle": (0.25, 0.05), "Normal": (1.0, 0.0), "Fast": (2.0, 0.0)}


@dataclass(frozen=True)
class DiscoveryOptions:
    timeout_ms: int = 800
    retries: int = 1
    concurrency: int = 32
    speed: str = "Normal"
    use_icmp: bool = True
    use_arp: bool = True
    use_tcp: bool = True
    use_scapy: bool = False
    resolve_names: bool = True


@dataclass
class DiscoveredHost:
    ip: str
    status: str  # Online | Unverified
    mac: str = ""
    hostname: str = ""
    vendor: str = ""
    device_type: str = "Unknown"
    response_ms: float | None = None
    methods: list[str] = field(default_factory=list)
    open_ports: list[int] = field(default_factory=list)
    seen_at: float = field(default_factory=time.time)
    first_seen: float | None = None


@dataclass
class DiscoveryResult:
    hosts: list[DiscoveredHost]
    scanned: int
    total: int
    cancelled: bool
    warnings: list[str]


class NetworkDiscovery:
    """Scans a range that the caller has already checked against the authorized scope."""

    def __init__(self, options: DiscoveryOptions) -> None:
        self.options = options
        subnets = local_subnets()
        self._subnets = subnets
        self._gateways = {s.gateway for s in subnets if s.gateway}
        self._own_ips = {s.local_ip for s in subnets}
        self._scapy: dict[str, str] = {}

    def run(self, scan: ScanRange, on_host: Callable[[DiscoveredHost], None] | None = None,
            on_progress: Callable[[int, int], None] | None = None,
            token: CancellationToken | None = None) -> DiscoveryResult:
        token = token or CancellationToken()
        warnings: list[str] = []
        if self.options.use_scapy:
            self._run_scapy(scan, warnings)
        factor, delay = SPEEDS[self.options.speed]
        workers = max(1, min(128, int(self.options.concurrency * factor)))
        total, done = scan.host_count, 0
        found: list[DiscoveredHost] = []
        failures = 0
        hosts = scan.hosts()
        exhausted = False
        pending: set[Future[DiscoveredHost | None]] = set()
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="discovery") as pool:
            while not (exhausted and not pending):
                while not exhausted and not token.cancelled and len(pending) < workers * 2:
                    address = next(hosts, None)
                    if address is None:
                        exhausted = True
                        break
                    pending.add(pool.submit(self.probe, str(address), token))
                    if delay and token.wait(delay):
                        break
                if token.cancelled:
                    exhausted = True
                    for future in pending:
                        future.cancel()
                if not pending:
                    continue
                finished, pending = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
                for future in finished:
                    if future.cancelled():
                        continue
                    done += 1
                    error = future.exception()
                    if error is not None:
                        failures += 1
                        log.error("Discovery probe failed", exc_info=error)
                        continue
                    host = future.result()
                    if host is not None:
                        found.append(host)
                        if on_host is not None:
                            on_host(host)
                if finished and on_progress is not None:
                    on_progress(done, total)
        if failures:
            warnings.append(f"{failures} addresses could not be checked because of a local error; see the log.")
        found.sort(key=lambda h: (":" in h.ip, ipaddress.ip_address(h.ip)))
        return DiscoveryResult(found, done, total, token.cancelled, warnings)

    def _run_scapy(self, scan: ScanRange, warnings: list[str]) -> None:
        try:
            for subnet in self._subnets:
                for net in scan.networks:
                    if net.version == 4 and net.subnet_of(subnet.network):
                        self._scapy |= arp_discovery.scapy_sweep(net, subnet.interface)
        except (RuntimeError, OSError) as exc:
            warnings.append(str(exc))

    def probe(self, ip: str, token: CancellationToken) -> DiscoveredHost | None:
        """Check one address; None means that no method received an answer."""
        o = self.options
        host = DiscoveredHost(ip, "Online")
        on_link = ":" not in ip and any(ipaddress.ip_address(ip) in s.network for s in self._subnets)
        if o.use_icmp:
            for _ in range(o.retries + 1):
                if token.cancelled:
                    return None
                result = ping_once(ip, o.timeout_ms)
                if result.ok:
                    host.methods.append("ICMP")
                    host.response_ms = result.rtt_ms
                    break
        unverified_mac = ""
        if ip in self._scapy:
            host.mac = self._scapy[ip]
            host.methods.append("ARP (Scapy)")
        elif o.use_arp and on_link and ip not in self._own_ips and not token.cancelled:
            answer = arp_discovery.resolve_arp(ip)
            if answer is not None:
                host.mac = answer.mac
                if answer.confirmed or host.methods:
                    host.methods.append("ARP")
                else:
                    unverified_mac = answer.mac
        # TCP is the last resort for silent hosts, and evidence for classification otherwise.
        if o.use_tcp and (host.methods or unverified_mac or not on_link or not o.use_arp):
            self._tcp(host, token)
        if not host.methods:
            if not unverified_mac:
                return None
            host.status = "Unverified"
            host.methods.append("ARP cache")
        if ip in self._own_ips:
            host.methods.append("This computer")
        if o.resolve_names and not token.cancelled:
            host.hostname = reverse_name(ip)
        host.vendor = lookup_vendor(host.mac)
        host.device_type = classify(ip in self._gateways, host.vendor, host.hostname, set(host.open_ports))
        host.seen_at = time.time()
        return host

    def _tcp(self, host: DiscoveredHost, token: CancellationToken) -> None:
        answered = False
        for port in DISCOVERY_PORTS:
            if token.cancelled:
                return
            status, elapsed, _text, sock = tcp_connect(host.ip, port, min(self.options.timeout_ms, 600))
            if sock is not None:
                sock.close()
                host.open_ports.append(port)
            if status in (PortStatus.OPEN, PortStatus.CLOSED):  # a refusal also proves presence
                answered = True
                if host.response_ms is None and status is PortStatus.OPEN:
                    host.response_ms = round(elapsed, 2)
        if answered:
            host.methods.append("TCP")
