"""TTS Studio entry point:  python -m app.main  [--page N] [--theme dark|light] [--screenshot out.png]"""
from __future__ import annotations

import argparse
import logging
import sys

from app import APP_NAME, APP_USER_MODEL_ID, APP_VERSION


def _set_app_user_model_id() -> None:
    """Make Windows group the taskbar button under our own icon instead of python.exe's."""
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
        except Exception:  # pragma: no cover - very old Windows
            logging.getLogger(__name__).warning("SetCurrentProcessExplicitAppUserModelID failed", exc_info=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tts-studio")
    parser.add_argument("--page", type=int, default=None, help="open on page index (0 Create, 1 JSON batch, 2 Queue, 3 Settings)")
    parser.add_argument("--theme", choices=["dark", "light", "system"], default=None)
    parser.add_argument("--screenshot", default=None, help="save a screenshot of the window and quit")
    parser.add_argument("--delay", type=int, default=1500, help="ms to wait before --screenshot")
    parser.add_argument("--size", default=None, help="window size WxH (for screenshots)")
    parser.add_argument("--db", default=None, help="use another database file (testing / screenshots)")
    args = parser.parse_args(argv)

    _set_app_user_model_id()

    from app.paths import ensure_dirs, DB_PATH
    ensure_dirs()
    from app.core.logging_setup import setup_logging
    setup_logging()
    log = logging.getLogger("app")
    log.info("Starting %s %s", APP_NAME, APP_VERSION)

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QGuiApplication, QIcon
    from PySide6.QtWidgets import QApplication

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName("TTSStudio")
    from app.paths import asset
    app.setWindowIcon(QIcon(asset("logo.ico")))

    # Single instance per database: a second instance would see the first one's running
    # installs/jobs as "interrupted".
    from pathlib import Path
    from PySide6.QtCore import QLockFile
    from PySide6.QtWidgets import QMessageBox
    db_path = Path(args.db) if args.db else DB_PATH
    lock = QLockFile(str(db_path) + ".lock")
    lock.setStaleLockTime(0)
    if not lock.tryLock(200):
        log.warning("another instance is running (%s)", db_path)
        QMessageBox.information(None, APP_NAME, f"{APP_NAME} is already running.")
        return 0

    from app.context import AppContext
    ctx = AppContext(db_path)
    if args.theme:
        ctx.settings.set_for_session("theme", args.theme)  # not saved: the user's own choice stays

    from app.gui.theme_manager import ThemeManager
    tm = ThemeManager(app, ctx.settings)
    tm.apply()

    from app.gui.app_window import build_main_window
    win = build_main_window(ctx)
    if args.size:
        w, h = (int(v) for v in args.size.lower().split("x"))
        win.resize(w, h)
    win.show()
    if args.page is not None:
        win.go_to(args.page)
    ctx.start()

    if args.screenshot:
        def _shot():
            # render the window itself (a screen grab would include windows covering it)
            win.grab().save(args.screenshot)
            log.info("screenshot saved to %s", args.screenshot)
            win.close()
        QTimer.singleShot(args.delay, _shot)

    rc = app.exec()
    log.info("Exit %s", rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
