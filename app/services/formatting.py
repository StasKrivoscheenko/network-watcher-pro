"""Human-readable values shared by reports and the user interface. Missing data is shown as a dash."""

from __future__ import annotations

import time

DASH = "–"


def ms(value: float | None) -> str:
    if value is None:
        return DASH
    return f"{value:.1f} ms" if value < 100 else f"{value:.0f} ms"


def pct(value: float | None, digits: int = 1) -> str:
    if value is None:
        return DASH
    text = f"{value:.{digits}f}"
    if value < 100 and float(text) == 100:  # never round a real failure up to 100%
        text = f"{100 - 10 ** -digits:.{digits}f}"
    return text + "%"


def size(value: float | None) -> str:
    if value is None:
        return DASH
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(value) < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return DASH


def bitrate(bytes_per_second: float | None) -> str:
    if bytes_per_second is None:
        return DASH
    value = bytes_per_second * 8
    for unit in ("bit/s", "kbit/s", "Mbit/s"):
        if value < 1000:
            return f"{value:.0f} {unit}" if unit == "bit/s" else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.2f} Gbit/s"


def duration(seconds: float | None) -> str:
    if seconds is None:
        return DASH
    total = int(seconds)
    days, rest = divmod(total, 86_400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s" if total or not seconds else f"{seconds:.1f}s"


def when(timestamp: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(timestamp)) if timestamp else DASH
