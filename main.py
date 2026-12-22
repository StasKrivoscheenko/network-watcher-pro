"""Network Watcher Pro entry point."""

from __future__ import annotations

import ctypes
import logging
import sys
from pathlib import Path


def main() -> int:
    from PySide6.QtCore import QLockFile
    from PySide6.QtWidgets import QApplication, QMessageBox
    from sqlalchemy.exc import DatabaseError

    from app import APP_NAME, __version__
    from app.core.application import AppContext
    from app.core.paths import data_dir
    from app.ui import theme

    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("NetworkWatcherPro")  # own taskbar icon
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setQuitOnLastWindowClosed(False)
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        from app.core.self_test import run
        return run(Path(sys.argv[2]))
    ctx = directory = None
    try:
        directory = data_dir()
        lock = QLockFile(str(directory / "instance.lock"))
        if not lock.tryLock(200):
            QMessageBox.information(None, APP_NAME, f"{APP_NAME} is already running. Look for its icon in the notification area.")
            return 0
        ctx = AppContext(directory)
        theme.apply_theme(app, ctx.settings.current.theme)
        from app.ui.main_window import MainWindow

        ctx.start()
        window = MainWindow(ctx)
        window.show()
        return app.exec()
    except Exception as exc:
        logging.getLogger(__name__).critical("Fatal error", exc_info=True)
        advice = ""
        if isinstance(exc, DatabaseError) and directory is not None:
            advice = f"\n\nThe database in {directory} cannot be used. Restore a backup, or rename the database file to start with an empty one."
        QMessageBox.critical(None, APP_NAME, f"The application cannot continue:\n{exc}{advice}")
        return 1
    finally:
        if ctx is not None:
            ctx.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
