import threading
import time

import pytest

from app.core.event_bus import Topic
from app.database.models import MonitoringTarget, Outage
from app.monitoring.metrics_collector import DeviceState, LiveMetrics, Measurement, MetricsCollector, Thresholds
from app.monitoring.monitoring_engine import MonitoringEngine
from app.monitoring.monitoring_scheduler import MonitoringScheduler
from app.monitoring.monitoring_target import TargetSpec
from app.monitoring.outage_detector import Connectivity, OutageDetector, TargetStatus, classify
from app.monitoring.uptime import internet_uptime, merge, overlap_seconds
from app.network.icmp_monitor import Outcome, ProbeResult


def spec(i=1, role="device", interval=1.0, **kw):
    return TargetSpec(i, f"t{i}", role, f"10.0.0.{i}", "icmp", None, interval, 100, kw.pop("retries", 0), **kw)


def m(i=1, ok=True, ms=10.0, at=None):
    return Measurement(i, at or time.time(), ok, ms if ok else None, 0 if ok is None else 1, 1 if ok else 0, "" if ok else "timed out")


# --- scheduler ---------------------------------------------------------------------------------

def test_scheduler_keeps_cadence_without_overlap_or_bursts():
    s = MonitoringScheduler()
    s.set_targets([spec(interval=10)], 0)
    assert len(s.due(0, 10)) == 1
    assert s.due(10, 10) == []  # the previous check is still running
    s.finished(1)
    assert s.due(15, 10) == [] and len(s.due(20, 10)) == 1
    s.finished(1)
    assert len(s.due(1000, 10)) == 1  # after sleep: one check, not 98
    s.finished(1)
    assert s.due(1001, 10) == []


def test_scheduler_limit_and_removal():
    s = MonitoringScheduler()
    s.set_targets([spec(i) for i in range(1, 6)], 0)
    first = s.due(1, 2)
    assert len(first) == 2
    s.set_targets([], 1)
    assert s.due(5, 10) == [] and not s.is_current(first[0])


# --- metrics and states ------------------------------------------------------------------------

def test_offline_needs_consecutive_failures_and_recovers():
    c, t = MetricsCollector(Thresholds(offline_after=3)), spec()
    assert c.add(t, m()).new is DeviceState.ONLINE
    assert c.add(t, m(ok=False)).new is DeviceState.DEGRADED
    assert c.add(t, m(ok=False)) is None
    assert c.add(t, m(ok=False)).new is DeviceState.OFFLINE
    metrics = c.metrics(1)
    assert metrics.consecutive_failures == 3 and metrics.loss_pct == 75 and metrics.availability_pct == 25
    assert c.add(t, m()).old is DeviceState.OFFLINE and c.metrics(1).consecutive_failures == 0


def test_local_error_is_unknown_and_not_counted_as_loss():
    c, t = MetricsCollector(), spec()
    c.add(t, m())
    assert c.add(t, m(ok=None)).new is DeviceState.UNKNOWN
    metrics = c.metrics(1)
    assert metrics.loss_pct == 0 and metrics.availability_pct == 100 and metrics.consecutive_failures == 0


def test_degraded_by_latency_with_target_threshold():
    c, t = MetricsCollector(Thresholds(latency_ms=500)), spec(latency_threshold_ms=50)
    for _ in range(3):
        c.add(t, m(ms=80))
    assert c.metrics(1).state is DeviceState.DEGRADED


# --- engine ------------------------------------------------------------------------------------

def add_targets(repos, count, **kw):
    return [repos.targets.add(MonitoringTarget(name=f"t{i}", target_address=f"10.0.{i // 250}.{i % 250}", interval_seconds=1, retry_count=0, **kw)) for i in range(count)]


def test_engine_measures_stores_and_stops(repos, bus, wait_for):
    add_targets(repos, 3)
    seen = []
    bus.subscribe(Topic.MEASUREMENT, seen.append)
    engine = MonitoringEngine(repos, bus, probe=lambda s: ProbeResult(time.time(), s.address, Outcome.REPLY, 5.0))
    engine.start()
    assert wait_for(lambda: len(seen) >= 6)
    engine.stop()
    count = len(seen)
    stats = repos.results.summaries(0, time.time() + 1)
    assert sum(s.count for s in stats.values()) == count and len(stats) == 3
    time.sleep(0.05)
    assert len(seen) == count and not engine.running
    assert repos.sessions.last_active() is not None


def test_engine_bounds_concurrency_with_hundreds_of_targets(repos, bus, wait_for):
    add_targets(repos, 200)
    lock, running, peak, total = threading.Lock(), 0, 0, 0

    def probe(s):
        nonlocal running, peak, total
        with lock:
            running, total = running + 1, total + 1
            peak = max(peak, running)
        time.sleep(0.01)
        with lock:
            running -= 1
        return ProbeResult(time.time(), s.address, Outcome.TIMEOUT)

    engine = MonitoringEngine(repos, bus, concurrency=8, probe=probe)
    engine.start()
    assert wait_for(lambda: total >= 400, 8)
    engine.stop()
    assert peak <= 8


def test_engine_retries_and_survives_probe_errors(repos, bus, wait_for):
    target = add_targets(repos, 1)[0]
    repos.targets.update(target.id, retry_count=2)
    calls, seen = [], []
    bus.subscribe(Topic.MEASUREMENT, lambda p: seen.append(p[1]))

    def probe(s):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("driver problem")
        return ProbeResult(time.time(), s.address, Outcome.REPLY if len(calls) == 4 else Outcome.TIMEOUT, 7.0 if len(calls) == 4 else None)

    engine = MonitoringEngine(repos, bus, probe=probe)
    engine.start()
    assert wait_for(lambda: seen)
    engine.stop()
    assert (seen[0].sent, seen[0].received, seen[0].is_online) == (3, 1, True)
    assert seen[0].loss_pct == pytest.approx(66.67, abs=0.01)


def test_reload_applies_changes_and_duration_ends(repos, bus, wait_for):
    target = add_targets(repos, 1)[0]
    engine = MonitoringEngine(repos, bus, probe=lambda s: ProbeResult(time.time(), s.address, Outcome.REPLY, 1.0))
    engine.start()
    extra = repos.targets.add(MonitoringTarget(name="extra", target_address="10.1.1.1", interval_seconds=1))
    engine.reload()
    assert wait_for(lambda: engine.collector.metrics(extra.id).samples > 0)
    repos.targets.update(target.id, duration_seconds=0.1, started_at=time.time() - 1)
    engine.reload()
    assert wait_for(lambda: len(engine.specs) == 1)
    engine.stop()
    assert repos.targets.get(target.id).is_enabled is False


# --- connectivity ------------------------------------------------------------------------------

def states(gateway=True, one=True, two=True, dns=True, **kw):
    return [TargetStatus("gw", "gateway", gateway), TargetStatus("1", "external", one, **kw), TargetStatus("2", "external", two, **kw), TargetStatus("d", "dns", dns)]


@pytest.mark.parametrize("args,link,expected", [
    ({}, True, Connectivity.ONLINE),
    ({"one": False}, True, Connectivity.PARTIAL),
    ({"one": False, "two": False, "dns": False}, True, Connectivity.INTERNET_OUTAGE),
    ({"gateway": False, "one": False, "two": False, "dns": False}, True, Connectivity.GATEWAY_FAILURE),
    ({"gateway": False}, True, Connectivity.ONLINE),
    ({"dns": False}, True, Connectivity.DNS_FAILURE),
    ({"one": None, "two": None, "dns": None, "gateway": None}, True, Connectivity.UNKNOWN),
    ({}, False, Connectivity.LOCAL_FAILURE),
    ({"response_ms": 900.0}, True, Connectivity.DEGRADED),
    ({"loss_pct": 40.0}, True, Connectivity.DEGRADED)])
def test_connectivity_classification(args, link, expected):
    assert classify(states(**args), link).status is expected


def test_single_external_target_is_reported_with_uncertainty():
    only = [TargetStatus("gw", "gateway", True), TargetStatus("1", "external", False)]
    assert "uncertain" in classify(only, True).explanation
    assert classify([*only, TargetStatus("d", "dns", True)], True).status is Connectivity.PARTIAL


class Internet:
    def __init__(self, repos, bus):
        self.collector, self.link = MetricsCollector(), True
        self.specs = [spec(1, "gateway"), spec(2, "external"), spec(3, "external"), spec(4, "dns")]
        self.bus, self.now = bus, 1000.0
        self.detector = OutageDetector(repos.outages, bus, lambda: self.specs, self.collector.metrics, lambda: self.link)

    def round(self, *results):
        for s, ok in zip(self.specs, results, strict=True):
            self.now += 1
            measurement = m(s.id, ok, at=self.now)
            self.collector.add(s, measurement)
            self.bus.publish(Topic.MEASUREMENT, (s, measurement))
        return self.detector.state.status


def test_outage_lifecycle(repos, bus):
    net, events = Internet(repos, bus), []
    bus.subscribe(Topic.OUTAGE, events.append)
    assert net.round(True, True, True, True) is Connectivity.ONLINE
    assert net.round(True, False, False, False) is Connectivity.ONLINE  # one missed round is not an outage
    assert net.round(True, False, False, False) is Connectivity.INTERNET_OUTAGE
    current = [o for o in repos.outages.all() if o.kind == "Internet outage"]
    assert len(current) == 1 and current[0].ended_at is None
    assert min(o.started_at for o in repos.outages.all()) == 1006  # first failure, not the confirmation
    net.round(True, True, True, True)
    assert net.detector.state.status is Connectivity.DEGRADED  # reachable again, recent loss is still high
    assert all(o.ended_at is not None and o.ended_at >= o.started_at for o in repos.outages.all())
    assert events[-1]["phase"] == "recovered"


def test_persistent_local_send_errors_are_an_outage(repos, bus):
    net = Internet(repos, bus)
    net.round(True, True, True, True)
    net.round(None, None, None, None)
    assert net.round(None, None, None, None) is Connectivity.GATEWAY_FAILURE


def test_stopping_marks_the_end_as_uncertain(repos, bus):
    net = Internet(repos, bus)
    net.link = False
    net.round(None, None, None, None)
    net.detector.reset()
    outage = repos.outages.all()[0]
    assert outage.kind == "Local network failure" and outage.end_uncertain and outage.ended_at


def test_uptime_only_counts_monitored_time(repos):
    from app.database.models import MonitoringSession
    assert internet_uptime(repos, 0, 100).uptime_pct is None
    repos.sessions.add(MonitoringSession(started_at=0, last_active_at=100))
    repos.outages.add(Outage(kind="Internet outage", started_at=90, ended_at=150))
    repos.outages.add(Outage(kind="Partial failure", started_at=10, ended_at=50))
    up = internet_uptime(repos, 0, 200)
    assert (up.monitored_s, up.downtime_s, up.uptime_pct, up.outages) == (100, 10, 90, 1)
    assert merge([(5, 6), (1, 3), (2, 4)]) == [(1, 4), (5, 6)] and overlap_seconds([(0, 10)], [(5, 20)]) == 5
