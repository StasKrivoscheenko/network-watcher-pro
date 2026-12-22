"""Validation of user-supplied hosts, ranges, ports and file names, and scan scopes."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

_LABEL = re.compile(r"^(?!-)[A-Za-z0-9_-]{1,63}(?<!-)$")
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class ValidationError(ValueError):
    """User input was rejected; the message is suitable for display."""


class ScopeError(ValidationError):
    """A scan target is not in the authorized scope list."""

    def __init__(self, networks: list[IPNetwork]) -> None:
        self.networks = networks
        super().__init__("Not in the authorized scan scope: " + ", ".join(map(str, networks)))


def is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


def validate_host(text: str) -> str:
    """Return a clean IP address or host name, or raise ``ValidationError``."""
    host = text.strip().rstrip(".")
    if not host:
        raise ValidationError("Enter an address or host name.")
    if is_ip(host):
        return host
    if re.fullmatch(r"[\d.]+", host):
        raise ValidationError(f"'{host}' is not a valid IPv4 address.")
    try:
        ascii_host = host.encode("idna").decode("ascii") if not host.isascii() else host
    except UnicodeError as exc:
        raise ValidationError(f"'{host}' is not a valid host name.") from exc
    if len(ascii_host) > 253 or not all(_LABEL.match(part) for part in ascii_host.split(".")):
        raise ValidationError(f"'{host}' is not a valid host name.")
    return ascii_host


def safe_filename(text: str, default: str = "export") -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", text).strip(" ._")[:120]
    if not name or name.split(".")[0].upper() in _RESERVED:
        return default
    return name


def normalize_mac(text: str) -> str:
    digits = re.sub(r"[^0-9A-Fa-f]", "", text)
    if not digits:
        return ""
    if len(digits) != 12:
        raise ValidationError(f"'{text}' is not a valid MAC address.")
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2)).upper()


def parse_ports(text: str, limit: int = 4096) -> list[int]:
    """Parse ``22, 80, 8000-8010`` into a sorted list of unique ports."""
    ports: set[int] = set()
    for part in filter(None, re.split(r"[,\s]+", text.strip())):
        match = re.fullmatch(r"(\d{1,5})(?:-(\d{1,5}))?", part)
        if not match:
            raise ValidationError(f"'{part}' is not a port or port range.")
        low = int(match[1])
        high = int(match[2] or low)
        if not 1 <= low <= high <= 65535:
            raise ValidationError(f"'{part}' is outside 1-65535 or reversed.")
        ports.update(range(low, high + 1))
        if len(ports) > limit:
            raise ValidationError(f"Too many ports; the limit is {limit} per scan.")
    if not ports:
        raise ValidationError("Enter at least one port.")
    return sorted(ports)


@dataclass(frozen=True)
class ScanRange:
    """Validated, de-duplicated collection of networks to scan.

    ``exact`` holds the blocks that came from ``a-b`` ranges or single addresses. All their addresses
    are hosts, whereas a CIDR block excludes its network and broadcast address.
    """

    networks: tuple[IPNetwork, ...]
    exact: frozenset[IPNetwork] = frozenset()

    @property
    def host_count(self) -> int:
        return sum(net.num_addresses if net in self.exact else _usable(net) for net in self.networks)

    def hosts(self) -> Iterator[IPAddress]:
        for net in self.networks:
            yield from net if net in self.exact else net.hosts()

    def __contains__(self, address: object) -> bool:
        ip = ipaddress.ip_address(str(address))
        return any(ip.version == net.version and ip in net for net in self.networks)

    def __str__(self) -> str:
        return ", ".join(map(str, self.networks))


def _usable(net: IPNetwork) -> int:
    if net.version == 4:
        return net.num_addresses if net.prefixlen >= 31 else net.num_addresses - 2
    return net.num_addresses if net.prefixlen >= 127 else net.num_addresses - 1


def _collapse(networks: list[IPNetwork]) -> list[IPNetwork]:
    return [net for version in (4, 6) for net in ipaddress.collapse_addresses(n for n in networks if n.version == version)]


def parse_ranges(text: str, max_hosts: int = 4096) -> ScanRange:
    """Accept CIDR, single addresses and ``a-b`` ranges separated by commas or newlines."""
    networks: list[IPNetwork] = []
    exact: list[IPNetwork] = []
    for part in filter(None, (p.strip() for p in re.split(r"[,;\n]+", text))):
        try:
            if "-" in part:
                first_text, last_text = (p.strip() for p in part.split("-", 1))
                first = ipaddress.ip_address(first_text)
                if last_text.isdigit() and first.version == 4:  # 192.168.1.10-50
                    last_text = f"{first_text.rsplit('.', 1)[0]}.{last_text}"
                exact.extend(ipaddress.summarize_address_range(first, ipaddress.ip_address(last_text)))
            else:
                networks.append(ipaddress.ip_network(part, strict=False))
        except (ValueError, TypeError) as exc:
            raise ValidationError(f"'{part}' is not a valid address, range or CIDR block: {exc}") from exc
    if not networks and not exact:
        raise ValidationError("Enter at least one address, range or CIDR block.")
    blocks = _collapse(networks)
    whole = [n for n in _collapse(exact) if not any(n.version == b.version and n.subnet_of(b) and n != b for b in blocks)]
    blocks = [b for b in blocks if not any(b.version == n.version and b.subnet_of(n) for n in whole)]
    merged = sorted(blocks + whole, key=lambda n: (n.version, n.network_address))
    for net in merged:
        if net.is_multicast or net.is_unspecified and net.prefixlen > 0:
            raise ValidationError(f"{net} is not a scannable unicast range.")
    result = ScanRange(tuple(merged), frozenset(whole))
    if result.host_count > max_hosts:
        raise ValidationError(f"{result.host_count:,} addresses requested; the limit is {max_hosts:,}. "
                              "Use a smaller range or raise the limit in Settings.")
    return result


def check_scope(scan: ScanRange, authorized: Iterable[str]) -> None:
    """Raise ``ScopeError`` unless every network lies within an authorized one."""
    allowed = [ipaddress.ip_network(item, strict=False) for item in authorized]
    outside = [net for net in scan.networks
               if not net.is_loopback
               and not any(net.version == a.version and net.subnet_of(a) for a in allowed)]
    if outside:
        raise ScopeError(outside)
