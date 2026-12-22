import ipaddress

from app.database.models import Device
from app.monitoring.metrics_collector import LiveMetrics
from app.network.subnet_detector import LocalSubnet
from app.topology.topology_engine import TopologyEngine
from app.topology.topology_models import HOST_KEY, LinkKind

SUBNET = LocalSubnet(ipaddress.ip_network("10.0.0.0/24"), "eth", "10.0.0.5", "10.0.0.1", False)


def build(repos):
    ids = [repos.devices.add(Device(ip_address=ip)).id for ip in ("10.0.0.1", "10.0.0.2", "10.0.0.3", "192.0.2.7", "10.0.0.5")]
    engine = TopologyEngine(repos, lambda _i: LiveMetrics())
    return ids, engine


def kind(graph, a, b):
    return graph.edges[a, b]["edge"].kind


def test_edges_state_their_origin_and_unrelated_devices_stay_unconnected(repos):
    ids, engine = build(repos)
    graph = engine.build([SUBNET])
    router, a, _b, foreign, own = (f"device:{i}" for i in ids)
    assert kind(graph, HOST_KEY, router) is LinkKind.DISCOVERED
    assert kind(graph, a, router) is LinkKind.INFERRED
    assert graph.degree(foreign) == 0 and own not in graph
    assert graph.nodes[a]["node"].status == "Not monitored"


def test_manual_link_replaces_the_inferred_one(repos):
    ids, engine = build(repos)
    router, a, b = (f"device:{i}" for i in ids[:3])
    repos.topology.add_link(a, b, label="port 3")
    graph = engine.build([SUBNET])
    assert kind(graph, a, b) is LinkKind.MANUAL


def test_layout_keeps_saved_positions(repos):
    _ids, engine = build(repos)
    graph = engine.build([SUBNET])
    key = next(n for n in graph if n != HOST_KEY)
    positions = engine.layout(graph, {key: (12.0, 34.0), "gone": (0, 0)})
    assert positions[key] == (12.0, 34.0) and set(positions) == set(graph)


def test_router_neighbours_become_discovered_links(repos):
    ids, engine = build(repos)
    assert engine.import_neighbours("10.0.0.1", [{"address": "10.0.0.2", "interface": "ether2"}, {"address": "10.0.0.99"}]) == 1
    assert kind(engine.build([SUBNET]), f"device:{ids[0]}", f"device:{ids[1]}") is LinkKind.DISCOVERED
