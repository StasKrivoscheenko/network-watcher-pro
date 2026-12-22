"""Optional public IP lookup. Contacts the configured service only when the user enabled it."""

from __future__ import annotations

import ipaddress
import urllib.request

from app import __version__


def lookup_public_ip(url: str, timeout: float = 5.0) -> str:
    if not url.startswith("https://"):
        raise ValueError("The lookup service must use https://")
    request = urllib.request.Request(url, headers={"User-Agent": f"NetworkWatcherPro/{__version__}"})
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return str(ipaddress.ip_address(reply.read(100).decode("ascii", "replace").strip()))
