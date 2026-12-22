"""Build the Windows application.

Creates dist/NetworkWatcherPro (program folder), a portable zip and, when Inno Setup 6 is installed, the installer.
Nothing is downloaded or installed by this script.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import __version__

DIST = ROOT / "dist"
FOLDER = DIST / "NetworkWatcherPro"


def find_inno() -> Path | None:
    candidates = [shutil.which("ISCC")]
    for variable, tail in (("ProgramFiles(x86)", ""), ("ProgramFiles", ""), ("LOCALAPPDATA", "Programs")):
        if base := os.environ.get(variable):
            candidates.append(str(Path(base, tail, "Inno Setup 6", "ISCC.exe")))
    return next((Path(c) for c in candidates if c and Path(c).exists()), None)


def main() -> int:
    code = subprocess.call([sys.executable, "-m", "PyInstaller", "--noconfirm", "--log-level", "WARN", "--distpath", str(DIST),
                            "--workpath", str(ROOT / "build"), str(ROOT / "packaging" / "network_watcher.spec")], cwd=ROOT)
    if code:
        return code
    result = ROOT / "build" / "self-test.json"
    result.unlink(missing_ok=True)
    code = subprocess.call([str(FOLDER / "NetworkWatcherPro.exe"), "--self-test", str(result)], env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, timeout=120)
    print(result.read_text(encoding="utf-8") if result.exists() else "The self test did not finish.")
    if code:
        print("The built program failed its self test; no packages were created.")
        return code
    archive = DIST / f"NetworkWatcherPro-{__version__}-portable.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path in sorted(FOLDER.rglob("*")):
            if path.is_file():
                z.write(path, Path("NetworkWatcherPro") / path.relative_to(FOLDER))
        z.writestr("NetworkWatcherPro/portable.flag", "Keeps all data in the 'data' folder beside the program.\n")
    print(f"Program folder: {FOLDER}\nPortable zip:   {archive} ({archive.stat().st_size / 1e6:.0f} MB)")
    compiler = find_inno()
    if compiler is None:
        print("Installer:      skipped, Inno Setup 6 was not found (https://jrsoftware.org/isinfo.php)")
        return 0
    return subprocess.call([str(compiler), "/Qp", f"/DAppVersion={__version__}", str(ROOT / "packaging" / "installer.iss")])


if __name__ == "__main__":
    raise SystemExit(main())
