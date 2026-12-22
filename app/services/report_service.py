"""Builds reports exclusively from stored measurements."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from app.database.models import MonitoringTarget
from app.database.repositories import Repositories
from app.monitoring.statistics import jitter
from app.monitoring.uptime import internet_uptime
from app.services.charts import MAX_SERIES, Chart
from app.services.formatting import DASH, bitrate, duration, ms, pct, size, when


@dataclass
class Section:
    title: str
    columns: list[str]
    rows: list[list[str]]
    note: str = ""


@dataclass
class Report:
    kind: str
    title: str
    start: float
    end: float
    targets: list[str]
    summary: list[str]
    problems: list[str]
    sections: list[Section]
    charts: list[Chart] = field(default_factory=list)
    generated_at: float = field(default_factory=time.time)


REPORT_TYPES = {
    "inventory": "Network inventory report",
    "availability": "Device availability report",
    "internet": "Internet uptime report",
    "loss": "Packet loss report",
    "latency": "Latency report",
    "outages": "Network outage report",
    "ports": "Port availability report",
    "dns": "DNS diagnostics report",
    "traffic": "Interface traffic report",
}


class ReportService:
    def __init__(self, repos: Repositories) -> None:
        self._repos = repos
        self._builders: dict[str, Callable[[float, float], Report]] = {
            "inventory": self._inventory, "availability": self._availability, "internet": self._internet, "loss": self._loss,
            "latency": self._latency, "outages": self._outages, "ports": self._ports, "dns": self._dns, "traffic": self._traffic}

    def build(self, kind: str, start: float, end: float) -> Report:
        if end <= start:
            raise ValueError("The end of the period must be after its start.")
        return self._builders[kind](start, end)

    def _report(self, kind: str, start: float, end: float, targets: list[str], summary: list[str], problems: list[str],
                sections: list[Section], charts: list[Chart] | None = None) -> Report:
        return Report(kind, REPORT_TYPES[kind], start, end, targets, summary, problems, sections, charts or [])

    def _measured(self, start: float, end: float, roles: tuple[str, ...] = ()):
        stats = self._repos.results.summaries(start, end)
        rows = [(t, stats[t.id]) for t in self._repos.targets.all() if t.id in stats and (not roles or t.role in roles)]
        return sorted(rows, key=lambda r: self._name(r[0]).lower())

    @staticmethod
    def _name(target: MonitoringTarget) -> str:
        return target.name or target.target_address

    def _charts(self, title: str, unit: str, start: float, end: float, targets: list[MonitoringTarget], attribute: str) -> list[Chart]:
        """One line per target; further charts are added when there are more targets than colours."""
        charts = []
        for offset in range(0, min(len(targets), MAX_SERIES * 4), MAX_SERIES):
            group = targets[offset:offset + MAX_SERIES]
            suffix = f", part {offset // MAX_SERIES + 1}" if len(targets) > MAX_SERIES else ""
            charts.append(Chart(title + suffix, unit, start, end, [
                (self._name(t), [(b.timestamp, getattr(b, attribute)) for b in self._repos.results.series(t.id, start, end, 200)])
                for t in group]))
        return charts

    @staticmethod
    def _coverage(measured: list) -> str:
        if not measured:
            return "No measurements were stored in this period."
        return f"{sum(s.count for _, s in measured):,} measurements of {len(measured)} targets."

    def _inventory(self, start: float, end: float) -> Report:
        devices = sorted(self._repos.devices.all(), key=lambda d: d.ip_address)
        rows = [[d.ip_address, d.hostname or DASH, d.mac_address or DASH, d.vendor or DASH, d.device_type, d.group_name or DASH,
                 "Yes" if d.is_critical else "No", "Yes" if d.is_monitored else "No", when(d.created_at), when(d.last_seen)] for d in devices]
        kinds: dict[str, list[str]] = {}
        for d in devices:
            kinds.setdefault(d.device_type, []).append(d.ip_address)
        fresh = [d for d in devices if start <= d.created_at <= end]
        unseen = [d for d in devices if d.last_seen is None or d.last_seen < start]
        problems = [f"{d.label} ({d.ip_address}) was not seen in this period." for d in unseen if d.is_critical]
        return self._report("inventory", start, end, [d.ip_address for d in devices],
                            [f"{len(devices)} devices are registered; {len(fresh)} were added in this period.",
                             f"{len(unseen)} devices were not seen by discovery in this period."], problems,
                            [Section("Devices by type", ["Type", "Count"], [[k, str(len(v))] for k, v in sorted(kinds.items())]),
                             Section("Devices", ["Address", "Hostname", "MAC", "Vendor", "Type", "Group", "Critical", "Monitored",
                                                 "First detected", "Last seen"], rows)])

    def _availability(self, start: float, end: float) -> Report:
        measured = self._measured(start, end, ("device",))
        rows = [[self._name(t), t.target_address, t.monitoring_method.upper(), str(s.count), pct(s.availability_pct, 2),
                 str(s.known - s.online), str(s.count - s.known), ms(s.avg_ms), when(s.last)] for t, s in measured]
        problems = [f"{self._name(t)}: {pct(s.availability_pct, 2)} availability" for t, s in measured
                    if s.availability_pct is not None and s.availability_pct < 99]
        known = [s.availability_pct for _, s in measured if s.availability_pct is not None]
        summary = [self._coverage(measured)]
        if known:
            summary.append(f"Mean availability of the measured devices: {pct(sum(known) / len(known), 2)}.")
        return self._report("availability", start, end, [self._name(t) for t, _ in measured], summary, problems, [
            Section("Availability", ["Device", "Address", "Method", "Checks", "Availability", "Failed", "Undetermined", "Average latency", "Last check"],
                    rows, "Availability is the share of answered checks among those that could be made. Undetermined checks were "
                          "prevented by a problem on this computer and are not counted as downtime.")],
            self._charts("Availability", "%", start, end, [t for t, _ in measured], "availability_pct"))

    def _internet(self, start: float, end: float) -> Report:
        measured = self._measured(start, end, ("gateway", "external", "dns"))
        up = internet_uptime(self._repos, start, end)
        rows = []
        for t, s in measured:
            values = self._repos.results.response_times(t.id, start, end)
            rows.append([self._name(t), t.role, str(s.count), pct(s.availability_pct, 2), pct(s.loss_pct, 2), ms(s.avg_ms), ms(s.max_ms), ms(jitter(values))])
        summary = [self._coverage(measured), f"Monitoring ran for {duration(up.monitored_s)}, {pct(100 * up.monitored_s / (end - start))} of the period.",
                   f"Internet uptime while monitored: {pct(up.uptime_pct, 3)}, with {up.outages} complete outages totalling {duration(up.downtime_s)}."]
        problems = [f"{o.kind} at {when(o.started_at)}, {self._length(o)}" for o in self._repos.outages.between(start, end)]
        return self._report("internet", start, end, [self._name(t) for t, _ in measured], summary, problems, [
            Section("Targets", ["Target", "Role", "Checks", "Availability", "Packet loss", "Average", "Maximum", "Jitter"], rows)],
            self._charts("Response time", "ms", start, end, [t for t, _ in measured], "avg_ms"))

    def _loss(self, start: float, end: float) -> Report:
        measured = self._measured(start, end)
        rows = [[self._name(t), t.target_address, str(s.sent), str(s.received), str(s.sent - s.received), pct(s.loss_pct, 2)] for t, s in measured]
        problems = [f"{self._name(t)}: {pct(s.loss_pct, 2)} packet loss" for t, s in measured if s.loss_pct is not None and s.loss_pct >= 1]
        return self._report("loss", start, end, [self._name(t) for t, _ in measured], [self._coverage(measured)], problems, [
            Section("Packet loss", ["Target", "Address", "Sent", "Received", "Lost", "Loss"], rows,
                    "For TCP and DNS targets a probe is a connection attempt or a query.")],
            self._charts("Packet loss", "%", start, end, [t for t, _ in measured], "loss_pct"))

    def _latency(self, start: float, end: float) -> Report:
        measured = self._measured(start, end)
        rows, problems = [], []
        for t, s in measured:
            values = self._repos.results.response_times(t.id, start, end)
            ordered = sorted(values)
            p95 = ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))] if ordered else None
            rows.append([self._name(t), str(len(values)), ms(s.min_ms), ms(s.avg_ms), ms(p95), ms(s.max_ms), ms(jitter(values))])
            limit = t.latency_threshold_ms or 150
            if s.avg_ms is not None and s.avg_ms > limit:
                problems.append(f"{self._name(t)}: average latency {ms(s.avg_ms)} exceeds {limit:.0f} ms")
        return self._report("latency", start, end, [self._name(t) for t, _ in measured], [self._coverage(measured)], problems, [
            Section("Latency", ["Target", "Replies", "Minimum", "Average", "95th percentile", "Maximum", "Jitter"], rows)],
            self._charts("Average latency", "ms", start, end, [t for t, _ in measured], "avg_ms"))

    @staticmethod
    def _length(outage) -> str:
        if outage.ended_at is None:
            return "ongoing"
        return ("at least " if outage.end_uncertain else "") + duration(outage.ended_at - outage.started_at)

    def _outages(self, start: float, end: float) -> Report:
        outages = self._repos.outages.between(start, end)
        up = internet_uptime(self._repos, start, end)
        events = self._repos.events.search(start, end, types=("device_offline", "device_online"), limit=2000)
        names = {d.id: d.label for d in self._repos.devices.all()}
        return self._report("outages", start, end, sorted({o.failed_targets for o in outages if o.failed_targets}), [
            f"{len(outages)} connectivity problems were recorded during {duration(up.monitored_s)} of monitoring.",
            f"Complete outages lasted {duration(up.downtime_s)} in total."], [f"{o.kind} at {when(o.started_at)}, {self._length(o)}" for o in outages], [
            Section("Connectivity problems", ["Type", "Started", "Recovered", "Duration", "Failed targets", "Explanation"],
                    [[o.kind, when(o.started_at), when(o.ended_at), self._length(o), o.failed_targets or DASH, o.description] for o in outages],
                    "'At least' marks problems whose end was not observed because monitoring stopped."),
            Section("Device state changes", ["Time", "Device", "Event", "Description"],
                    [[when(e.timestamp), names.get(e.device_id, DASH), e.event_type.replace("_", " "), e.description] for e in events])])

    def _ports(self, start: float, end: float) -> Report:
        latest: dict[tuple[str, int], tuple[float, dict]] = {}
        scans = self._repos.scans.recent("ports", start, end)
        for scan in reversed(scans):
            for r in json.loads(scan.results_json):
                latest[(r["ip"], r["port"])] = (scan.started_at, r)
        rows = [[ip, str(port), r["protocol"], r["service"] or DASH, r["status"], ms(r["response_ms"]), r["detail"] or DASH, when(at)]
                for (ip, port), (at, r) in sorted(latest.items())]
        opened = sum(r[4] == "Open" for r in rows)
        problems = [f"{ip}: Telnet is open and transmits credentials without encryption." for (ip, port), (_, r) in sorted(latest.items())
                    if port == 23 and r["status"] == "Open"]
        return self._report("ports", start, end, sorted({ip for ip, _ in latest}), [
            f"{len(scans)} port scans were stored in this period.", f"{opened} of {len(rows)} checked ports are open (latest result of each port)."],
            problems, [Section("Latest port status", ["Address", "Port", "Protocol", "Service", "Status", "Response", "Detail", "Checked"], rows)])

    def _dns(self, start: float, end: float) -> Report:
        rows, times, failed = [], [], []
        for scan in self._repos.scans.recent("dns", start, end, 500):
            for r in json.loads(scan.results_json):
                rows.append([when(scan.started_at), r["query"], r["record_type"], r["server"], r["status"], "; ".join(r["records"]) or DASH,
                             ms(r["response_ms"]), r["error"] or DASH])
                if r["response_ms"] is not None:
                    times.append(r["response_ms"])
                if r["status"] not in ("OK", "No records"):
                    failed.append(f"{r['query']} {r['record_type']} at {r['server']}: {r['status']}")
        monitored = self._measured(start, end, ("dns",))
        summary = [f"{len(rows)} manual lookups were stored; {len(failed)} failed."]
        if times:
            summary.append(f"Average response time of answered lookups: {ms(sum(times) / len(times))}.")
        return self._report("dns", start, end, sorted({r[1] for r in rows}), summary, list(dict.fromkeys(failed)), [
            Section("Lookups", ["Time", "Query", "Type", "Server", "Status", "Result", "Response", "Error"], rows),
            Section("Continuous DNS monitoring", ["Target", "Checks", "Availability", "Average"],
                    [[self._name(t), str(s.count), pct(s.availability_pct, 2), ms(s.avg_ms)] for t, s in monitored])],
            self._charts("DNS response time", "ms", start, end, [t for t, _ in monitored], "avg_ms"))

    def _traffic(self, start: float, end: float) -> Report:
        totals = sorted(self._repos.traffic.totals(start, end), key=lambda t: -(t["bytes_received"] + t["bytes_sent"]))
        rows = [[t["interface"], size(t["bytes_received"]), size(t["bytes_sent"]), f"{t['packets_received']:,}", f"{t['packets_sent']:,}",
                 f"{t['errors']:,}", f"{t['dropped']:,}", bitrate(t["peak_rx_bps"]), bitrate(t["peak_tx_bps"])] for t in totals]
        ids = {i.interface_name: i.id for i in self._repos.traffic.interfaces()}
        charts = []
        for t in totals[:4]:
            points = self._repos.traffic.series(ids[t["interface"]], start, end, 200)
            charts.append(Chart(f"Throughput of {t['interface']}", "Mbit/s", start, end, [
                ("Download", [(ts, rx * 8 / 1e6) for ts, rx, _ in points]), ("Upload", [(ts, tx * 8 / 1e6) for ts, _, tx in points])]))
        problems = [f"{t['interface']}: {t['errors']:,} errors and {t['dropped']:,} dropped packets" for t in totals if t["errors"] or t["dropped"]]
        return self._report("traffic", start, end, [t["interface"] for t in totals], [
            f"{len(totals)} interfaces carried traffic while monitoring was running."], problems, [
            Section("Traffic", ["Interface", "Received", "Sent", "Packets in", "Packets out", "Errors", "Dropped", "Peak download", "Peak upload"],
                    rows, "Peaks are averages over one storage interval.")], charts)
