"""Detection of directly connected IPv4 subnets."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass

from app.network.interface_manager import InterfaceInfo, list_interfaces


@dataclass(frozen=True)
class LocalSubnet:
    network: ipaddress.IPv4Network
    interface: str
    local_ip: str
    gateway: str | None
    is_virtual: bool


def local_subnets(interfaces: list[InterfaceInfo] | None = None) -> list[LocalSubnet]:
    """Subnets of connected interfaces, the one with the default gateway first."""
    result = []
    for item in list_interfaces() if interfaces is None else interfaces:
        if not item.is_up or item.is_loopback:
            continue
        for (ip, _prefix), network in zip(item.ipv4, item.ipv4_networks, strict=True):
            if network.is_link_local or network.prefixlen == 32:
                continue
            gateway = next((g for g in item.gateways if ":" not in g), None)
            result.append(LocalSubnet(network, item.name, ip, gateway, item.is_virtual))
    return result


def on_link(address: str, interfaces: list[InterfaceInfo] | None = None) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.version == 4 and any(ip in subnet.network for subnet in local_subnets(interfaces))
