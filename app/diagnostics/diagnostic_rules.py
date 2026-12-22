"""Rule-based interpretation of measurements. Every finding carries its evidence and its uncertainty."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Reading:
    """Aggregated checks of one target during the analysed period."""

    name: str
    role: str  # gateway | external | dns | device
    sent: int
    received: int
    avg_ms: float | None = None
    recent_ok: bool | None = None  # latest known state
    source: str = "monitoring"

    @property
    def loss_pct(self) -> float | None:
        return 100.0 * (self.sent - self.received) / self.sent if self.sent else None

    @property
    def ok(self) -> bool | None:
        if self.recent_ok is not None:
            return self.recent_ok
        return self.received > 0 if self.sent else None

    def describe(self) -> str:
        if not self.sent:
            return f"{self.name}: no measurements"
        latency = f", average {self.avg_ms:.1f} ms" if self.avg_ms is not None else ""
        latest = {True: "responding", False: "not responding", None: "state unknown"}[self.ok]
        return f"{self.name}: {latest}; {self.received} of {self.sent} probes answered ({self.loss_pct:.0f}% loss){latency}"


@dataclass(frozen=True)
class DiagnosticInput:
    link_up: bool
    interface: str
    readings: list[Reading]
    interface_errors: int = 0
    interface_packets: int = 0

    def role(self, role: str) -> list[Reading]:
        return [r for r in self.readings if r.role == role and r.ok is not None]


@dataclass(frozen=True)
class Finding:
    title: str
    severity: str  # ok | info | warning | critical
    confidence: str  # High | Medium | Low
    explanation: str
    suggestion: str
    evidence: list[str] = field(default_factory=list)
    uncertainty: str = ""


Rule = Callable[[DiagnosticInput], list[Finding]]


def _evidence(*groups: list[Reading]) -> list[str]:
    return [r.describe() for group in groups for r in group]


def local_link(d: DiagnosticInput) -> list[Finding]:
    if d.link_up:
        return []
    return [Finding("No local network connection", "critical", "High",
                    "No connected interface has a default gateway, so traffic cannot leave this computer.",
                    "Check the cable or Wi-Fi connection, that the adapter is enabled, and that DHCP assigned an address.",
                    ["No interface that is up reports a default gateway"])]


def upstream(d: DiagnosticInput) -> list[Finding]:
    gateway, external, dns = d.role("gateway"), d.role("external"), d.role("dns")
    if not d.link_up or not external or any(r.ok for r in external):
        return []
    evidence = _evidence(gateway, external, dns)
    if any(r.ok for r in dns) and len(external) == 1:
        return [Finding("One external target is unreachable", "warning", "Medium", "The only external target fails while DNS works.",
                        "Add a second external target before concluding that internet access is down.", evidence,
                        "A single endpoint can fail or block ICMP on its own.")]
    few = "" if len(external) > 1 else "Only one external target was measured, so the endpoint itself may be the problem. "
    if any(r.ok for r in gateway):
        return [Finding("External connectivity is failing", "critical", "High" if len(external) > 1 else "Low",
                        "Local network connectivity appears operational, but external connectivity is failing.",
                        "Check the upstream router or ISP connection: the router's WAN status, modem and provider outage notices.",
                        evidence, few + "A firewall that blocks ICMP to the internet produces the same symptoms.")]
    if gateway:
        return [Finding("The default gateway and the internet are unreachable", "critical", "High",
                        "Neither the gateway nor external targets answer, so the fault is probably local.",
                        "Check that the router is powered on, then the cable or Wi-Fi link and the IP configuration.", evidence, few.strip())]
    return [Finding("External targets are unreachable", "critical", "Low", "All external targets fail, and the gateway was not measured.",
                    "Enable gateway monitoring to tell a local fault from an upstream one.", evidence, few.strip())]


def gateway_silent(d: DiagnosticInput) -> list[Finding]:
    gateway, external = d.role("gateway"), d.role("external")
    if not gateway or any(r.ok for r in gateway) or not any(r.ok for r in external):
        return []
    return [Finding("The gateway does not answer, but the internet works", "info", "High",
                    "Traffic passes through the gateway, so it is working and probably ignores ICMP.",
                    "No action is needed. To monitor the gateway, allow ICMP on it or monitor one of its TCP ports.",
                    _evidence(gateway, external))]


def dns_failure(d: DiagnosticInput) -> list[Finding]:
    external, dns = d.role("external"), d.role("dns")
    if not dns or any(r.ok for r in dns) or not any(r.ok for r in external):
        return []
    return [Finding("DNS resolution is failing", "critical", "High",
                    "Direct IP connectivity works, but DNS requests fail. DNS may be unavailable or misconfigured.",
                    "Verify the configured DNS servers on the DNS Tools page and compare with another resolver.",
                    _evidence(dns, external), "If only one name was tested, that name itself may be at fault.")]


def packet_loss(d: DiagnosticInput) -> list[Finding]:
    measured = [r for r in d.readings if r.sent >= 5 and r.ok and r.loss_pct is not None and r.role != "dns"]
    lossy = [r for r in measured if (r.loss_pct or 0) >= 5]
    external = [r for r in lossy if r.role == "external"]
    gateway = [r for r in lossy if r.role == "gateway"]
    if gateway and external:
        return [Finding("Packet loss starts on the local network", "warning", "Medium",
                        "The gateway and external targets lose packets, so the local link or the gateway is the likely source.",
                        "Test with a cable instead of Wi-Fi, try another port, and check the load of the router.",
                        _evidence(lossy), "Routers may drop diagnostic packets under load while forwarding traffic normally.")]
    if len(external) >= 2:
        return [Finding("Several independent targets lose packets", "warning", "Medium",
                        "Multiple targets show packet loss.",
                        "Investigate local connectivity, gateway performance and upstream network conditions. Run a traceroute.",
                        _evidence(lossy, d.role("gateway")), "The measurements do not show where on the path the loss occurs.")]
    if gateway:
        return [Finding("The gateway loses packets", "warning", "Low", "Only checks of the gateway show loss.",
                        "Compare with traffic through the gateway before replacing hardware.", _evidence(gateway),
                        "The gateway may give ICMP replies a low priority.")]
    if external:
        return [Finding("One external target loses packets", "info", "Medium", "Other targets are not affected.",
                        "The cause is probably that endpoint or its route. Monitor it over a longer period.", _evidence(external))]
    return []


def latency(d: DiagnosticInput) -> list[Finding]:
    gateway = [r for r in d.role("gateway") if r.avg_ms is not None and r.avg_ms > 20]
    external = [r for r in d.role("external") if r.avg_ms is not None]
    slow = [r for r in external if (r.avg_ms or 0) > 150]
    if gateway:
        return [Finding("High latency to the gateway", "warning", "Medium", "The first network hop is already slow.",
                        "Look for Wi-Fi interference, a saturated link or a large transfer in progress.", _evidence(gateway),
                        "Some routers answer ICMP slowly although they forward traffic quickly.")]
    if external and len(slow) == len(external) and len(external) >= 2:
        return [Finding("High latency to the internet", "warning", "Medium", "All external targets are slow and the gateway is not.",
                        "Check whether the internet link is saturated, then contact the provider.", _evidence(slow, d.role("gateway")))]
    return []


def isolated_devices(d: DiagnosticInput) -> list[Finding]:
    devices = d.role("device")
    down = [r for r in devices if r.ok is False]
    up = [r for r in devices if r.ok]
    if not down:
        return []
    reference = up or [r for r in d.role("gateway") if r.ok]
    if len(down) <= 2 and reference:
        return [Finding(f"{r.name} is unavailable", "warning", "Medium",
                        "Other devices remain reachable, so the issue appears isolated to this device or its network connection.",
                        "Check the power, cable or Wi-Fi of the device, and whether its IP address changed.",
                        [r.describe(), *_evidence(reference[:3])],
                        "The device may be switched off intentionally or may block the monitoring method.") for r in down]
    if reference:
        return [Finding(f"{len(down)} devices are unavailable", "critical", "Medium", "Several devices fail while others still answer.",
                        "Look for something they share, such as a switch, access point, VLAN or power circuit.",
                        _evidence(down[:10], reference[:3]), "The physical topology is not known to the application.")]
    return [Finding("All monitored devices are unavailable", "critical", "Medium", "No monitored device or gateway answers.",
                    "Check the connection of this computer first; it is the common element.", _evidence(down[:10]))]


def interface_errors(d: DiagnosticInput) -> list[Finding]:
    if d.interface_packets < 1000 or d.interface_errors / d.interface_packets < 0.001:
        return []
    share = 100 * d.interface_errors / d.interface_packets
    return [Finding("The network interface reports errors", "warning", "Medium", f"{share:.2f}% of packets on {d.interface} had errors or were dropped.",
                    "Replace the cable, try another port and update the adapter driver.",
                    [f"{d.interface}: {d.interface_errors:,} errors or drops in {d.interface_packets:,} packets"],
                    "The counters cover the whole time since the adapter started, not only the analysed period.")]


RULES: tuple[Rule, ...] = (local_link, upstream, gateway_silent, dns_failure, packet_loss, latency, isolated_devices, interface_errors)


def analyse(d: DiagnosticInput) -> list[Finding]:
    order = {"critical": 0, "warning": 1, "info": 2, "ok": 3}
    findings = sorted((f for rule in RULES for f in rule(d)), key=lambda f: order[f.severity])
    measured = [r for r in d.readings if r.ok is not None]
    if not measured and d.link_up:
        return [Finding("Not enough data", "info", "High", "No target has been measured in this period.",
                        "Start monitoring, or run an active check now.", [], "No conclusion is possible without measurements.")]
    if not any(f.severity in ("critical", "warning") for f in findings):
        findings.insert(0, Finding("No problem detected", "ok", "Medium" if len(measured) >= 3 else "Low",
                                   "The available measurements show no failure, loss or unusual latency.",
                                   "No action is needed.", _evidence(measured[:8]),
                                   "Only the listed targets were measured; problems elsewhere would not be visible."))
    return findings
