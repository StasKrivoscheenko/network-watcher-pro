"""Read-only SNMP v2c / v3 polling. Needs the optional ``pysnmp`` package."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from app.core.dependency_manager import has


class SnmpError(Exception):
    """The poll failed; the message never contains credentials."""


@dataclass(frozen=True)
class SnmpConfig:
    host: str
    port: int = 161
    version: str = "2c"  # 2c | 3
    community: str = field(default="", repr=False)
    username: str = ""
    auth_protocol: str = "SHA256"
    auth_key: str = field(default="", repr=False)
    priv_protocol: str = "AES128"
    priv_key: str = field(default="", repr=False)
    timeout_s: float = 2.0
    retries: int = 1


AUTH_PROTOCOLS = {"MD5": "USM_AUTH_HMAC96_MD5", "SHA": "USM_AUTH_HMAC96_SHA", "SHA256": "USM_AUTH_HMAC192_SHA256",
                  "SHA512": "USM_AUTH_HMAC384_SHA512"}
PRIV_PROTOCOLS = {"DES": "USM_PRIV_CBC56_DES", "AES128": "USM_PRIV_CFB128_AES", "AES256": "USM_PRIV_CFB256_AES"}

_SYSTEM = {"description": "1.3.6.1.2.1.1.1.0", "uptime": "1.3.6.1.2.1.1.3.0", "contact": "1.3.6.1.2.1.1.4.0",
           "name": "1.3.6.1.2.1.1.5.0", "location": "1.3.6.1.2.1.1.6.0"}
_IF = "1.3.6.1.2.1.2.2.1"
_IFX = "1.3.6.1.2.1.31.1.1.1"
_CPU = "1.3.6.1.2.1.25.3.3.1.2"
_STORAGE = "1.3.6.1.2.1.25.2.3.1"
_RAM = "1.3.6.1.2.1.25.2.1.2"
_OPER = {1: "Up", 2: "Down", 3: "Testing", 4: "Unknown", 5: "Dormant", 6: "Not present", 7: "Lower layer down"}


@dataclass(frozen=True)
class SnmpInterface:
    index: int
    name: str
    status: str
    speed_bps: int | None
    in_octets: int | None
    out_octets: int | None
    in_errors: int | None
    out_errors: int | None
    counter_bits: int = 32


@dataclass(frozen=True)
class SnmpSnapshot:
    timestamp: float
    system: dict[str, str]
    uptime_s: float | None
    interfaces: list[SnmpInterface]
    cpu_pct: float | None  # None: not offered by the device
    memory_used: int | None
    memory_total: int | None


def rates(old: SnmpSnapshot, new: SnmpSnapshot) -> dict[int, tuple[float, float]]:
    """Interface throughput (in, out) in bytes per second. Handles counter wrap and device restarts."""
    seconds = new.timestamp - old.timestamp
    restarted = old.uptime_s is not None and new.uptime_s is not None and new.uptime_s < old.uptime_s
    if seconds <= 0 or restarted:
        return {}
    before = {i.index: i for i in old.interfaces}
    result = {}
    for item in new.interfaces:
        previous = before.get(item.index)
        if previous is None or None in (item.in_octets, item.out_octets, previous.in_octets, previous.out_octets):
            continue
        modulus = 2 ** item.counter_bits
        result[item.index] = ((item.in_octets - previous.in_octets) % modulus / seconds,
                              (item.out_octets - previous.out_octets) % modulus / seconds)
    return result


def poll(config: SnmpConfig) -> SnmpSnapshot:
    """Read all supported metrics. Blocking; call from a worker thread."""
    if not has("snmp"):
        raise SnmpError("SNMP needs the optional Python package 'pysnmp'. ICMP and TCP monitoring work without it.")
    if config.version == "2c" and not config.community:
        raise SnmpError("Enter the community string.")
    if config.version == "3" and not config.username:
        raise SnmpError("Enter the SNMP v3 user name.")
    if config.version == "3" and config.priv_key and not config.auth_key:
        raise SnmpError("SNMP v3 privacy needs an authentication key as well.")
    return asyncio.run(_poll(config))


async def _poll(c: SnmpConfig) -> SnmpSnapshot:
    import pysnmp.hlapi.v3arch.asyncio as api

    if c.version == "2c":
        auth = api.CommunityData(c.community, mpModel=1)
    else:
        options = {}
        if c.auth_key:
            options |= {"authKey": c.auth_key, "authProtocol": getattr(api, AUTH_PROTOCOLS[c.auth_protocol])}
        if c.priv_key:
            options |= {"privKey": c.priv_key, "privProtocol": getattr(api, PRIV_PROTOCOLS[c.priv_protocol])}
        auth = api.UsmUserData(c.username, **options)
    engine = api.SnmpEngine()
    try:
        transport_type = api.Udp6TransportTarget if ":" in c.host else api.UdpTransportTarget
        transport = await transport_type.create((c.host, c.port), timeout=c.timeout_s, retries=c.retries)

        def check(indication, status) -> None:
            if indication:
                raise SnmpError(f"No valid SNMP answer: {indication}. Check the address, version and credentials.")
            if status:
                raise SnmpError(f"The device reported an error: {status.prettyPrint()}")

        async def walk(oid: str) -> dict[str, object]:
            rows: dict[str, object] = {}
            async for indication, status, _index, binds in api.bulk_walk_cmd(
                    engine, auth, transport, api.ContextData(), 0, 25, api.ObjectType(api.ObjectIdentity(oid)),
                    lookupMib=False, lexicographicMode=False):
                check(indication, status)
                for name, value in binds:
                    text = str(name)
                    if text.startswith(oid + ".") and value.__class__.__name__ not in ("EndOfMibView", "NoSuchObject", "NoSuchInstance"):
                        rows[text[len(oid) + 1:]] = value
                if len(rows) > 10_000:
                    break
            return rows

        indication, status, _index, binds = await api.get_cmd(
            engine, auth, transport, api.ContextData(), *(api.ObjectType(api.ObjectIdentity(o)) for o in _SYSTEM.values()),
            lookupMib=False)
        check(indication, status)
        now = time.time()
        system, uptime = {}, None
        for key, (_name, value) in zip(_SYSTEM, binds, strict=True):
            if value.__class__.__name__ in ("NoSuchObject", "NoSuchInstance"):
                continue
            if key == "uptime":
                uptime = int(value) / 100
            else:
                system[key] = _text(value)

        columns = {n: await walk(f"{_IF}.{n}") for n in (2, 5, 8, 10, 14, 16, 20)}
        extended = {n: await walk(f"{_IFX}.{n}") for n in (1, 6, 10, 15)}
        interfaces = [_interface(index, columns, extended) for index in columns[2]]
        load = [int(v) for v in (await walk(_CPU)).values()]
        used, total = _memory({n: await walk(f"{_STORAGE}.{n}") for n in (2, 4, 5, 6)})
        return SnmpSnapshot(now, system, uptime, interfaces, sum(load) / len(load) if load else None, used, total)
    finally:
        engine.close_dispatcher()


def _text(value) -> str:
    raw = bytes(value).rstrip(b"\0")
    try:
        return raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        return raw.decode("latin-1").strip()


def _interface(index: str, columns: dict, extended: dict) -> SnmpInterface:
    def number(table: dict, column: int) -> int | None:
        value = table[column].get(index)
        return int(value) if value is not None else None

    wide_in, wide_out, fast = number(extended, 6), number(extended, 10), number(extended, 15)
    wide = wide_in is not None and wide_out is not None
    name = extended[1].get(index) or columns[2][index]
    return SnmpInterface(
        int(index), _text(name), _OPER.get(number(columns, 8) or 4, "Unknown"),
        fast * 1_000_000 if fast else number(columns, 5), wide_in if wide else number(columns, 10),
        wide_out if wide else number(columns, 16), number(columns, 14), number(columns, 20), 64 if wide else 32)


def _memory(storage: dict) -> tuple[int | None, int | None]:
    for index, kind in storage[2].items():
        if str(kind).lstrip(".") == _RAM and all(index in storage[n] for n in (4, 5, 6)):
            unit = int(storage[4][index])
            return int(storage[6][index]) * unit, int(storage[5][index]) * unit
    return None, None
