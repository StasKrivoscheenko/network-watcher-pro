"""Allow-listed read-only Windows commands, run without a shell."""

from __future__ import annotations

import ctypes
import os
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

from app.core.tasks import CancellationToken
from app.core.validation import ValidationError, validate_host

# name -> (executable, fixed arguments, takes a host argument)
COMMANDS: dict[str, tuple[str, tuple[str, ...], bool]] = {
    "ipconfig /all": ("ipconfig.exe", ("/all",), False),
    "arp -a": ("arp.exe", ("-a",), False),
    "route print": ("route.exe", ("print",), False),
    "netstat -ano": ("netstat.exe", ("-ano",), False),
    "netstat -e": ("netstat.exe", ("-e",), False),
    "ping": ("ping.exe", (), True),
    "tracert": ("tracert.exe", (), True),
    "pathping": ("pathping.exe", (), True),
    "nslookup": ("nslookup.exe", (), True),
}


def _system32() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"


def build_arguments(name: str, host: str | None = None, extra: tuple[str, ...] = ()) -> list[str]:
    if name not in COMMANDS:
        raise ValidationError(f"Command '{name}' is not allowed.")
    executable, fixed, needs_host = COMMANDS[name]
    arguments = [str(_system32() / executable), *fixed, *extra]
    if needs_host:
        arguments.append(validate_host(host or ""))
    return arguments


def run_native(name: str, host: str | None = None, extra: tuple[str, ...] = (),
               on_line: Callable[[str], None] | None = None, token: CancellationToken | None = None) -> str:
    """Run a command and return its output. Cancelling the token terminates the process."""
    process = subprocess.Popen(build_arguments(name, host, extra), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    done = threading.Event()

    def watch() -> None:
        while not done.wait(0.1):
            if token is not None and token.cancelled:
                process.kill()
                return

    watcher = threading.Thread(target=watch, name="native-command", daemon=True)
    watcher.start()
    encoding = f"cp{ctypes.windll.kernel32.GetOEMCP()}"
    lines: list[str] = []
    try:
        assert process.stdout is not None
        for raw in process.stdout:
            line = raw.decode(encoding, errors="replace").rstrip()
            lines.append(line)
            if on_line is not None:
                on_line(line)
        process.wait()
    finally:
        done.set()
        if process.poll() is None:
            process.kill()
        process.stdout.close()
    if token is not None:
        token.raise_if_cancelled()
    return "\n".join(lines)
