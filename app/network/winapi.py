"""ctypes bindings for the Windows IP Helper API.

These calls need no administrator rights and, unlike the output of ``ping`` or ``ipconfig``,
do not depend on the display language of Windows.
"""

from __future__ import annotations

import ctypes
import ipaddress
import socket
import struct
from ctypes import POINTER, Structure, byref, c_char_p, c_int, c_ubyte, c_uint64, c_ulong, c_ushort, c_void_p, c_wchar_p
from dataclasses import dataclass, field

iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)

NO_ERROR = 0
ERROR_BUFFER_OVERFLOW = 111
ERROR_NOT_FOUND = 1168
IP_REQ_TIMED_OUT = 11010
IP_TTL_EXPIRED_TRANSIT = 11013
IP_TTL_EXPIRED_REASSEM = 11014
UNREACHABLE_CODES = {11002, 11003, 11004, 11005, 11040, 11041, 11042, 11043, 11044, 11045}
INVALID_HANDLE = c_void_p(-1).value


def error_text(code: int) -> str:
    known = {11001: "Reply buffer too small", 11002: "Destination network unreachable",
             11003: "Destination host unreachable", 11004: "Destination protocol unreachable",
             11005: "Destination port unreachable", 11006: "No local resources", 11009: "Packet too big",
             11010: "Request timed out", 11013: "TTL expired in transit", 11018: "Bad destination",
             11050: "General failure: no usable local network path", 5: "Access denied",
             1231: "Network unreachable: no local route", 1232: "Host unreachable: no local route",
             1214: "Invalid network name", 87: "Invalid parameter"}
    return known.get(code) or ctypes.FormatError(code).strip() or f"Windows error {code}"


# --- socket addresses -------------------------------------------------------------------------

def _decode_sockaddr(raw: bytes) -> str:
    """Address text for a SOCKADDR_IN / SOCKADDR_IN6 image, with a scope id for link-local IPv6."""
    family = struct.unpack_from("<H", raw)[0]
    if family == socket.AF_INET:
        return str(ipaddress.IPv4Address(raw[4:8]))
    if family == socket.AF_INET6:
        address = ipaddress.IPv6Address(raw[8:24])
        scope = struct.unpack_from("<I", raw, 24)[0]
        return f"{address}%{scope}" if scope and address.is_link_local else str(address)
    return ""


def _encode_sockaddr6(address: str) -> bytes:
    parsed = ipaddress.IPv6Address(address)
    scope = int(parsed.scope_id) if parsed.scope_id and parsed.scope_id.isdigit() else 0
    return struct.pack("<HHI", socket.AF_INET6, 0, 0) + parsed.packed + struct.pack("<I", scope)


class _SocketAddress(Structure):
    _fields_ = [("sockaddr", c_void_p), ("length", c_int)]

    def text(self) -> str:
        if not self.sockaddr or self.length < 16:
            return ""
        return _decode_sockaddr(ctypes.string_at(self.sockaddr, self.length))


# --- adapters ---------------------------------------------------------------------------------

class _AddressNode(Structure):
    """Common head of the DNS server and gateway list entries."""


_AddressNode._fields_ = [("header", c_uint64), ("next", POINTER(_AddressNode)), ("address", _SocketAddress)]


class _UnicastNode(Structure):
    pass


_UnicastNode._fields_ = [("header", c_uint64), ("next", POINTER(_UnicastNode)), ("address", _SocketAddress),
                         ("prefix_origin", c_int), ("suffix_origin", c_int), ("dad_state", c_int),
                         ("valid", c_ulong), ("preferred", c_ulong), ("lease", c_ulong), ("prefix_length", c_ubyte)]


class _Adapter(Structure):
    pass


_Adapter._fields_ = [
    ("length", c_ulong), ("if_index", c_ulong), ("next", POINTER(_Adapter)), ("adapter_name", c_char_p),
    ("unicast", POINTER(_UnicastNode)), ("anycast", c_void_p), ("multicast", c_void_p),
    ("dns", POINTER(_AddressNode)), ("dns_suffix", c_wchar_p), ("description", c_wchar_p),
    ("friendly_name", c_wchar_p), ("mac", c_ubyte * 8), ("mac_length", c_ulong), ("flags", c_ulong),
    ("mtu", c_ulong), ("if_type", c_ulong), ("oper_status", c_int), ("ipv6_if_index", c_ulong),
    ("zones", c_ulong * 16), ("prefix", c_void_p), ("tx_speed", c_uint64), ("rx_speed", c_uint64),
    ("wins", c_void_p), ("gateway", POINTER(_AddressNode)), ("ipv4_metric", c_ulong), ("ipv6_metric", c_ulong),
]


@dataclass(frozen=True)
class AdapterInfo:
    index: int
    ipv6_index: int
    name: str
    description: str
    mac: str
    mtu: int
    if_type: int
    is_up: bool
    speed_bps: int
    addresses: list[tuple[str, int]] = field(default_factory=list)
    gateways: list[str] = field(default_factory=list)
    dns_servers: list[str] = field(default_factory=list)
    ipv4_metric: int = 0
    ipv6_metric: int = 0


def _walk(node):
    while node:
        yield node.contents
        node = node.contents.next


def format_mac(raw: bytes) -> str:
    return ":".join(f"{b:02X}" for b in raw)


def get_adapters() -> list[AdapterInfo]:
    flags = 0x2 | 0x4 | 0x80  # skip anycast, skip multicast, include gateways
    size = c_ulong(64 * 1024)
    for _ in range(4):
        buffer = ctypes.create_string_buffer(size.value)
        status = iphlpapi.GetAdaptersAddresses(0, flags, None, buffer, byref(size))
        if status != ERROR_BUFFER_OVERFLOW:
            break
    if status != NO_ERROR:
        raise OSError(status, f"GetAdaptersAddresses: {error_text(status)}")
    result = []
    for a in _walk(ctypes.cast(buffer, POINTER(_Adapter))):
        speed = a.rx_speed if a.rx_speed not in (0, 2**64 - 1) else 0
        dns = [t for t in (n.address.text() for n in _walk(a.dns)) if t and not t.startswith("fec0:")]
        result.append(AdapterInfo(
            a.if_index, a.ipv6_if_index, a.friendly_name or "", a.description or "",
            format_mac(bytes(a.mac[:a.mac_length])), 0 if a.mtu == 0xFFFFFFFF else a.mtu, a.if_type,
            a.oper_status == 1, speed,
            [(n.address.text(), n.prefix_length) for n in _walk(a.unicast) if n.address.text()],
            [t for t in (n.address.text() for n in _walk(a.gateway)) if t], dns, a.ipv4_metric, a.ipv6_metric))
    return result


# --- routing and neighbour tables -------------------------------------------------------------

class _RouteRow(Structure):
    _fields_ = [("luid", c_uint64), ("if_index", c_ulong), ("dest", c_ubyte * 28), ("prefix_length", c_ubyte),
                ("pad", c_ubyte * 3), ("next_hop", c_ubyte * 28), ("site_prefix", c_ubyte), ("pad2", c_ubyte * 3),
                ("valid", c_ulong), ("preferred", c_ulong), ("metric", c_ulong), ("protocol", c_ulong),
                ("loopback", c_ubyte), ("autoconf", c_ubyte), ("publish", c_ubyte), ("immortal", c_ubyte),
                ("age", c_ulong), ("origin", c_ulong)]


class _NeighborRow(Structure):
    _fields_ = [("address", c_ubyte * 28), ("if_index", c_ulong), ("luid", c_uint64), ("mac", c_ubyte * 32),
                ("mac_length", c_ulong), ("state", c_ulong), ("flags", c_ubyte), ("pad", c_ubyte * 3),
                ("reachability", c_ulong)]


@dataclass(frozen=True)
class RawRoute:
    if_index: int
    destination: str
    prefix_length: int
    next_hop: str
    metric: int
    protocol: int


@dataclass(frozen=True)
class Neighbor:
    address: str
    if_index: int
    mac: str
    state: int  # 0 unreachable, 1 incomplete, 2 probe, 3 delay, 4 stale, 5 reachable, 6 permanent


def _read_table(function, row_type):
    pointer = c_void_p()
    status = function(0, byref(pointer))
    if status == ERROR_NOT_FOUND:
        return []
    if status != NO_ERROR:
        raise OSError(status, f"{function.__name__}: {error_text(status)}")
    try:
        count = c_ulong.from_address(pointer.value).value
        raw = ctypes.string_at(pointer.value + 8, count * ctypes.sizeof(row_type))
        return list((row_type * count).from_buffer_copy(raw)) if count else []
    finally:
        iphlpapi.FreeMibTable(pointer)


iphlpapi.FreeMibTable.argtypes = [c_void_p]
iphlpapi.FreeMibTable.restype = None


def get_routes() -> list[RawRoute]:
    return [RawRoute(r.if_index, _decode_sockaddr(bytes(r.dest)), r.prefix_length,
                     _decode_sockaddr(bytes(r.next_hop)), r.metric, r.protocol)
            for r in _read_table(iphlpapi.GetIpForwardTable2, _RouteRow)]


def get_neighbors() -> list[Neighbor]:
    return [Neighbor(_decode_sockaddr(bytes(r.address)), r.if_index, format_mac(bytes(r.mac[:r.mac_length])), r.state)
            for r in _read_table(iphlpapi.GetIpNetTable2, _NeighborRow)]


def send_arp(address: str) -> str | None:
    """MAC address of an on-link IPv4 host, or None. May answer from the ARP cache."""
    target = struct.unpack("<I", socket.inet_aton(address))[0]
    buffer = (c_ubyte * 8)()
    length = c_ulong(6)
    status = iphlpapi.SendARP(c_ulong(target), c_ulong(0), buffer, byref(length))
    if status != NO_ERROR or length.value != 6 or not any(buffer[:6]):
        return None
    return format_mac(bytes(buffer[:6]))


# --- ICMP -------------------------------------------------------------------------------------

class _IpOptions(Structure):
    _fields_ = [("ttl", c_ubyte), ("tos", c_ubyte), ("flags", c_ubyte), ("size", c_ubyte), ("data", c_void_p)]


class _EchoReply(Structure):
    _fields_ = [("address", c_ubyte * 4), ("status", c_ulong), ("rtt", c_ulong), ("data_size", c_ushort),
                ("reserved", c_ushort), ("data", c_void_p), ("options", _IpOptions)]


class _EchoReply6(Structure):
    _fields_ = [("address", c_ubyte * 26), ("pad", c_ubyte * 2), ("status", c_ulong), ("rtt", c_ulong)]


for _name in ("IcmpCreateFile", "Icmp6CreateFile"):
    getattr(iphlpapi, _name).restype = c_void_p
iphlpapi.IcmpCloseHandle.argtypes = [c_void_p]
iphlpapi.IcmpSendEcho.argtypes = [c_void_p, c_ulong, c_void_p, c_ushort, POINTER(_IpOptions), c_void_p, c_ulong, c_ulong]
iphlpapi.IcmpSendEcho.restype = c_ulong
iphlpapi.Icmp6SendEcho2.argtypes = [c_void_p, c_void_p, c_void_p, c_void_p, c_char_p, c_char_p, c_void_p, c_ushort,
                                    POINTER(_IpOptions), c_void_p, c_ulong, c_ulong]
iphlpapi.Icmp6SendEcho2.restype = c_ulong


@dataclass(frozen=True)
class EchoResult:
    status: int  # 0 on success, otherwise an IP_STATUS or Win32 code
    responder: str
    rtt_ms: int
    ttl: int | None


def icmp_echo(address: str, timeout_ms: int, payload_size: int = 32, ttl: int = 128) -> EchoResult:
    """Send one echo request and wait for the answer. ``address`` must be an IP literal."""
    v6 = ":" in address
    handle = iphlpapi.Icmp6CreateFile() if v6 else iphlpapi.IcmpCreateFile()
    if not handle or handle == INVALID_HANDLE:
        return EchoResult(ctypes.get_last_error() or 11050, "", 0, None)
    try:
        payload = (b"abcdefghijklmnopqrstuvw" * (payload_size // 23 + 1))[:payload_size]
        options = _IpOptions(ttl=ttl)
        size = 256 + payload_size + 64
        reply_buffer = ctypes.create_string_buffer(size)
        if v6:
            source = struct.pack("<HHI16sI", socket.AF_INET6, 0, 0, bytes(16), 0)
            count = iphlpapi.Icmp6SendEcho2(handle, None, None, None, source, _encode_sockaddr6(address), payload,
                                            payload_size, byref(options), reply_buffer, size, timeout_ms)
        else:
            target = struct.unpack("<I", socket.inet_aton(address))[0]
            count = iphlpapi.IcmpSendEcho(handle, target, payload, payload_size, byref(options), reply_buffer,
                                          size, timeout_ms)
        if not count:
            return EchoResult(ctypes.get_last_error() or IP_REQ_TIMED_OUT, "", 0, None)
        if v6:
            reply6 = _EchoReply6.from_buffer_copy(reply_buffer.raw[:ctypes.sizeof(_EchoReply6)])
            return EchoResult(reply6.status, str(ipaddress.IPv6Address(bytes(reply6.address[6:22]))), reply6.rtt, None)
        reply = _EchoReply.from_buffer_copy(reply_buffer.raw[:ctypes.sizeof(_EchoReply)])
        return EchoResult(reply.status, str(ipaddress.IPv4Address(bytes(reply.address))), reply.rtt, reply.options.ttl)
    finally:
        iphlpapi.IcmpCloseHandle(handle)
