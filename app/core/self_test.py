"""``--self-test FILE``: checks the installed program on this computer without contacting other hosts."""

from __future__ import annotations

import json
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from app import __version__


def _database(folder: Path) -> str:
    from app.database.database import Database
    from app.database.repositories import Repositories

    db = Database(folder / "check.db")
    try:
        return f"{len(Repositories(db).targets.all())} targets"
    finally:
        db.close()


def _icmp(_folder: Path) -> str:
    from app.network.icmp_monitor import ping_once

    reply = ping_once("127.0.0.1", timeout_ms=1000)
    if not reply.ok:
        raise RuntimeError(reply.message)
    return "loopback answers"


def _interfaces(_folder: Path) -> str:
    from app.network.interface_manager import list_interfaces
    from app.network.routing_table import list_routes

    return f"{len(list_interfaces())} interfaces, {len(list_routes())} routes"


def _vendors(_folder: Path) -> str:
    from app.network.vendor_lookup import lookup_vendor

    vendor = lookup_vendor("00:00:0C:00:00:01")
    if not vendor:
        raise RuntimeError("vendor database is missing")
    return vendor


def _snmp(_folder: Path) -> str:
    from app.integrations.snmp.snmp_client import SnmpConfig, SnmpError, poll

    try:
        poll(SnmpConfig("127.0.0.1", 9, "2c", "check", timeout_s=0.5))
    except SnmpError as exc:
        if "before timeout" not in str(exc):  # nothing listens there, so a timeout proves that the engine sent a request
            raise
    return "engine works"


def _ssh(folder: Path) -> str:
    from app.integrations.ssh.ssh_client import PRESETS, SshConfig, SshError, run_preset

    try:
        run_preset(SshConfig("127.0.0.1", "check", port=9, timeout_s=1), next(iter(PRESETS)), folder / "hosts")
    except SshError as exc:
        if not str(exc).startswith("SSH connection failed"):
            raise
    return "client works"


def _pdf(folder: Path) -> str:
    from app.services.export_service import export_report
    from app.services.report_service import Report

    now = time.time()
    export_report(Report("check", "Check", now - 60, now, [], ["Self test"], [], []), folder / "check.pdf")
    if not (folder / "check.pdf").read_bytes().startswith(b"%PDF"):
        raise RuntimeError("no PDF was written")
    return "written"


CHECKS: dict[str, Callable[[Path], str]] = {"database": _database, "icmp": _icmp, "interfaces": _interfaces, "vendor database": _vendors, "snmp": _snmp, "ssh": _ssh, "pdf export": _pdf}


def run(output: Path) -> int:
    results: dict[str, dict[str, object]] = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        for name, check in CHECKS.items():
            try:
                results[name] = {"ok": True, "detail": check(Path(folder))}
            except Exception as exc:  # every failure belongs in the result file
                results[name] = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
    output.write_text(json.dumps({"version": __version__, "python": sys.version.split()[0], "frozen": bool(getattr(sys, "frozen", False)), "checks": results}, indent=2), encoding="utf-8")
    return 0 if all(r["ok"] for r in results.values()) else 1
