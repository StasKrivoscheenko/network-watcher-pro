"""Create .venv and install the Python packages. Usage: python scripts/setup_environment.py [--minimal] [--dev]"""

from __future__ import annotations

import argparse
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minimal", action="store_true", help="skip the optional packages (Scapy, pysnmp, paramiko)")
    parser.add_argument("--dev", action="store_true", help="also install the test and build tools")
    options = parser.parse_args()
    if sys.version_info < (3, 12):
        print("Python 3.12 or newer is required.")
        return 1
    python = ROOT / ".venv" / "Scripts" / "python.exe"
    if not python.exists():
        print("Creating .venv")
        venv.create(ROOT / ".venv", with_pip=True)
    files = ["requirements.txt"]
    if not options.minimal:
        files.append("requirements-optional.txt")
    if options.dev:
        files.append("requirements-dev.txt")
    command = [str(python), "-m", "pip", "install", "--disable-pip-version-check"]
    for name in files:
        command += ["-r", str(ROOT / name)]
    code = subprocess.call(command)
    if code == 0:
        print("\nReady. Start the application with:  .venv\\Scripts\\python main.py")
        print("The Npcap driver is optional and is never installed by this script.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
