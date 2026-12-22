"""Offline MAC vendor lookup and cautious device classification."""

from __future__ import annotations

import gzip
import logging
import re
from functools import lru_cache

from app.core.paths import resource

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _database() -> dict[str, str]:
    path = resource("data", "oui.tsv.gz")
    try:
        text = gzip.decompress(path.read_bytes()).decode("utf-8")
    except OSError:
        log.warning("Vendor database %s is missing; vendor names are unavailable", path)
        return {}
    return dict(line.split("\t", 1) for line in text.splitlines() if "\t" in line)


def lookup_vendor(mac: str) -> str:
    digits = re.sub(r"[^0-9A-Fa-f]", "", mac).upper()
    if len(digits) != 12:
        return ""
    if int(digits[:2], 16) & 0x02:
        return "Locally administered (randomized or virtual)"
    database = _database()
    return next((database[digits[:n]] for n in (9, 7, 6) if digits[:n] in database), "")


_VENDOR_TYPES = (
    (("synology", "qnap", "asustor"), "NAS"),
    (("hikvision", "dahua", "axis communications", "reolink", "amcrest"), "IP Camera"),
    (("brother", "canon", "epson", "lexmark", "kyocera", "xerox", "ricoh", "konica"), "Printer"),
    (("espressif", "tuya", "shelly", "sonos", "philips lighting", "nest labs", "ecobee"), "IoT Device"),
    (("ubiquiti", "ruckus", "aruba"), "Access Point"),
    (("mikrotik", "routerboard"), "Router"),
)


def classify(is_gateway: bool, vendor: str, hostname: str, open_ports: set[int]) -> str:
    """Best guess from observed facts; ``Unknown`` when nothing is conclusive."""
    if is_gateway:
        return "Router"
    if open_ports & {9100, 515, 631}:
        return "Printer"
    if 554 in open_ports:
        return "IP Camera"
    name = vendor.lower()
    for keywords, kind in _VENDOR_TYPES:
        if any(word in name for word in keywords):
            return kind
    host = hostname.lower()
    if "laptop" in host or "notebook" in host:
        return "Laptop"
    if open_ports & {3389, 445, 139} or host.startswith("desktop-"):
        return "Workstation"
    if 22 in open_ports and open_ports & {80, 443}:
        return "Server"
    return "Unknown"
