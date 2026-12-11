"""Frameless top-level window that keeps native Windows behaviour.

How it works (Windows):
  * Qt's FramelessWindowHint removes the system title bar.
  * We add back WS_THICKFRAME | WS_CAPTION | WS_MINIMIZEBOX | WS_MAXIMIZEBOX so that Windows
    still treats the window as a normal resizable window: Aero Snap (drag to edges),
    Win+Arrow keys, minimise/maximise animations and the DWM drop shadow.
  * WM_NCCALCSIZE returns 0 so the client area covers the whole window (no native frame drawn),
    with an inset when maximised so content does not spill past the monitor.
  * WM_NCHITTEST tells Windows which areas are resize borders (HTLEFT, HTTOPRIGHT, ...) and
    which are the caption (HTCAPTION): Windows then runs the native move/resize loop,
    including snapping and double-click-to-maximise.
  * DwmExtendFrameIntoClientArea with a 1px bottom margin brings back the shadow.
On other platforms it falls back to QWindow.startSystemMove()/startSystemResize().
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QMainWindow, QWidget

IS_WIN = sys.platform == "win32"

WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
HTCLIENT, HTCAPTION = 1, 2
HTLEFT, HTRIGHT, HTTOP, HTTOPLEFT, HTTOPRIGHT, HTBOTTOM, HTBOTTOMLEFT, HTBOTTOMRIGHT = 10, 11, 12, 13, 14, 15, 16, 17
GWL_STYLE = -16
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_SYSMENU = 0x00080000
SWP_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0020  # NOSIZE | NOMOVE | NOZORDER | FRAMECHANGED
SM_CXSIZEFRAME, SM_CYSIZEFRAME, SM_CXPADDEDBORDER = 32, 33, 92

if IS_WIN:
    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi

    class MARGINS(ctypes.Structure):
        _fields_ = [("cxLeftWidth", ctypes.c_int), ("cxRightWidth", ctypes.c_int),
                    ("cyTopHeight", ctypes.c_int), ("cyBottomHeight", ctypes.c_int)]

    class NCCALCSIZE_PARAMS(ctypes.Structure):
        _fields_ = [("rgrc", wintypes.RECT * 3), ("lppos", ctypes.c_void_p)]

    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.IsZoomed.argtypes = [wintypes.HWND]


def _frame_thickness(hwnd: int, horizontal: bool) -> int:
    try:
        dpi = user32.GetDpiForWindow(hwnd)
        frame = user32.GetSystemMetricsForDpi(SM_CXSIZEFRAME if horizontal else SM_CYSIZEFRAME, dpi)
        pad = user32.GetSystemMetricsForDpi(SM_CXPADDEDBORDER, dpi)
    except AttributeError:
        frame = user32.GetSystemMetrics(SM_CXSIZEFRAME if horizontal else SM_CYSIZEFRAME)
        pad = user32.GetSystemMetrics(SM_CXPADDEDBORDER)
    return frame + pad


class FramelessWindow(QMainWindow):
    RESIZE_BORDER = 6  # logical px

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            self.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
        )
        self._title_bar: QWidget | None = None
        self._native_ready = False

    # The title bar decides which of its pixels are draggable (not on buttons).
    def set_title_bar(self, bar: QWidget) -> None:
        self._title_bar = bar

    def showEvent(self, event):
        super().showEvent(event)
        if IS_WIN and not self._native_ready:
            self._native_ready = True
            hwnd = int(self.winId())
            style = user32.GetWindowLongPtrW(hwnd, GWL_STYLE)
            style |= WS_THICKFRAME | WS_CAPTION | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU
            user32.SetWindowLongPtrW(hwnd, GWL_STYLE, style)
            margins = MARGINS(0, 0, 0, 1)
            dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
            user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_FLAGS)

    def toggle_maximized(self) -> None:
        self.showNormal() if self.isMaximized() else self.showMaximized()

    # ------------------------------------------------------------------ Windows
    def nativeEvent(self, event_type, message):
        if not IS_WIN or bytes(event_type) != b"windows_generic_MSG":
            return super().nativeEvent(event_type, message)
        msg = wintypes.MSG.from_address(int(message))
        if msg.message == WM_NCCALCSIZE:
            if msg.wParam:
                rect = NCCALCSIZE_PARAMS.from_address(msg.lParam).rgrc[0]
            else:
                rect = wintypes.RECT.from_address(msg.lParam)
            if user32.IsZoomed(msg.hWnd):
                tx = _frame_thickness(msg.hWnd, True)
                ty = _frame_thickness(msg.hWnd, False)
                rect.left += tx
                rect.right -= tx
                rect.top += ty
                rect.bottom -= ty
            return True, 0
        if msg.message == WM_NCHITTEST:
            return True, self._hit_test(msg.hWnd, msg.lParam)
        return super().nativeEvent(event_type, message)

    def _hit_test(self, hwnd: int, lparam: int) -> int:
        x = ctypes.c_short(lparam & 0xFFFF).value
        y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        dpr = self.devicePixelRatioF() or 1.0
        lx = (x - r.left) / dpr
        ly = (y - r.top) / dpr
        w = (r.right - r.left) / dpr
        h = (r.bottom - r.top) / dpr
        if not self.isMaximized() and not self.isFullScreen():
            b = self.RESIZE_BORDER
            left, right = lx < b, lx >= w - b
            top, bottom = ly < b, ly >= h - b
            if top and left:
                return HTTOPLEFT
            if top and right:
                return HTTOPRIGHT
            if bottom and left:
                return HTBOTTOMLEFT
            if bottom and right:
                return HTBOTTOMRIGHT
            if left:
                return HTLEFT
            if right:
                return HTRIGHT
            if top:
                return HTTOP
            if bottom:
                return HTBOTTOM
        if self._title_bar is not None and self._is_caption(QPoint(int(lx), int(ly))):
            return HTCAPTION
        return HTCLIENT

    def _is_caption(self, local: QPoint) -> bool:
        bar = self._title_bar
        assert bar is not None
        p = bar.mapFrom(self, local)
        if not bar.rect().contains(p):
            return False
        is_drag = getattr(bar, "is_drag_area", None)
        return bool(is_drag(p)) if callable(is_drag) else True

    # -------------------------------------------------------------- fallback
    def mousePressEvent(self, event: QMouseEvent):
        if not IS_WIN and event.button() == Qt.MouseButton.LeftButton and self.windowHandle():
            edges = self._edges_at(event.position().toPoint())
            if edges:
                self.windowHandle().startSystemResize(edges)
                return
        super().mousePressEvent(event)

    def _edges_at(self, p: QPoint) -> Qt.Edge:
        b = self.RESIZE_BORDER
        e = Qt.Edge(0)
        if p.x() < b:
            e |= Qt.Edge.LeftEdge
        if p.x() >= self.width() - b:
            e |= Qt.Edge.RightEdge
        if p.y() < b:
            e |= Qt.Edge.TopEdge
        if p.y() >= self.height() - b:
            e |= Qt.Edge.BottomEdge
        return e
