"""All database access. Returned ORM objects are detached and safe to read from any thread."""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from sqlalchemy import Integer, case, cast, delete, func, insert, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.database.database import Database
from app.database.models import (
    AlertRecord, AlertRule, Base, Device, IntegrationProfile, MonitoringResult, MonitoringSession,
    MonitoringTarget, NetworkEvent, NetworkInterface, Outage, PingSession, ScanProfile, ScanRecord,
    Setting, TopologyLink, TopologyPosition, TrafficStatistic,
)

M = TypeVar("M", bound=Base)


class Repository(Generic[M]):
    model: type[M]

    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, row_id: int) -> M | None:
        with self.db.session() as s:
            return s.get(self.model, row_id)

    def all(self) -> list[M]:
        with self.db.session() as s:
            return list(s.scalars(select(self.model)))

    def add(self, row: M) -> M:
        with self.db.session() as s:
            s.add(row)
        return row

    def update(self, row_id: int, **values: Any) -> None:
        with self.db.session() as s:
            row = s.get(self.model, row_id)
            if row is None:
                raise LookupError(f"{self.model.__tablename__} row {row_id} no longer exists")
            for key, value in values.items():
                setattr(row, key, value)

    def delete(self, row_id: int) -> None:
        with self.db.session() as s:
            s.execute(delete(self.model).where(self.model.id == row_id))  # type: ignore[attr-defined]


class DeviceRepository(Repository[Device]):
    model = Device

    def by_ip(self, ip: str) -> Device | None:
        with self.db.session() as s:
            return s.scalar(select(Device).where(Device.ip_address == ip))

    def by_mac(self, mac: str) -> list[Device]:
        with self.db.session() as s:
            return list(s.scalars(select(Device).where(Device.mac_address == mac)))


class TargetRepository(Repository[MonitoringTarget]):
    model = MonitoringTarget

    def for_device(self, device_id: int) -> MonitoringTarget | None:
        with self.db.session() as s:
            return s.scalar(select(MonitoringTarget).where(MonitoringTarget.device_id == device_id))

    def by_role(self, *roles: str) -> list[MonitoringTarget]:
        with self.db.session() as s:
            return list(s.scalars(select(MonitoringTarget).where(MonitoringTarget.role.in_(roles))))


@dataclass(frozen=True)
class Bucket:
    """Aggregate of the measurements in one time slice."""

    timestamp: float
    avg_ms: float | None
    min_ms: float | None
    max_ms: float | None
    loss_pct: float | None
    availability_pct: float | None
    count: int


@dataclass(frozen=True)
class Summary:
    count: int
    known: int
    online: int
    sent: int
    received: int
    avg_ms: float | None
    min_ms: float | None
    max_ms: float | None
    first: float | None
    last: float | None

    @property
    def availability_pct(self) -> float | None:
        return 100.0 * self.online / self.known if self.known else None

    @property
    def loss_pct(self) -> float | None:
        return 100.0 * (self.sent - self.received) / self.sent if self.sent else None


class ResultRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def bulk_insert(self, rows: Sequence[dict[str, Any]]) -> None:
        """Insert many results; rows whose target was deleted meanwhile are dropped."""
        if not rows:
            return
        with self.db.session() as s:
            existing = set(s.scalars(select(MonitoringTarget.id)))
            rows = [r for r in rows if r["target_id"] in existing]
            if rows:
                s.execute(insert(MonitoringResult), rows)

    @staticmethod
    def _aggregates():
        r = MonitoringResult
        return (func.count(r.id), func.count(r.is_online), func.coalesce(func.sum(case((r.is_online.is_(True), 1), else_=0)), 0),
                func.coalesce(func.sum(r.sent), 0), func.coalesce(func.sum(r.received), 0),
                func.avg(r.response_time_ms), func.min(r.response_time_ms), func.max(r.response_time_ms),
                func.min(r.timestamp), func.max(r.timestamp))

    def summary(self, target_id: int, start: float, end: float) -> Summary:
        r = MonitoringResult
        with self.db.session() as s:
            return Summary(*s.execute(select(*self._aggregates()).where(
                r.target_id == target_id, r.timestamp.between(start, end))).one())

    def summaries(self, start: float, end: float) -> dict[int, Summary]:
        r = MonitoringResult
        with self.db.session() as s:
            rows = s.execute(select(r.target_id, *self._aggregates()).where(
                r.timestamp.between(start, end)).group_by(r.target_id))
            return {row[0]: Summary(*row[1:]) for row in rows}

    def series(self, target_id: int, start: float, end: float, max_points: int = 600) -> list[Bucket]:
        """Measurements averaged into at most ``max_points`` + 1 slices; empty slices are omitted."""
        r = MonitoringResult
        width = max((end - start) / max_points, 0.001)
        slot = cast((r.timestamp - start) / width, Integer)
        with self.db.session() as s:
            rows = s.execute(select(func.avg(r.timestamp), *self._aggregates()[:8]).where(
                r.target_id == target_id, r.timestamp.between(start, end)).group_by(slot).order_by(slot)).all()
        result = []
        for ts, count, known, online, sent, received, avg, low, high in rows:
            result.append(Bucket(ts, avg, low, high, 100.0 * (sent - received) / sent if sent else None,
                                 100.0 * online / known if known else None, count))
        return result

    def recent(self, target_id: int, limit: int = 200) -> list[MonitoringResult]:
        with self.db.session() as s:
            rows = s.scalars(select(MonitoringResult).where(MonitoringResult.target_id == target_id)
                             .order_by(MonitoringResult.timestamp.desc()).limit(limit))
            return list(rows)

    def response_times(self, target_id: int, start: float, end: float, limit: int = 50_000) -> list[float]:
        r = MonitoringResult
        with self.db.session() as s:
            return list(s.scalars(select(r.response_time_ms).where(
                r.target_id == target_id, r.timestamp.between(start, end), r.response_time_ms.is_not(None))
                .order_by(r.timestamp).limit(limit)))


class EventRepository(Repository[NetworkEvent]):
    model = NetworkEvent

    def search(self, start: float = 0, end: float | None = None, device_id: int | None = None,
               types: Iterable[str] | None = None, text: str = "", limit: int = 1000) -> list[NetworkEvent]:
        query = select(NetworkEvent).where(NetworkEvent.timestamp.between(start, end or time.time() + 1))
        if device_id is not None:
            query = query.where(NetworkEvent.device_id == device_id)
        if types is not None:
            query = query.where(NetworkEvent.event_type.in_(list(types)))
        if text:
            query = query.where(or_(NetworkEvent.description.contains(text, autoescape=True),
                                    NetworkEvent.event_type.contains(text, autoescape=True)))
        with self.db.session() as s:
            return list(s.scalars(query.order_by(NetworkEvent.timestamp.desc()).limit(limit)))


class ScanRepository(Repository[ScanRecord]):
    model = ScanRecord

    def record(self, scan_type: str, target: str, started_at: float, status: str, summary: str,
               results: list[dict[str, Any]]) -> ScanRecord:
        return self.add(ScanRecord(scan_type=scan_type, target_range=target, started_at=started_at,
                                   completed_at=time.time(), status=status, results_summary=summary,
                                   results_json=json.dumps(results)))

    def recent(self, scan_type: str | None = None, start: float = 0, end: float | None = None,
               limit: int = 200) -> list[ScanRecord]:
        query = select(ScanRecord).where(ScanRecord.started_at.between(start, end or time.time() + 1))
        if scan_type:
            query = query.where(ScanRecord.scan_type == scan_type)
        with self.db.session() as s:
            return list(s.scalars(query.order_by(ScanRecord.started_at.desc()).limit(limit)))


class AlertRepository(Repository[AlertRecord]):
    model = AlertRecord

    def recent(self, only_active: bool = False, start: float = 0, end: float | None = None,
               limit: int = 500) -> list[AlertRecord]:
        query = select(AlertRecord).where(AlertRecord.created_at.between(start, end or time.time() + 1))
        if only_active:
            query = query.where(AlertRecord.acknowledged_at.is_(None))
        with self.db.session() as s:
            return list(s.scalars(query.order_by(AlertRecord.created_at.desc()).limit(limit)))

    def active_count(self) -> int:
        with self.db.session() as s:
            return s.scalar(select(func.count(AlertRecord.id)).where(AlertRecord.acknowledged_at.is_(None))) or 0

    def acknowledge(self, ids: Iterable[int] | None = None) -> None:
        query = update(AlertRecord).where(AlertRecord.acknowledged_at.is_(None))
        if ids is not None:
            query = query.where(AlertRecord.id.in_(list(ids)))
        with self.db.session() as s:
            s.execute(query.values(acknowledged_at=time.time()))


class AlertRuleRepository(Repository[AlertRule]):
    model = AlertRule


class OutageRepository(Repository[Outage]):
    model = Outage

    def between(self, start: float, end: float) -> list[Outage]:
        """Outages overlapping the period, newest first."""
        with self.db.session() as s:
            return list(s.scalars(select(Outage).where(
                Outage.started_at <= end, or_(Outage.ended_at.is_(None), Outage.ended_at >= start))
                .order_by(Outage.started_at.desc())))

    def close_stale(self, last_active: float | None) -> int:
        """Close outages left open by a previous run; their true end is unknown."""
        with self.db.session() as s:
            rows = list(s.scalars(select(Outage).where(Outage.ended_at.is_(None))))
            for row in rows:
                row.ended_at = max(row.started_at, last_active or row.started_at)
                row.end_uncertain = True
            return len(rows)


class SessionRepository(Repository[MonitoringSession]):
    model = MonitoringSession

    def last_active(self) -> float | None:
        with self.db.session() as s:
            return s.scalar(select(func.max(MonitoringSession.last_active_at)))

    def periods(self, start: float, end: float) -> list[tuple[float, float]]:
        with self.db.session() as s:
            rows = s.scalars(select(MonitoringSession).where(
                MonitoringSession.started_at <= end, MonitoringSession.last_active_at >= start))
            return [(max(r.started_at, start), min(r.last_active_at, end)) for r in rows]


class TrafficRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def interface_id(self, name: str, mac: str, ip: str, kind: str) -> int:
        values = {"mac_address": mac, "ip_address": ip, "interface_type": kind}
        with self.db.session() as s:
            return s.scalar(sqlite_insert(NetworkInterface).values(interface_name=name, **values)
                            .on_conflict_do_update(index_elements=["interface_name"], set_=values)
                            .returning(NetworkInterface.id))

    def interfaces(self) -> list[NetworkInterface]:
        with self.db.session() as s:
            return list(s.scalars(select(NetworkInterface).order_by(NetworkInterface.interface_name)))

    def bulk_insert(self, rows: Sequence[dict[str, Any]]) -> None:
        if rows:
            with self.db.session() as s:
                s.execute(insert(TrafficStatistic), list(rows))

    def series(self, interface_id: int, start: float, end: float, max_points: int = 600) -> list[tuple[float, float, float]]:
        """(timestamp, received bytes/s, sent bytes/s) per time slice."""
        t = TrafficStatistic
        width = max((end - start) / max_points, 0.001)
        slot = cast((t.timestamp - start) / width, Integer)
        with self.db.session() as s:
            rows = s.execute(select(func.avg(t.timestamp), func.sum(t.bytes_received), func.sum(t.bytes_sent),
                                    func.sum(t.period_s)).where(t.interface_id == interface_id,
                                                                t.timestamp.between(start, end))
                             .group_by(slot).order_by(slot)).all()
        return [(ts, rx / period, tx / period) for ts, rx, tx, period in rows if period]

    def totals(self, start: float, end: float) -> list[dict[str, Any]]:
        t = TrafficStatistic
        with self.db.session() as s:
            rows = s.execute(select(NetworkInterface.interface_name, func.sum(t.bytes_received), func.sum(t.bytes_sent),
                                    func.sum(t.packets_received), func.sum(t.packets_sent), func.sum(t.errors),
                                    func.sum(t.dropped), func.max(t.bytes_received / t.period_s),
                                    func.max(t.bytes_sent / t.period_s))
                             .join(NetworkInterface, NetworkInterface.id == t.interface_id)
                             .where(t.timestamp.between(start, end)).group_by(t.interface_id)).all()
        keys = ("interface", "bytes_received", "bytes_sent", "packets_received", "packets_sent", "errors",
                "dropped", "peak_rx_bps", "peak_tx_bps")
        return [dict(zip(keys, row, strict=True)) for row in rows]


class PingSessionRepository(Repository[PingSession]):
    model = PingSession

    def recent(self, limit: int = 200) -> list[PingSession]:
        with self.db.session() as s:
            return list(s.scalars(select(PingSession).order_by(PingSession.started_at.desc()).limit(limit)))


class ScanProfileRepository(Repository[ScanProfile]):
    model = ScanProfile

    def save(self, name: str, config: dict[str, Any]) -> None:
        text = json.dumps(config)
        with self.db.session() as s:
            s.execute(sqlite_insert(ScanProfile).values(name=name, config_json=text)
                      .on_conflict_do_update(index_elements=["name"], set_={"config_json": text}))


class TopologyRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def links(self) -> list[TopologyLink]:
        with self.db.session() as s:
            return list(s.scalars(select(TopologyLink)))

    def add_link(self, a: str, b: str, kind: str = "manual", label: str = "") -> None:
        source, target = sorted((a, b))
        if source == target:
            raise ValueError("A device cannot be linked to itself.")
        with self.db.session() as s:
            s.execute(sqlite_insert(TopologyLink).values(source=source, target=target, kind=kind, label=label)
                      .on_conflict_do_update(index_elements=["source", "target"], set_={"kind": kind, "label": label}))

    def delete_link(self, a: str, b: str) -> None:
        source, target = sorted((a, b))
        with self.db.session() as s:
            s.execute(delete(TopologyLink).where(TopologyLink.source == source, TopologyLink.target == target))

    def remove_node(self, key: str) -> None:
        with self.db.session() as s:
            s.execute(delete(TopologyLink).where(or_(TopologyLink.source == key, TopologyLink.target == key)))
            s.execute(delete(TopologyPosition).where(TopologyPosition.node_key == key))

    def positions(self) -> dict[str, tuple[float, float]]:
        with self.db.session() as s:
            return {p.node_key: (p.x, p.y) for p in s.scalars(select(TopologyPosition))}

    def save_positions(self, positions: dict[str, tuple[float, float]]) -> None:
        with self.db.session() as s:
            s.execute(delete(TopologyPosition))
            s.add_all(TopologyPosition(node_key=k, x=x, y=y) for k, (x, y) in positions.items())


class IntegrationRepository(Repository[IntegrationProfile]):
    model = IntegrationProfile

    def of_kind(self, kind: str) -> list[IntegrationProfile]:
        with self.db.session() as s:
            return list(s.scalars(select(IntegrationProfile).where(IntegrationProfile.kind == kind)
                                  .order_by(IntegrationProfile.name)))


class SettingRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def load(self) -> dict[str, str]:
        with self.db.session() as s:
            return {row.key: row.value for row in s.scalars(select(Setting))}

    def save(self, values: dict[str, str]) -> None:
        with self.db.session() as s:
            for key, value in values.items():
                s.merge(Setting(key=key, value=value))


class RetentionRepository:
    _BATCH = 20_000

    def __init__(self, db: Database) -> None:
        self.db = db

    def purge(self, results_before: float, traffic_before: float, events_before: float) -> int:
        """Delete expired rows in short transactions so that writers are not blocked."""
        rules = ((MonitoringResult, MonitoringResult.timestamp, results_before),
                 (TrafficStatistic, TrafficStatistic.timestamp, traffic_before),
                 (NetworkEvent, NetworkEvent.timestamp, events_before),
                 (AlertRecord, AlertRecord.created_at, events_before),
                 (Outage, Outage.ended_at, events_before),
                 (ScanRecord, ScanRecord.started_at, events_before),
                 (PingSession, PingSession.started_at, events_before),
                 (MonitoringSession, MonitoringSession.last_active_at, events_before))
        removed = 0
        for model, column, limit in rules:
            while True:
                with self.db.session() as s:
                    ids = select(model.id).where(column < limit).limit(self._BATCH)
                    count = s.execute(delete(model).where(model.id.in_(ids)),
                                      execution_options={"synchronize_session": False}).rowcount
                removed += count
                if count < self._BATCH:
                    break
        return removed


class Repositories:
    """One instance of every repository."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.devices = DeviceRepository(db)
        self.targets = TargetRepository(db)
        self.results = ResultRepository(db)
        self.events = EventRepository(db)
        self.scans = ScanRepository(db)
        self.alerts = AlertRepository(db)
        self.alert_rules = AlertRuleRepository(db)
        self.outages = OutageRepository(db)
        self.sessions = SessionRepository(db)
        self.traffic = TrafficRepository(db)
        self.pings = PingSessionRepository(db)
        self.scan_profiles = ScanProfileRepository(db)
        self.topology = TopologyRepository(db)
        self.integrations = IntegrationRepository(db)
        self.settings = SettingRepository(db)
        self.retention = RetentionRepository(db)
