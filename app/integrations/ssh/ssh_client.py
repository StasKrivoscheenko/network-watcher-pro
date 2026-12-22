"""Read-only SSH diagnostics with strict host key checking. Needs the optional ``paramiko`` package."""

from __future__ import annotations

import base64
import hashlib
import socket
from dataclasses import dataclass, field
from pathlib import Path

from app.core.dependency_manager import has

PRESETS = {
    "Linux: system overview": "uname -a; uptime; free -m; df -h",
    "Linux: interfaces": "ip -s addr",
    "Linux: routes and neighbours": "ip route; ip neigh",
    "Linux: listening services": "ss -tuln",
    "RouterOS: system": "/system resource print",
    "RouterOS: interfaces": "/interface print stats without-paging",
    "RouterOS: routes": "/ip route print without-paging",
    "Cisco IOS: interfaces": "show ip interface brief",
    "Cisco IOS: version": "show version",
}


class SshError(Exception):
    """Connection or command failure; the message never contains credentials."""


class UnknownHostKeyError(SshError):
    """First contact: the user has to confirm the fingerprint."""

    def __init__(self, host: str, key_type: str, fingerprint: str, key) -> None:
        self.host, self.key_type, self.fingerprint, self.key = host, key_type, fingerprint, key
        super().__init__(f"The identity of {host} is not known yet ({key_type} {fingerprint}).")


@dataclass(frozen=True)
class SshConfig:
    host: str
    username: str
    password: str = field(default="", repr=False)
    key_file: str = ""
    port: int = 22
    timeout_s: float = 8.0


def fingerprint(key) -> str:
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


def _host_id(config: SshConfig) -> str:
    return config.host if config.port == 22 else f"[{config.host}]:{config.port}"


def trust_host(config: SshConfig, known_hosts: Path, error: UnknownHostKeyError) -> None:
    """Remember a key after the user confirmed its fingerprint."""
    import paramiko

    keys = paramiko.HostKeys(str(known_hosts) if known_hosts.exists() else None)
    keys.add(_host_id(config), error.key_type, error.key)
    keys.save(str(known_hosts))


def run_preset(config: SshConfig, preset: str, known_hosts: Path) -> str:
    """Run one predefined read-only command and return its output."""
    if not has("ssh"):
        raise SshError("SSH diagnostics need the optional Python package 'paramiko'. "
                       "The port scanner can still check whether SSH is reachable.")
    if preset not in PRESETS:
        raise SshError("Only the predefined read-only commands are allowed.")
    import paramiko

    class AskUser(paramiko.MissingHostKeyPolicy):
        def missing_host_key(self, _client, hostname, key):
            raise UnknownHostKeyError(hostname, key.get_name(), fingerprint(key), key)

    client = paramiko.SSHClient()
    if known_hosts.exists():
        client.load_host_keys(str(known_hosts))
    client.set_missing_host_key_policy(AskUser())
    try:
        client.connect(config.host, config.port, config.username, config.password or None,
                       key_filename=config.key_file or None, timeout=config.timeout_s, banner_timeout=config.timeout_s,
                       auth_timeout=config.timeout_s, allow_agent=False, look_for_keys=False)
        _stdin, stdout, stderr = client.exec_command(PRESETS[preset], timeout=20)
        output = stdout.read(1_000_000).decode("utf-8", "replace")
        errors = stderr.read(100_000).decode("utf-8", "replace")
        return output + (f"\n[errors]\n{errors}" if errors.strip() else "")
    except paramiko.BadHostKeyException:
        raise SshError(f"The host key of {config.host} has CHANGED since you trusted it. This can mean the device was replaced or "
                       "that the connection is being intercepted. Nothing was sent.") from None
    except paramiko.AuthenticationException:
        raise SshError("Authentication failed. Check the user name, password or key file.") from None
    except (TimeoutError, socket.gaierror, paramiko.SSHException, OSError) as exc:
        raise SshError(f"SSH connection failed: {exc}") from None
    finally:
        client.close()
