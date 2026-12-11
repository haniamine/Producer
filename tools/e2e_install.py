"""Drive the real GUI: open Settings, click Install on the Qwen3-TTS card, wait, screenshot.

Run: .venv\\Scripts\\python.exe tools\\e2e_install.py <screenshot-dir> [verify]
Uses the app's real database and folders (this is the actual install).
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.paths import DB_PATH, ensure_dirs  # noqa: E402


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    mode = sys.argv[2] if len(sys.argv) > 2 else "install"
    ensure_dirs()
    from app.core.logging_setup import setup_logging
    setup_logging()
    app = QApplication(sys.argv[:1])
    from app.context import AppContext
    from app.gui.theme_manager import ThemeManager
    from app.gui.app_window import build_main_window
    from app.gui.pages.settings_page import SettingsPage
    ctx = AppContext(DB_PATH)
    ThemeManager(app, ctx.settings).apply()
    win = build_main_window(ctx)
    win.resize(1200, 1000)
    win.show()
    idx, page = win.page(SettingsPage)
    win.go_to(idx)
    ctx.start()
    card = page.cards[0]
    model_id = card.a.id
    t0 = time.time()
    shots = {"n": 0}
    result = {}

    def click():
        btn = card.install_btn if mode == "install" else card.verify_btn
        print(f"clicking '{btn.text()}' (visible={btn.isVisible()})", flush=True)
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)

    def shot():
        shots["n"] += 1
        win.grab().save(str(out / f"install-{shots['n']:03d}.png"))

    def on_progress(m, frac, lbl):
        now = time.time()
        if now - result.get("last_print", 0) > 15:
            result["last_print"] = now
            print(f"[{now - t0:6.0f}s] {frac * 100:5.1f}%  {lbl}", flush=True)

    def on_state(m):
        if m == model_id and not ctx.installs.is_busy(m) and result.get("started"):
            st = ctx.installs.status(m)
            print(f"FINISHED after {time.time() - t0:.0f}s: status={st['status']} error={st['error']}", flush=True)
            if st.get("details"):
                print(st["details"][-3000:], flush=True)
            shot()
            QTimer.singleShot(1500, lambda: (shot(), app.exit(0 if st["status"] == "installed" else 1)))

    def on_log(m, line):
        result["started"] = True
        if line.startswith("──") or "ERROR" in line or "WARNING" in line or line.startswith("GPU") or line.startswith("Python"):
            print("LOG", line, flush=True)

    ctx.installs.progress.connect(on_progress)
    ctx.installs.state_changed.connect(on_state)
    ctx.installs.log_line.connect(on_log)
    timer = QTimer()
    timer.timeout.connect(shot)
    timer.start(120_000)
    QTimer.singleShot(800, click)
    QTimer.singleShot(20_000, shot)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
