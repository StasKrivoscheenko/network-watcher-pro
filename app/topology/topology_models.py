"""Topology graph elements."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

HOST_KEY = "host"


class LinkKind(str, Enum):
    DISCOVERED = "discovered"  # reported by a routing table or a neighbour protocol
    INFERRED = "inferred"  # deduced from IP addressing; the physical path is unknown
    MANUAL = "manual"  # entered by the user


@dataclass(frozen=True)
class TopologyNode:
    key: str
    label: str
    address: str
    device_type: str
    status: str  # Online | Degraded | Offline | Unknown | Not monitored
    group: str = ""
    device_id: int | None = None


@dataclass(frozen=True)
class TopologyEdge:
    source: str
    target: str
    kind: LinkKind
    label: str = ""
