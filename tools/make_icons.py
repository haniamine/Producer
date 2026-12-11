"""Render assets/logo.svg to PNGs (16-256 px) and a multi-size Windows .ico.

Run with the GUI venv:  .venv\\Scripts\\python.exe tools\\make_icons.py
The .ico stores PNG-compressed entries (supported since Windows Vista).
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def render(renderer: QSvgRenderer, size: int) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(p)
    p.end()
    return img


def png_bytes(img: QImage) -> bytes:
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(ba.data())


def write_ico(path: Path, images: list[tuple[int, bytes]]) -> None:
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    data = b""
    for size, blob in images:
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(blob), offset + len(data))
        data += blob
    path.write_bytes(header + entries + data)


def main() -> int:
    app = QGuiApplication(sys.argv)  # noqa: F841 - needed for QImage/QPainter font setup
    renderer = QSvgRenderer(str(ASSETS / "logo.svg"))
    if not renderer.isValid():
        print("logo.svg failed to parse", file=sys.stderr)
        return 1
    out = ASSETS / "icons"
    out.mkdir(parents=True, exist_ok=True)
    ico_entries: list[tuple[int, bytes]] = []
    for s in SIZES:
        img = render(renderer, s)
        blob = png_bytes(img)
        (out / f"logo-{s}.png").write_bytes(blob)
        if s in (16, 20, 24, 32, 40, 48, 64, 128, 256):
            ico_entries.append((s, blob))
    write_ico(ASSETS / "logo.ico", ico_entries)
    (ASSETS / "logo.png").write_bytes(png_bytes(render(renderer, 512)))
    print(f"wrote {len(SIZES)} PNGs, logo.png (512) and logo.ico ({len(ico_entries)} sizes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
