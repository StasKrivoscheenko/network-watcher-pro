# PyInstaller specification; run it through scripts/build_windows.py
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules
from PyInstaller.utils.win32.versioninfo import FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo

ROOT = Path(SPECPATH).parent
import sys
sys.path.insert(0, str(ROOT))
from app import APP_NAME, __version__

numbers = tuple(int(n) for n in __version__.split(".")) + (0,)
version = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[StringFileInfo([StringTable("040904B0", [
        StringStruct("FileDescription", APP_NAME), StringStruct("FileVersion", __version__), StringStruct("InternalName", "NetworkWatcherPro"),
        StringStruct("OriginalFilename", "NetworkWatcherPro.exe"), StringStruct("ProductName", APP_NAME), StringStruct("ProductVersion", __version__)])]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])])])

analysis = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "resources"), "resources"), (str(ROOT / "config"), "config"), (str(ROOT / "app/ui/styles"), "app/ui/styles")],
    hiddenimports=[*collect_submodules("app"), *collect_submodules("pysnmp"), "paramiko"],
    # Scapy (GPL) also needs the Npcap driver. It is only used when running from source.
    excludes=["scapy", "tkinter", "matplotlib", "scipy", "pandas", "IPython", "pytest", "PySide6.QtWebEngineCore", "PySide6.QtQml", "PySide6.QtQuick",
              "PySide6.QtMultimedia", "PySide6.Qt3DCore", "PySide6.QtDesigner", "PySide6.QtTest"],
)
exe = EXE(PYZ(analysis.pure), analysis.scripts, exclude_binaries=True, name="NetworkWatcherPro", console=False, upx=False,
          icon=str(ROOT / "resources/icons/app.ico"), version=version, uac_admin=False)
COLLECT(exe, analysis.binaries, analysis.datas, name="NetworkWatcherPro", upx=False)
