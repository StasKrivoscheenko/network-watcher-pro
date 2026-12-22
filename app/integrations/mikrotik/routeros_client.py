"""Minimal RouterOS API client restricted to read-only commands."""

from __future__ import annotations

import socket
import ssl
from dataclasses import dataclass, field

READ_COMMANDS = {
    "System": "/system/resource/print",
    "Identity": "/system/identity/print",
    "Interfaces": "/interface/print",
    "IP addresses": "/ip/address/print",
    "Routes": "/ip/route/print",
    "ARP table": "/ip/arp/print",
    "Neighbours": "/ip/neighbor/print",
    "DHCP leases": "/ip/dhcp-server/lease/print",
}


class RouterOsError(Exception):
    """Connection, login or command failure; the message never contains credentials."""


@dataclass(frozen=True)
class RouterOsConfig:
    host: str
    username: str
    password: str = field(repr=False)
    port: int = 8729
    use_tls: bool = True
    verify_certificate: bool = True
    timeout_s: float = 5.0


def encode_length(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    if n < 0x4000:
        return (n | 0x8000).to_bytes(2, "big")
    if n < 0x200000:
        return (n | 0xC00000).to_bytes(3, "big")
    if n < 0x10000000:
        return (n | 0xE0000000).to_bytes(4, "big")
    return b"\xf0" + n.to_bytes(4, "big")


class RouterOsClient:
    """Context manager holding one authenticated API connection."""

    _MAX_WORD = 1_000_000

    def __init__(self, config: RouterOsConfig) -> None:
        self._config = config
        self._sock: socket.socket | None = None

    def __enter__(self) -> RouterOsClient:
        c = self._config
        try:
            sock = socket.create_connection((c.host, c.port), c.timeout_s)
            if c.use_tls:
                context = ssl.create_default_context()
                if not c.verify_certificate:
                    context.check_hostname = False
                    context.verify_mode = ssl.CERT_NONE
                try:
                    sock = context.wrap_socket(sock, server_hostname=c.host)
                except Exception:
                    sock.close()
                    raise
            self._sock = sock
            self._talk(["/login", f"=name={c.username}", f"=password={c.password}"])
        except ssl.SSLCertVerificationError as exc:
            raise RouterOsError(f"The router's certificate is not trusted ({exc.verify_message}). Install a trusted certificate, "
                                "or disable verification if you accept that risk.") from None
        except OSError as exc:
            self.close()
            raise RouterOsError(f"Could not connect to {c.host}:{c.port}: {exc.strerror or exc}") from None
        except RouterOsError:
            self.close()
            raise
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def read(self, command: str) -> list[dict[str, str]]:
        if command not in READ_COMMANDS.values():
            raise RouterOsError("Only the predefined read-only commands are allowed.")
        try:
            return self._talk([command])
        except OSError as exc:
            raise RouterOsError(f"Connection lost: {exc.strerror or exc}") from None

    def _talk(self, words: list[str]) -> list[dict[str, str]]:
        assert self._sock is not None
        payload = b"".join(encode_length(len(raw)) + raw for raw in (w.encode() for w in words))
        self._sock.sendall(payload + b"\0")
        rows: list[dict[str, str]] = []
        failure = ""
        while True:
            sentence = self._sentence()
            kind, attributes = sentence[0], dict(w[1:].split("=", 1) for w in sentence[1:] if w.startswith("=") and "=" in w[1:])
            if kind == "!re":
                rows.append(attributes)
            elif kind == "!trap":
                failure = attributes.get("message", "command failed")
            elif kind == "!fatal":
                raise RouterOsError(f"The router closed the session: {' '.join(sentence[1:])}")
            elif kind == "!done":
                if failure:
                    raise RouterOsError(f"The router refused the request: {failure}")
                return rows

    def _sentence(self) -> list[str]:
        words = []
        while length := self._length():
            if length > self._MAX_WORD:
                raise RouterOsError("Invalid answer; this is probably not a RouterOS API port.")
            words.append(self._exactly(length).decode("utf-8", "replace"))
        return words or self._sentence()

    def _length(self) -> int:
        first = self._exactly(1)[0]
        for limit, extra, mask in ((0x80, 0, 0x7F), (0xC0, 1, 0x3F), (0xE0, 2, 0x1F), (0xF0, 3, 0x0F)):
            if first < limit:
                return int.from_bytes(bytes([first & mask]) + self._exactly(extra), "big")
        return int.from_bytes(self._exactly(4), "big")

    def _exactly(self, count: int) -> bytes:
        assert self._sock is not None
        data = b""
        while len(data) < count:
            chunk = self._sock.recv(count - len(data))
            if not chunk:
                raise RouterOsError("The router closed the connection.")
            data += chunk
        return data
