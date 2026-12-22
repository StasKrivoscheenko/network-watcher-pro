"""Read-only view of the Windows routing table."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass

from app.network import winapi

_PROTOCOLS = {1: "Other", 2: "Local", 3: "Static", 4: "ICMP", 5: "EGP", 8: "RIP", 13: "OSPF", 14: "BGP",
              10002: "Static (auto)", 10006: "Static", 10007: "Static (off-link)"}


@dataclass(frozen=True)
class Route:
    version: int
    destination: str
    prefix_length: int
    netmask: str
    gateway: str
    interface: str
    metric: int
    route_type: str
    protocol: str


def _route_type(net: ipaddress.IPv4Network | ipaddress.IPv6Network, on_link: bool) -> str:
    if net.prefixlen == 0:
        return "Default"
    if net.is_multicast:
        return "Multicast"
    if net.is_loopback:
        return "Loopback"
    if net.version == 4 and str(net.network_address) == "255.255.255.255":
        return "Broadcast"
    if net.prefixlen == net.max_prefixlen:
        return "Host"
    return "On-link" if on_link else "Network"


def list_routes() -> list[Route]:
    adapters = winapi.get_adapters()
    by_index = {a.index: a for a in adapters} | {a.ipv6_index: a for a in adapters if a.ipv6_index}
    routes = []
    for raw in winapi.get_routes():
        net = ipaddress.ip_network(f"{raw.destination.split('%')[0]}/{raw.prefix_length}", strict=False)
        adapter = by_index.get(raw.if_index)
        base = (adapter.ipv4_metric if net.version == 4 else adapter.ipv6_metric) if adapter else 0
        on_link = ipaddress.ip_address(raw.next_hop.split("%")[0]).is_unspecified
        routes.append(Route(net.version, str(net.network_address), net.prefixlen,
                            str(net.netmask) if net.version == 4 else f"/{net.prefixlen}",
                            "On-link" if on_link else raw.next_hop,
                            adapter.name if adapter else f"Interface {raw.if_index}", raw.metric + base,
                            _route_type(net, on_link), _PROTOCOLS.get(raw.protocol, f"Protocol {raw.protocol}")))
    return sorted(routes, key=lambda r: (r.version, ipaddress.ip_address(r.destination), r.prefix_length, r.metric))
