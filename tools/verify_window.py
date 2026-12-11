"""Checks the frameless window's native Windows behaviour without touching the mouse.

Sends real WM_NCHITTEST messages to the window and verifies the answers, checks the
window styles needed for Aero Snap / Win+Arrow, and that maximising fits the work area.
Run:  .venv\\Scripts\\python.exe tools\\verify_window.py
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.paths import ensure_dirs, DATA_DIR  # noqa: E402

user32 = ctypes.windll.user32
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.SendMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
NAMES = {1: "HTCLIENT", 2: "HTCAPTION", 10: "HTLEFT", 11: "HTRIGHT", 12: "HTTOP", 13: "HTTOPLEFT",
         14: "HTTOPRIGHT", 15: "HTBOTTOM", 16: "HTBOTTOMLEFT", 17: "HTBOTTOMRIGHT"}


def main() -> int:
    ensure_dirs()
    app = QApplication(sys.argv[:1])
    from app.context import AppContext
    from app.gui.theme_manager import ThemeManager
    from app.gui.app_window import build_main_window
    ctx = AppContext(DATA_DIR / "verify-window.sqlite3")
    ThemeManager(app, ctx.settings).apply()
    win = build_main_window(ctx)
    win.resize(1000, 680)
    win.move(200, 150)
    win.show()
    results: list[tuple[str, bool, str]] = []

    def hit(px: int, py: int) -> str:
        lp = ((py & 0xFFFF) << 16) | (px & 0xFFFF)
        return NAMES.get(user32.SendMessageW(int(win.winId()), 0x0084, 0, lp), "?")

    def check():
        hwnd = int(win.winId())
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        dpr = win.devicePixelRatioF()
        style = user32.GetWindowLongPtrW(hwnd, -16)
        for name, bit in (("WS_THICKFRAME", 0x40000), ("WS_CAPTION", 0xC00000),
                          ("WS_MAXIMIZEBOX", 0x10000), ("WS_MINIMIZEBOX", 0x20000)):
            results.append((f"style has {name}", bool(style & bit) == True, hex(style)))  # noqa: E712
        cx = (r.left + r.right) // 2
        tb_y = r.top + int(20 * dpr)
        mx = r.left + int(win.title_bar.max_btn.geometry().center().x() * dpr)
        cases = [
            ("title bar empty area", (cx, tb_y), "HTCAPTION"),
            ("app name label", (r.left + int(win.title_bar.name.geometry().center().x() * dpr), tb_y), "HTCAPTION"),
            ("maximise button", (mx, tb_y), "HTCLIENT"),
            ("content area", (cx, (r.top + r.bottom) // 2), "HTCLIENT"),
            ("left edge", (r.left + 2, (r.top + r.bottom) // 2), "HTLEFT"),
            ("right edge", (r.right - 2, (r.top + r.bottom) // 2), "HTRIGHT"),
            ("top edge", (cx, r.top + 2), "HTTOP"),
            ("bottom edge", (cx, r.bottom - 2), "HTBOTTOM"),
            ("top-left corner", (r.left + 2, r.top + 2), "HTTOPLEFT"),
            ("bottom-right corner", (r.right - 2, r.bottom - 2), "HTBOTTOMRIGHT"),
        ]
        for label, (x, y), want in cases:
            got = hit(x, y)
            results.append((f"hit-test {label}", got == want, got))
        win.showMaximized()
        QTimer.singleShot(700, check_max)

    def check_max():
        avail = win.screen().availableGeometry()
        g = win.geometry()
        results.append(("maximised fills work area", g == avail, f"window={g.getRect()} work={avail.getRect()}"))
        results.append(("maximised: top edge is caption, not resize",
                        hit(*_phys(win, win.width() // 2, 3)) == "HTCAPTION", ""))
        win.showNormal()
        QTimer.singleShot(500, finish)

    def finish():
        ok = all(r[1] for r in results)
        for name, passed, info in results:
            print(f"[{'PASS' if passed else 'FAIL'}] {name}  {info}")
        print("ALL PASS" if ok else "SOME CHECKS FAILED")
        app.exit(0 if ok else 1)

    QTimer.singleShot(900, check)
    return app.exec()


def _phys(win, lx: int, ly: int) -> tuple[int, int]:
    r = wintypes.RECT()
    user32.GetWindowRect(int(win.winId()), ctypes.byref(r))
    dpr = win.devicePixelRatioF()
    return r.left + int(lx * dpr), r.top + int(ly * dpr)


if __name__ == "__main__":
    raise SystemExit(main())
