import sqlite3
import threading
import time

import pytest
from sqlalchemy import inspect

from app.database.database import Database
from app.database.migrations import MIGRATIONS, SchemaTooNewError, migrate
from app.database.models import Base, Device, MonitoringTarget, NetworkEvent, Outage
from app.database.repositories import Repositories


def row(target_id, at, ok=True, ms=10.0):
    return dict(target_id=target_id, timestamp=at, is_online=ok, response_time_ms=ms if ok else None, sent=0 if ok is None else 1,
                received=1 if ok else 0, packet_loss=None, error_message=None)


@pytest.fixture
def target(repos):
    return repos.targets.add(MonitoringTarget(target_address="10.0.0.1"))


def test_migrated_schema_matches_the_models(db):
    schema = inspect(db.engine)
    for table in Base.metadata.sorted_tables:
        assert {c["name"] for c in schema.get_columns(table.name)} == {c.name for c in table.columns}, table.name
        assert {i.name for i in table.indexes} <= {i["name"] for i in schema.get_indexes(table.name)}, table.name


def test_migrations_upgrade_roll_back_and_refuse_newer(db, tmp_path):
    good = [*MIGRATIONS, ["CREATE TABLE extra (id INTEGER)"]]
    with pytest.raises(sqlite3.OperationalError):
        migrate(db.engine, [*MIGRATIONS, ["CREATE TABLE extra (id INTEGER)", "NOT SQL"]])
    assert "extra" not in inspect(db.engine).get_table_names()
    assert migrate(db.engine, good) == len(good) == migrate(db.engine, good)
    assert "extra" in inspect(db.engine).get_table_names()
    with pytest.raises(SchemaTooNewError):
        migrate(db.engine)


def test_data_survives_reopening(tmp_path):
    for expected in (0, 1):
        db = Database(tmp_path / "x.db")
        repos = Repositories(db)
        assert len(repos.devices.all()) == expected
        if not expected:
            repos.devices.add(Device(ip_address="10.0.0.1"))
        db.close()


def test_summary_and_series(repos, target):
    repos.results.bulk_insert([row(target.id, 100 + i, ok) for i, ok in enumerate([True, False, None, True])])
    s = repos.results.summary(target.id, 0, 1000)
    assert (s.count, s.known, s.online, s.loss_pct) == (4, 3, 2, pytest.approx(33.33, abs=0.01))
    assert s.availability_pct == pytest.approx(66.67, abs=0.01)
    series = repos.results.series(target.id, 100, 104, 2)
    assert [(b.count, b.availability_pct) for b in series] == [(2, 50), (2, 100)]
    assert repos.results.series(target.id, 5000, 6000) == [] and repos.results.summary(target.id, 5000, 6000).availability_pct is None


def test_results_of_deleted_targets_are_dropped(repos, target):
    repos.results.bulk_insert([row(target.id, 1), row(999, 1)])
    assert repos.results.summaries(0, 10).keys() == {target.id}


def test_history_query_performance(repos, target):
    repos.results.bulk_insert([row(target.id, float(i), i % 10 != 0) for i in range(100_000)])
    begin = time.perf_counter()
    assert len(repos.results.series(target.id, 0, 100_000, 600)) in (600, 601)
    assert time.perf_counter() - begin < 1.5


def test_retention_only_removes_expired_rows(repos, target):
    repos.results.bulk_insert([row(target.id, float(i)) for i in range(100)])
    repos.events.add(NetworkEvent(event_type="x", severity="info", description="old", timestamp=5))
    repos.outages.add(Outage(kind="k", started_at=1, ended_at=None))
    repos.retention.purge(50, 50, 50)
    assert repos.results.summary(target.id, 0, 1000).count == 50
    assert repos.events.all() == [] and len(repos.outages.all()) == 1


def test_deleting_a_device_keeps_events_and_removes_measurements(repos):
    device = repos.devices.add(Device(ip_address="10.0.0.1"))
    target = repos.targets.add(MonitoringTarget(device_id=device.id, target_address="10.0.0.1"))
    repos.results.bulk_insert([row(target.id, 1)])
    repos.events.add(NetworkEvent(device_id=device.id, event_type="x", severity="info", description="d", timestamp=1))
    repos.devices.delete(device.id)
    assert repos.targets.all() == [] and repos.results.summaries(0, 10) == {}
    assert repos.events.all()[0].device_id is None


def test_stale_outages_are_closed_as_uncertain(repos):
    repos.outages.add(Outage(kind="k", started_at=100))
    assert repos.outages.close_stale(150) == 1
    outage = repos.outages.all()[0]
    assert (outage.ended_at, outage.end_uncertain) == (150, True)


def test_concurrent_writers(repos, target):
    errors = []

    def write(n):
        try:
            for i in range(20):
                repos.results.bulk_insert([row(target.id, n * 1000 + i)])
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and repos.results.summary(target.id, 0, 1e9).count == 120


def test_event_search_and_topology_links(repos):
    repos.events.add(NetworkEvent(event_type="a", severity="info", description="100% loss", timestamp=1))
    repos.events.add(NetworkEvent(event_type="b", severity="info", description="fine", timestamp=2))
    assert [e.event_type for e in repos.events.search(text="%")] == ["a"]
    repos.topology.add_link("device:2", "device:1")
    repos.topology.add_link("device:1", "device:2", label="uplink")
    assert [(x.source, x.target, x.label) for x in repos.topology.links()] == [("device:1", "device:2", "uplink")]
    repos.topology.remove_node("device:2")
    assert repos.topology.links() == []
    with pytest.raises(ValueError):
        repos.topology.add_link("a", "a")
