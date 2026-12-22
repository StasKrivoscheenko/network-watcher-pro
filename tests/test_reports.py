import csv
import json
import time

import pytest

from app.database.models import Device, MonitoringSession, MonitoringTarget, Outage
from app.services.charts import Chart, nice_ceiling, segments, to_svg
from app.services.export_service import export_report, write_table
from app.services.formatting import bitrate, duration, pct, size
from app.services.report_service import REPORT_TYPES, ReportService
from tests.test_database import row


@pytest.fixture
def service(repos):
    now = time.time()
    device = repos.devices.add(Device(ip_address="10.0.0.1", hostname="<b>=cmd|x</b>", is_critical=True))
    t = repos.targets.add(MonitoringTarget(device_id=device.id, name="nas", target_address="10.0.0.1"))
    e = repos.targets.add(MonitoringTarget(name="ext", role="external", target_address="192.0.2.1"))
    repos.results.bulk_insert([row(t.id, now - 100 + i, i % 4 != 0) for i in range(100)] + [row(e.id, now - 100 + i) for i in range(100)])
    repos.sessions.add(MonitoringSession(started_at=now - 100, last_active_at=now))
    repos.outages.add(Outage(kind="Internet outage", started_at=now - 50, ended_at=now - 40))
    i = repos.traffic.interface_id("eth", "", "", "Ethernet")
    repos.traffic.bulk_insert([dict(interface_id=i, timestamp=now - 10 + n, period_s=1, bytes_received=1000, bytes_sent=10, packets_received=1, packets_sent=1) for n in range(5)])
    repos.scans.record("ports", "10.0.0.1", now - 5, "Completed", "", [dict(ip="10.0.0.1", port=23, protocol="TCP", service="Telnet", status="Open", response_ms=1.0, detail="")])
    repos.scans.record("dns", "x.test", now - 5, "Completed", "", [dict(query="x.test", record_type="A", server="1.1.1.1", status="NXDOMAIN", records=[], response_ms=3.0, error="missing")])
    return ReportService(repos)


@pytest.mark.parametrize("kind", REPORT_TYPES)
@pytest.mark.parametrize("empty", [False, True])
def test_every_report_exports(service, tmp_path, kind, empty):
    end = 1000.0 if empty else time.time() + 1
    report = service.build(kind, end - 600, end)
    for suffix in ("csv", "json", "html"):
        path = tmp_path / f"r.{suffix}"
        export_report(report, path)
        assert path.stat().st_size > 100
    assert json.loads((tmp_path / "r.json").read_text("utf-8"))["title"] == REPORT_TYPES[kind]
    assert "<b>=cmd" not in (tmp_path / "r.html").read_text("utf-8")


def test_reports_contain_the_stored_measurements(service):
    now = time.time() + 1
    availability = service.build("availability", now - 600, now)
    assert availability.sections[0].rows[0][3:6] == ["100", "75.00%", "25"] and "nas" in availability.problems[0]
    internet = service.build("internet", now - 600, now)
    assert any("90.0" in s for s in internet.summary) and "Internet outage" in internet.problems[0]
    assert "Telnet" in service.build("ports", now - 600, now).problems[0]
    assert service.build("traffic", now - 600, now).sections[0].rows[0][1] == size(5000)


def test_empty_period_claims_nothing(service):
    report = service.build("internet", 0, 100)
    assert "–" in " ".join(report.summary) and report.problems == []
    with pytest.raises(ValueError):
        service.build("internet", 100, 0)


def test_pdf(service, tmp_path):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    export_report(service.build("internet", time.time() - 600, time.time() + 1), tmp_path / "r.pdf")
    data = (tmp_path / "r.pdf").read_bytes()
    assert data.startswith(b"%PDF") and len(data) > 5000 and app


def test_spreadsheet_formulas_are_neutralised(tmp_path):
    write_table(tmp_path / "t.csv", ["a", "b"], [["=HYPERLINK(1)", "-5"]])
    rows = list(csv.reader((tmp_path / "t.csv").open(encoding="utf-8-sig")))
    assert rows[1] == ["'=HYPERLINK(1)", "-5"]


def test_charts_show_gaps():
    points = [(0, 1.0), (1, 2.0), (2, None), (3, 1.0), (100, 1.0), (101, 2.0)]
    assert [len(s) for s in segments(points)] == [2, 1, 2]
    svg = to_svg(Chart("a<b", "ms", 0, 101, [("x", points), ("y", [])]))
    assert svg.count("<polyline") == 2 and "a&lt;b" in svg
    assert "No measurements" in to_svg(Chart("t", "ms", 0, 1, [("x", [])]))
    assert [nice_ceiling(v) for v in (0, 7, 23, 100)] == [1, 10, 25, 100]


def test_formatting():
    assert pct(99.9999, 2) == "99.99%" and pct(100) == "100.0%" and pct(None) == "–"
    assert size(1536) == "1.5 KB" and bitrate(125_000) == "1.0 Mbit/s" and duration(90_061) == "1d 1h 1m"


def test_self_test_passes_on_this_computer(tmp_path):
    import json

    from PySide6.QtWidgets import QApplication

    from app.core.self_test import run

    app = QApplication.instance() or QApplication([])
    code = run(tmp_path / "result.json")
    assert code == 0, json.loads((tmp_path / "result.json").read_text())
    assert app is not None
