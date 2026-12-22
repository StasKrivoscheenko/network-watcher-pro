"""Builds the topology from the inventory. Connections are never invented: each edge states its origin."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable

import networkx as nx

from app.core.validation import is_ip
from app.database.repositories import Repositories
from app.monitoring.metrics_collector import LiveMetrics
from app.network.subnet_detector import LocalSubnet, local_subnets
from app.topology.topology_models import HOST_KEY, LinkKind, TopologyEdge, TopologyNode


class TopologyEngine:
    def __init__(self, repos: Repositories, metrics: Callable[[int], LiveMetrics]) -> None:
        self._repos = repos
        self._metrics = metrics

    def build(self, subnets: list[LocalSubnet] | None = None) -> nx.Graph:
        """Graph with a ``node`` attribute per node and an ``edge`` attribute per edge."""
        subnets = local_subnets() if subnets is None else subnets
        own = {s.local_ip for s in subnets}
        targets = {t.device_id: t for t in self._repos.targets.by_role("device") if t.is_enabled}
        graph = nx.Graph()
        graph.add_node(HOST_KEY, node=TopologyNode(HOST_KEY, f"{socket.gethostname()} (this computer)",
                                                   subnets[0].local_ip if subnets else "", "Workstation", "Online"))
        keys: dict[str, str] = {}
        for d in self._repos.devices.all():
            if d.ip_address in own:
                keys[d.ip_address] = HOST_KEY
                continue
            target = targets.get(d.id)
            status = self._metrics(target.id).state.value if target else "Not monitored"
            key = f"device:{d.id}"
            keys[d.ip_address] = key
            graph.add_node(key, node=TopologyNode(key, d.label, d.ip_address, d.device_type, status, d.group_name, d.id))
        for subnet in subnets:
            gateway = keys.get(subnet.gateway or "")
            if gateway and gateway != HOST_KEY:
                self._edge(graph, TopologyEdge(HOST_KEY, gateway, LinkKind.DISCOVERED, "default gateway (routing table)"))
            for address, key in keys.items():
                if key in (HOST_KEY, gateway) or not is_ip(address) or ipaddress.ip_address(address) not in subnet.network:
                    continue
                if gateway:
                    self._edge(graph, TopologyEdge(key, gateway, LinkKind.INFERRED, f"same subnet {subnet.network}"))
                else:
                    self._edge(graph, TopologyEdge(key, HOST_KEY, LinkKind.INFERRED, f"same subnet {subnet.network}"))
        for link in self._repos.topology.links():
            if link.source in graph and link.target in graph:
                edge = TopologyEdge(link.source, link.target, LinkKind(link.kind), link.label)
                # A known link replaces what was only inferred for the same device.
                for node in (link.source, link.target):
                    for neighbour in list(graph[node]):
                        existing: TopologyEdge = graph.edges[node, neighbour]["edge"]
                        if existing.kind is LinkKind.INFERRED and existing.source == node:
                            graph.remove_edge(node, neighbour)
                self._edge(graph, edge)
        return graph

    @staticmethod
    def _edge(graph: nx.Graph, edge: TopologyEdge) -> None:
        graph.add_edge(edge.source, edge.target, edge=edge)

    @staticmethod
    def layout(graph: nx.Graph, saved: dict[str, tuple[float, float]] | None = None, scale: float = 240.0) -> dict[str, tuple[float, float]]:
        """Saved positions are kept; other nodes are arranged around the best connected node."""
        saved = {k: v for k, v in (saved or {}).items() if k in graph}
        missing = [n for n in graph if n not in saved]
        if not missing:
            return saved
        size = scale * max(1.0, (len(graph) / 14) ** 0.5)
        if len(graph) == 1:
            return {missing[0]: (0.0, 0.0)}
        hub = max(graph, key=graph.degree)
        rest = [n for n in graph if n != hub]
        start = {hub: (0.0, 0.0)} | nx.circular_layout(rest)
        fixed = [hub] + [n for n in saved if n != hub]
        start |= {k: (x / size, y / size) for k, (x, y) in saved.items()}
        pull = graph.copy()  # members of a group are drawn towards each other
        groups: dict[str, list[str]] = {}
        for key, data in graph.nodes(data=True):
            if group := getattr(data.get("node"), "group", ""):
                groups.setdefault(group, []).append(key)
        for members in groups.values():
            pull.add_edges_from(zip(members, members[1:], strict=False), weight=3)
        spread = nx.spring_layout(pull, pos=start, fixed=fixed, seed=7, iterations=60, k=2.2 / len(graph) ** 0.5)
        result = {k: (float(p[0]) * size, float(p[1]) * size) for k, p in spread.items()}
        return result | saved

    def import_neighbours(self, router_address: str, neighbours: list[dict[str, str]]) -> int:
        """Store links reported by a router's neighbour protocol, for devices that are in the inventory."""
        router = self._repos.devices.by_ip(router_address)
        if router is None:
            raise LookupError(f"Add {router_address} to the device inventory first.")
        count = 0
        for row in neighbours:
            other = self._repos.devices.by_ip(row.get("address", "") or row.get("address4", ""))
            if other is not None and other.id != router.id:
                self._repos.topology.add_link(f"device:{router.id}", f"device:{other.id}", "discovered",
                                              f"neighbour on {row.get('interface', 'unknown port')}")
                count += 1
        return count
