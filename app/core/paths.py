"""Locations of bundled resources and of the user's data directory."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import platformdirs

PORTABLE_FLAG = "portable.flag"


def bundle_root() -> Path:
    """Directory that holds read-only bundled files (``resources``, ``config``)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parents[2]


def program_dir() -> Path:
    """Directory of the executable, or the project root when run from source."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return bundle_root()


def is_portable() -> bool:
    """Portable mode keeps all data in ``data`` beside the executable."""
    return "--portable" in sys.argv or (program_dir() / PORTABLE_FLAG).exists()


def data_dir() -> Path:
    """Writable data directory; created on first use."""
    override = os.environ.get("NWP_DATA_DIR")
    if override:
        path = Path(override)
    elif is_portable():
        path = program_dir() / "data"
    else:
        path = Path(platformdirs.user_data_dir("NetworkWatcherPro", appauthor=False))
    path.mkdir(parents=True, exist_ok=True)
    return path


def resource(*parts: str) -> Path:
    return bundle_root().joinpath("resources", *parts)
