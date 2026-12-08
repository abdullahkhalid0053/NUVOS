"""Generate NUVOS glowing app icon (.ico) and install Windows Start Menu shortcut."""

from __future__ import annotations

import os
import struct
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QPainter,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import QApplication

ROOT_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT_DIR / "assets"
ICO_PATH = ASSETS_DIR / "nuvos.ico"


def render_icon_png(size: int = 256) -> bytes:
    """Render a crisp glowing futuristic NUVOS icon and return PNG bytes."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    cx = size / 2.0
    cy = size / 2.0

    # Outer cyan/indigo ambient glow
    halo = QRadialGradient(cx, cy, size * 0.49)
    halo.setColorAt(0.0, QColor(34, 211, 238, 120))
    halo.setColorAt(0.65, QColor(129, 140, 248, 80))
    halo.setColorAt(1.0, QColor(7, 11, 20, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(halo))
    painter.drawEllipse(QRectF(4, 4, size - 8, size - 8))

    # Deep obsidian badge background
    bg_grad = QRadialGradient(cx * 0.8, cy * 0.75, size * 0.55)
    bg_grad.setColorAt(0.0, QColor("#1E293B"))
    bg_grad.setColorAt(0.55, QColor("#0B1120"))
    bg_grad.setColorAt(1.0, QColor("#050811"))
    painter.setBrush(QBrush(bg_grad))
    painter.setPen(QPen(QColor("#22D3EE"), max(4.0, size * 0.032)))
    pad = size * 0.08
    painter.drawEllipse(QRectF(pad, pad, size - 2 * pad, size - 2 * pad))

    # Inner violet accent ring
    inner_pad = size * 0.145
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(129, 140, 248, 175), max(2.0, size * 0.015)))
    painter.drawEllipse(
        QRectF(inner_pad, inner_pad, size - 2 * inner_pad, size - 2 * inner_pad)
    )

    # Bold centered 'N' monogram
    painter.setPen(QColor("#F8FAFC"))
    painter.setFont(QFont("Segoe UI", int(size * 0.43), QFont.Weight.Black))
    painter.drawText(QRectF(0, -size * 0.02, size, size), Qt.AlignmentFlag.AlignCenter, "N")
    painter.end()

    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buf, "PNG")
    return bytes(buf.data())


def build_ico(png_blobs: list[tuple[int, bytes]], out_path: Path) -> None:
    """Pack one or more PNG-encoded square icons into a standard Windows .ico file."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    header = struct.pack("<HHH", 0, 1, len(png_blobs))
    entries = bytearray()
    offset = 6 + 16 * len(png_blobs)

    for size, data in png_blobs:
        dim = 0 if size >= 256 else size
        entries += struct.pack(
            "<BBBBHHII",
            dim,
            dim,
            0,
            0,
            1,
            32,
            len(data),
            offset,
        )
        offset += len(data)

    with open(out_path, "wb") as f:
        f.write(header)
        f.write(entries)
        for _, data in png_blobs:
            f.write(data)


def _write_shortcut(
    lnk_path: Path,
    pythonw: Path,
    arguments: str,
    working_dir: Path,
    ico_path: Path,
    description: str,
) -> Path:
    """Create a Windows .lnk shortcut using WScript.Shell."""
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    ps_script = f"""
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut('{str(lnk_path).replace("'", "''")}')
$shortcut.TargetPath = '{str(pythonw).replace("'", "''")}'
$shortcut.Arguments = '{arguments.replace("'", "''")}'
$shortcut.WorkingDirectory = '{str(working_dir).replace("'", "''")}'
$shortcut.IconLocation = '{str(ico_path).replace("'", "''")},0'
$shortcut.Description = '{description.replace("'", "''")}'
$shortcut.Save()
"""
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_script],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Failed to create shortcut: {res.stderr.strip()}")
    return lnk_path


def create_start_menu_shortcut(ico_path: Path) -> Path:
    """Create Start Menu Programs\\NUVOS.lnk pointing silently to pythonw.exe main.py."""
    programs = (
        Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    )
    return _write_shortcut(
        lnk_path=programs / "NUVOS.lnk",
        pythonw=ROOT_DIR / ".venv" / "Scripts" / "pythonw.exe",
        arguments="main.py",
        working_dir=ROOT_DIR,
        ico_path=ico_path,
        description="NUVOS AI Desktop Agent",
    )


def create_startup_shortcut(ico_path: Path) -> Path:
    """Create Windows Startup shortcut to keep NUVOS listening silently in tray."""
    startup = (
        Path(os.environ["APPDATA"])
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
    )
    return _write_shortcut(
        lnk_path=startup / "NUVOS.lnk",
        pythonw=ROOT_DIR / ".venv" / "Scripts" / "pythonw.exe",
        arguments="main.py --background",
        working_dir=ROOT_DIR,
        ico_path=ico_path,
        description="NUVOS Background Voice Agent",
    )


def main() -> int:
    _app = QApplication.instance() or QApplication(sys.argv)
    blobs = [(sz, render_icon_png(sz)) for sz in (256, 64, 32)]
    build_ico(blobs, ICO_PATH)
    lnk = create_start_menu_shortcut(ICO_PATH)
    startup_lnk = create_startup_shortcut(ICO_PATH)
    print(f"Icon saved: {ICO_PATH} ({ICO_PATH.stat().st_size} bytes)")
    print(f"Shortcut saved: {lnk}")
    print(f"Startup shortcut saved: {startup_lnk}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
