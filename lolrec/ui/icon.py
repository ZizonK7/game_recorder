"""앱 아이콘. 금테 두른 육각 렌즈 안의 재생 표시 + 녹화 점.

창/트레이 아이콘은 실행 중에 그리고, exe 아이콘(packaging/icon.ico)은 같은 그림으로 만든다:
    python -m lolrec.ui.icon packaging/icon.ico
"""

from __future__ import annotations

import math
import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QRadialGradient,
)

SIZES = (16, 20, 24, 32, 48, 64, 128, 256)


def _hexagon(c: QPointF, r: float) -> QPolygonF:
    return QPolygonF([QPointF(c.x() + r * math.sin(math.radians(60 * i)), c.y() - r * math.cos(math.radians(60 * i)))
                      for i in range(6)])


def _triangle(c: QPointF, r: float) -> QPainterPath:
    pts = [QPointF(c.x() + r * math.cos(math.radians(a)), c.y() + r * math.sin(math.radians(a))) for a in (0, 120, 240)]
    path = QPainterPath()
    path.addPolygon(QPolygonF(pts))
    path.closeSubpath()
    return path


def draw_icon(size: int, recording: bool = False) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 256, size / 256)
    small = size <= 32  # 작은 크기에서는 얇은 장식을 빼고 굵게
    c = QPointF(128, 128)
    p.setPen(Qt.NoPen)

    # 바탕: 짙은 남색 육각형 + 금테
    gold = QLinearGradient(40, 10, 216, 246)
    for at, color in ((0, "#fff0bd"), (0.35, "#e0b455"), (0.65, "#a87424"), (1, "#f3d488")):
        gold.setColorAt(at, QColor(color))
    p.setBrush(gold)
    p.drawPolygon(_hexagon(c, 126))
    body = QLinearGradient(128, 14, 128, 242)
    body.setColorAt(0, QColor("#1b3a63"))
    body.setColorAt(1, QColor("#081222"))
    p.setBrush(body)
    p.drawPolygon(_hexagon(c, 106 if small else 113))
    if not small:
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(232, 194, 106, 120), 2.5))
        p.drawPolygon(_hexagon(c, 101))
        p.setPen(Qt.NoPen)

    # 렌즈: 가운데가 빛나는 원 (녹화 중이면 붉은색)
    hi, mid, lo = ("#ffb3a1", "#e23b36", "#5c0d14") if recording else ("#9af3ff", "#1f8fe0", "#0b2b66")
    r = 80 if small else 74
    if not small:
        glow = QRadialGradient(c, 100)
        halo = QColor(mid)
        halo.setAlpha(150)
        glow.setColorAt(0.6, halo)
        halo.setAlpha(0)
        glow.setColorAt(1, halo)
        p.setBrush(glow)
        p.drawEllipse(c, 97, 97)
        p.setBrush(gold)
        p.drawEllipse(c, r + 6, r + 6)
    lens = QRadialGradient(QPointF(104, 98), r * 1.55)
    lens.setColorAt(0, QColor(hi))
    lens.setColorAt(0.45, QColor(mid))
    lens.setColorAt(1, QColor(lo))
    p.setBrush(lens)
    p.drawEllipse(c, r, r)
    if not small:  # 유리 반사
        shine = QPainterPath()
        shine.addEllipse(c, r - 5, r - 5)
        cut = QPainterPath()
        cut.addEllipse(QPointF(140, 156), r + 8, r + 8)
        p.setBrush(QColor(255, 255, 255, 60))
        p.drawPath(shine.subtracted(cut))

    # 재생 표시
    tri = _triangle(QPointF(124, 128), 50 if small else 40)
    if not small:
        p.setBrush(QColor(4, 12, 28, 110))
        p.drawPath(tri.translated(3, 5))
    p.setBrush(Qt.white)
    p.setPen(QPen(Qt.white, 9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawPath(tri)
    p.setPen(Qt.NoPen)

    # 녹화 점
    dot = QPointF(196, 196)
    dr = 40 if small else 29
    p.setBrush(QColor("#081222"))
    p.drawEllipse(dot, dr + 10, dr + 10)
    red = QRadialGradient(dot - QPointF(8, 9), dr * 1.5)
    red.setColorAt(0, QColor("#ff9a8f"))
    red.setColorAt(0.5, QColor("#ee3a38"))
    red.setColorAt(1, QColor("#a5121b"))
    p.setBrush(red)
    p.drawEllipse(dot, dr, dr)
    p.end()
    return pm


def make_icon(recording: bool = False) -> QIcon:
    icon = QIcon()
    for s in SIZES:
        icon.addPixmap(draw_icon(s, recording))
    return icon


def write_ico(path: Path) -> None:
    """여러 크기의 PNG 를 담은 .ico 파일."""
    images = []
    for s in SIZES:
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        draw_icon(s).save(buf, "PNG")
        images.append(bytes(buf.data()))
    head = struct.pack("<HHH", 0, 1, len(SIZES))
    offset = len(head) + 16 * len(SIZES)
    for s, data in zip(SIZES, images):
        head += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(head + b"".join(images))


if __name__ == "__main__":
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication(sys.argv)
    write_ico(Path(sys.argv[1]))
