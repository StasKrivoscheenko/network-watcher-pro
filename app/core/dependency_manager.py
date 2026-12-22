"""Reports which optional features and privileges are available, and why not."""

from __future__ import annotations

import ctypes
import importlib.util
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Capability:
    key: str
    name: str
    available: bool
    required: bool
    detail: str
    alternative: str = ""


def _module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def npcap_installed() -> bool:
    root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    return (root / "System32" / "Npcap" / "wpcap.dll").exists() or (root / "System32" / "wpcap.dll").exists()


def capabilities() -> list[Capability]:
    npcap, scapy = npcap_installed(), _module("scapy")
    snmp, ssh, admin = _module("pysnmp"), _module("paramiko"), is_admin()
    return [
        Capability("icmp", "ICMP echo (ping, traceroute)", True, True,
                   "Uses the Windows IP Helper API; no administrator rights needed."),
        Capability("arp", "ARP address resolution", True, True,
                   "Uses SendARP and the neighbour table; works on directly connected subnets."),
        Capability("npcap", "Npcap driver", npcap, False,
                   "Installed." if npcap else "Not installed. It is a kernel driver and is never installed for you; "
                   "get it from npcap.com if you want it.",
                   "Discovery uses ICMP, Windows ARP and TCP checks without it."),
        Capability("scapy", "Scapy layer-2 ARP sweep", scapy and npcap, False,
                   "Ready." if scapy and npcap else
                   ("Needs the Npcap driver." if scapy else "Python package 'scapy' is not installed."),
                   "Discovery uses Windows ARP without it."),
        Capability("snmp", "SNMP v2c / v3", snmp, False,
                   "Ready." if snmp else "Python package 'pysnmp' is not installed.",
                   "Monitor the device with ICMP or TCP checks instead."),
        Capability("ssh", "SSH diagnostics", ssh, False,
                   "Ready." if ssh else "Python package 'paramiko' is not installed.",
                   "Use the port scanner to check SSH availability."),
        Capability("admin", "Administrator rights", admin, False,
                   "Running elevated." if admin else "Not elevated. No feature of this application requires it."),
    ]


def has(key: str) -> bool:
    return any(c.key == key and c.available for c in capabilities())
