"""ARP resolution through Windows, and an optional Scapy sweep when Npcap is installed."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass

from app.core.dependency_manager import has
from app.network import winapi


@dataclass(frozen=True)
class ArpAnswer:
    mac: str
    confirmed: bool  # False: the entry may be a leftover from the ARP cache


def resolve_arp(address: str) -> ArpAnswer | None:
    """Resolve an on-link IPv4 address. Blocks for up to about three seconds when nobody answers."""
    mac = winapi.send_arp(address)
    if mac is None:
        return None
    state = next((n.state for n in winapi.get_neighbors() if n.address == address), None)
    return ArpAnswer(mac, state == 5)


def neighbor_macs() -> dict[str, str]:
    return {n.address: n.mac for n in winapi.get_neighbors() if n.state >= 2 and len(n.mac) == 17 and n.mac != "00:00:00:00:00:00"}


def scapy_sweep(network: ipaddress.IPv4Network, interface_name: str, timeout_s: float = 2.0) -> dict[str, str]:
    """Broadcast ARP sweep at a conservative rate. Raises ``RuntimeError`` when unavailable."""
    if not has("scapy"):
        raise RuntimeError("The Scapy sweep needs the 'scapy' package and the Npcap driver. "
                           "ICMP, Windows ARP and TCP discovery work without them.")
    from scapy.all import ARP, Ether, conf, srp  # heavy import, only when requested

    interface = next((i for i in conf.ifaces.values() if i.name == interface_name), None)
    if interface is None:
        raise RuntimeError(f"Npcap does not expose the interface '{interface_name}'.")
    answered, _ = srp(Ether(dst="ff:ff:ff:ff:ff:ff") / ARP(pdst=str(network)), iface=interface,
                      timeout=timeout_s, inter=0.005, verbose=False)
    return {reply.psrc: reply.hwsrc.upper() for _, reply in answered}
