import pytest

from app.diagnostics.diagnostic_rules import DiagnosticInput, Reading, analyse


def r(name, role, received=10, sent=10, ms=10.0, ok=None):
    return Reading(name, role, sent, received, ms if received else None, ok)


GW, E1, E2, DNS = r("gw", "gateway", ms=2), r("e1", "external"), r("e2", "external"), r("dns", "dns")
DOWN1, DOWN2 = r("e1", "external", 0), r("e2", "external", 0)


def titles(*readings, link=True, **kw):
    findings = analyse(DiagnosticInput(link, "eth", list(readings), **kw))
    assert all(f.evidence or f.title in ("Not enough data",) for f in findings)
    return [f.title for f in findings]


@pytest.mark.parametrize("readings,expected", [
    ((GW, E1, E2, DNS), "No problem detected"),
    ((GW, DOWN1, DOWN2), "External connectivity is failing"),
    ((r("gw", "gateway", 0), DOWN1, DOWN2), "The default gateway and the internet are unreachable"),
    ((GW, E1, E2, r("dns", "dns", 0)), "DNS resolution is failing"),
    ((GW, DOWN1, DNS), "One external target is unreachable"),
    ((GW, r("e1", "external", 7), r("e2", "external", 6)), "Several independent targets lose packets"),
    ((r("gw", "gateway", 7), r("e1", "external", 7), E2), "Packet loss starts on the local network"),
    ((GW, r("e1", "external", ms=300), r("e2", "external", ms=400)), "High latency to the internet"),
    ((r("gw", "gateway", ms=90), E1, E2), "High latency to the gateway"),
    ((GW, r("nas", "device", 0), r("pc", "device")), "nas is unavailable"),
    ((), "Not enough data")])
def test_scenarios(readings, expected):
    assert titles(*readings)[0] == expected


def test_silent_gateway_with_working_internet_is_only_information():
    findings = analyse(DiagnosticInput(True, "eth", [r("gw", "gateway", 0), E1, E2]))
    assert {f.severity for f in findings} == {"ok", "info"}


def test_link_down_and_interface_errors():
    assert titles(link=False)[0] == "No local network connection"
    assert "The network interface reports errors" in titles(GW, E1, E2, interface_errors=100, interface_packets=10_000)


def test_shared_failure_and_uncertainty():
    down = [r(f"d{i}", "device", 0) for i in range(4)]
    finding = analyse(DiagnosticInput(True, "eth", [GW, r("pc", "device"), *down]))[0]
    assert finding.title == "4 devices are unavailable" and finding.uncertainty
    assert analyse(DiagnosticInput(True, "eth", [GW, DOWN1]))[0].confidence == "Low"


def test_latest_state_overrides_the_average():
    recovered = Reading("e1", "external", 10, 5, 10.0, True)
    assert "External connectivity is failing" not in titles(GW, recovered)
