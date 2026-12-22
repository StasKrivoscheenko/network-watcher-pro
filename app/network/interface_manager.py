"""Network interfaces of this computer."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass

from app.network import winapi

_TYPES = {6: "Ethernet", 24: "Loopback", 71: "Wi-Fi", 131: "Tunnel", 23: "PPP", 53: "Virtual", 243: "Mobile", 244: "Mobile"}
_VIRTUAL = ("virtual", "vmware", "hyper-v", "virtualbox", "tap-", "openvpn", "wireguard", "wintun")


@dataclass(frozen=True)
class InterfaceInfo:
    index: int
    name: str
    description: str
    mac: str
    interface_type: str
    is_up: bool
    speed_bps: int  # 0: not reported
    mtu: int
    ipv4: tuple[tuple[str, int], ...]
    ipv6: tuple[tuple[str, int], ...]
    gateways: tuple[str, ...]
    dns_servers: tuple[str, ...]
    metric: int

    @property
    def is_virtual(self) -> bool:
        return any(word in self.description.lower() for word in _VIRTUAL)

    @property
    def is_loopback(self) -> bool:
        return self.interface_type == "Loopback"

    @property
    def ipv4_networks(self) -> list[ipaddress.IPv4Network]:
        return [ipaddress.IPv4Network(f"{ip}/{prefix}", strict=False) for ip, prefix in self.ipv4]

    @property
    def netmasks(self) -> list[str]:
        return [str(net.netmask) for net in self.ipv4_networks]


def list_interfaces() -> list[InterfaceInfo]:
    """All adapters; those with a gateway first, then connected ones."""
    result = []
    for a in winapi.get_adapters():
        kind = _TYPES.get(a.if_type, f"Other ({a.if_type})")
        result.append(InterfaceInfo(
            a.index or a.ipv6_index, a.name, a.description, a.mac, kind, a.is_up, a.speed_bps, a.mtu,
            tuple(x for x in a.addresses if ":" not in x[0]), tuple(x for x in a.addresses if ":" in x[0]),
            tuple(a.gateways), tuple(a.dns_servers), a.ipv4_metric))
    return sorted(result, key=lambda i: (not (i.is_up and i.gateways), not i.is_up, i.is_loopback, i.metric, i.name))


def primary_interface(interfaces: list[InterfaceInfo] | None = None) -> InterfaceInfo | None:
    """The connected interface that owns the default gateway with the best metric."""
    for item in list_interfaces() if interfaces is None else interfaces:
        if item.is_up and item.gateways and not item.is_loopback:
            return item
    return None


def default_gateway() -> str | None:
    item = primary_interface()
    if item is None:
        return None
    return next((g for g in item.gateways if ":" not in g), item.gateways[0])


def system_dns_servers() -> list[str]:
    servers: list[str] = []
    for item in list_interfaces():
        if item.is_up:
            servers.extend(s for s in item.dns_servers if s not in servers)
    return servers
