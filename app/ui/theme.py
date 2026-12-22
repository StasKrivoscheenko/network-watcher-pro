"""Colour tokens, style sheet and icons."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

from app.core.paths import resource

DARK = {"bg": "#121417", "panel": "#1a1d21", "raised": "#262a30", "input": "#15181b", "border": "#31363d", "stripe": "#1d2125",
        "text": "#e8eaed", "muted": "#9aa1a9", "faint": "#686f77", "accent": "#338ced", "accentfill": "#2370cd", "selection": "#24405f",
        "scroll": "#3d434b", "good": "#0aac23", "warning": "#fbb315", "critical": "#ee5a5b", "neutral": "#8b929a"}
LIGHT = {"bg": "#f3f5f7", "panel": "#ffffff", "raised": "#e9edf1", "input": "#ffffff", "border": "#d3d9df", "stripe": "#f8f9fb",
         "text": "#191c1f", "muted": "#5d656d", "faint": "#9aa1a8", "accent": "#257de0", "accentfill": "#2370cd", "selection": "#cce3fd",
         "scroll": "#c2c9d0", "good": "#0a8f1f", "warning": "#b97a00", "critical": "#cf3031", "neutral": "#7b838b"}
SERIES = {"dark": ("#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"),
          "light": ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647")}

STATUS_ROLE = {"Online": "good", "Degraded": "warning", "Offline": "critical", "Unknown": "neutral", "Not monitored": "neutral",
               "Unverified": "warning", "Partial failure": "warning", "DNS failure": "critical", "Internet outage": "critical",
               "Gateway failure": "critical", "Local network failure": "critical", "Open": "good", "Closed": "neutral",
               "Filtered / timeout": "warning", "Unreachable": "critical", "critical": "critical", "warning": "warning", "info": "accent",
               "ok": "good", "OK": "good", "Up": "good", "Down": "neutral", "Completed": "good", "Cancelled": "neutral"}

_active = "dark"


def token(name: str) -> str:
    return (DARK if _active == "dark" else LIGHT)[name]


def color(name: str) -> QColor:
    return QColor(token(name))


def series_color(index: int) -> str:
    palette = SERIES[_active]
    return palette[index % len(palette)]


def status_color(status: str) -> str:
    return token(STATUS_ROLE.get(status, "neutral"))


def apply_theme(app: QApplication, name: str) -> None:
    global _active
    _active = name
    icon.cache_clear()
    values = DARK if name == "dark" else LIGHT
    sheet = (Path(__file__).parent / "styles" / "theme.qss").read_text(encoding="utf-8")
    files = {"arrow": resource("icons", f"arrow_{name}.svg"), "check": resource("icons", "check.svg")}
    for key in sorted((*values, *files), key=len, reverse=True):  # longest first: @accentfill before @accent
        sheet = sheet.replace(f"@{key}", values[key] if key in values else files[key].as_posix())
    app.setStyle("Fusion")
    palette = QPalette()
    for role, key in ((QPalette.ColorRole.Window, "bg"), (QPalette.ColorRole.Base, "panel"), (QPalette.ColorRole.Text, "text"),
                      (QPalette.ColorRole.WindowText, "text"), (QPalette.ColorRole.Button, "raised"), (QPalette.ColorRole.ButtonText, "text"),
                      (QPalette.ColorRole.Highlight, "accentfill"), (QPalette.ColorRole.PlaceholderText, "faint"), (QPalette.ColorRole.Link, "accent")):
        palette.setColor(role, QColor(values[key]))
    app.setPalette(palette)
    app.setStyleSheet(sheet)
    pg.setConfigOptions(antialias=True, background=values["panel"], foreground=values["muted"])


# 24 x 24 outline icons drawn with one stroke width.
ICONS = {
    "dashboard": '<rect x="3" y="3" width="8" height="10"/><rect x="13" y="3" width="8" height="6"/><rect x="3" y="15" width="8" height="6"/><rect x="13" y="11" width="8" height="10"/>',
    "discovery": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4.5"/><path d="M12 12 18.5 5.8"/>',
    "devices": '<rect x="3" y="4" width="13" height="10" rx="1"/><path d="M6.5 18h6M9.500 14v4"/><rect x="17.500" y="9" width="4" height="10" rx="1"/>',
    "monitoring": '<path d="M2 12h4l3-8 5 16 3-8h5"/>',
    "internet": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18"/>',
    "ping": '<circle cx="5" cy="19" r="2"/><path d="M5 12a7 7 0 0 1 7 7M5 6a13 13 0 0 1 13 13"/>',
    "traceroute": '<circle cx="5" cy="18" r="2.500"/><circle cx="19" cy="6" r="2.500"/><path d="M7.500 18H15a3 3 0 0 0 0-6H9a3 3 0 0 1 0-6h7.500"/>',
    "ports": '<rect x="4" y="10" width="16" height="10" rx="1"/><path d="M8 10V7a4 4 0 0 1 8 0v3M12 14v2.500"/>',
    "dns": '<path d="M4 5h11l5 3.500-5 3.500H4zM9 12v9M4 21h10"/>',
    "interfaces": '<path d="M4 4h16v11h-4v4H8v-4H4zM8 8v3M12 8v3M16 8v3"/>',
    "routing": '<path d="M12 21v-8M12 13 5 6M12 13l7-7M5 11V6h5M14 6h5v5"/>',
    "topology": '<circle cx="12" cy="5" r="2.500"/><circle cx="5" cy="19" r="2.500"/><circle cx="19" cy="19" r="2.500"/><path d="M12 7.500V12M12 12 6.300 16.800M12 12l5.700 4.800"/>',
    "alerts": '<path d="M6 16V10a6 6 0 0 1 12 0v6l2 2H4zM10 21h4"/>',
    "diagnostics": '<path d="M6 3v6a5 5 0 0 0 10 0V3M11 14v2a5 5 0 0 0 9 1"/><circle cx="20" cy="14.500" r="2"/>',
    "integrations": '<path d="M9 3v5M15 3v5M6 8h12v4a6 6 0 0 1-12 0zM12 18v3"/>',
    "reports": '<path d="M5 3h9l5 5v13H5zM14 3v5h5M9 17v-3M12 17v-6M15 17v-4"/>',
    "history": '<path d="M4 12a8 8 0 1 0 3-6.200M4 4v4h4M12 8v5l3 2"/>',
    "settings": '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
    "menu": '<path d="M4 6h16M4 12h16M4 18h16"/>',
    "close": '<path d="M6 6l12 12M18 6 6 18"/>',
    "Router": '<rect x="3" y="12" width="18" height="7" rx="1"/><path d="M7 12V5M17 12V5M7 15.500h.1M11 15.500h.1"/>',
    "Switch": '<rect x="2" y="8" width="20" height="8" rx="1"/><path d="M6 11v2M10 11v2M14 11v2M18 11v2"/>',
    "Server": '<rect x="4" y="3" width="16" height="7" rx="1"/><rect x="4" y="13" width="16" height="7" rx="1"/><path d="M8 6.500h.1M8 16.500h.1"/>',
    "Workstation": '<rect x="3" y="4" width="18" height="12" rx="1"/><path d="M8 20h8M12 16v4"/>',
    "Laptop": '<rect x="5" y="5" width="14" height="10" rx="1"/><path d="M2 19h20"/>',
    "Printer": '<path d="M7 8V3h10v5M7 17H4V8h16v9h-3"/><rect x="7" y="14" width="10" height="7"/>',
    "IP Camera": '<rect x="3" y="7" width="12" height="9" rx="1"/><path d="M15 10.500 21 7v9l-6-3.500"/>',
    "NAS": '<rect x="5" y="3" width="14" height="18" rx="1"/><path d="M5 9h14M5 15h14M15 6h.1M15 12h.1M15 18h.1"/>',
    "Access Point": '<path d="M5 9a10 10 0 0 1 14 0M8 12.500a6 6 0 0 1 8 0"/><circle cx="12" cy="17" r="1.500"/>',
    "IoT Device": '<rect x="7" y="7" width="10" height="10" rx="1"/><path d="M10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4"/>',
    "Unknown": '<circle cx="12" cy="12" r="9"/><path d="M9.500 9.500a2.500 2.500 0 1 1 3.500 2.300c-.7.3-1 .8-1 1.700M12 16.800h.1"/>',
}


def icon_svg(name: str, stroke: str) -> bytes:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{stroke}" stroke-width="1.700" '
            f'stroke-linecap="round" stroke-linejoin="round">{ICONS.get(name, ICONS["Unknown"])}</svg>').encode()


@lru_cache(maxsize=256)
def icon_pixmap(name: str, stroke: str, size: int = 20, ratio: float = 2.0) -> QPixmap:
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(QByteArray(icon_svg(name, stroke))).render(painter, QRectF(pixmap.rect()))
    painter.end()
    pixmap.setDevicePixelRatio(ratio)
    return pixmap


@lru_cache(maxsize=128)
def icon(name: str) -> QIcon:
    result = QIcon(icon_pixmap(name, token("muted")))
    result.addPixmap(icon_pixmap(name, token("text")), QIcon.Mode.Normal, QIcon.State.On)
    return result


def app_icon() -> QIcon:
    return QIcon(str(resource("icons", "app.ico")))
