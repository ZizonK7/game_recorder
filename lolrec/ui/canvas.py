"""직접 그리는 화면들의 공통 도구: 색, 글꼴, 그림 불러오기, 판."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QToolTip, QWidget

from ..draft import MINE, THEIRS, ChampionCatalog
from ..items import ITEM, PERK, ItemCatalog

TEAM_COLORS = {MINE: QColor("#3987e5"), THEIRS: QColor("#e0453f")}
GOLD = QColor("#e8c26a")
BG = QColor("#07080c")
MUTED = QColor("#8d93a3")
SOFT = QColor("#c5ccda")  # 모델 승률: 예측력이 약해서 내 전적보다 약하게 보인다
PHYSICAL, MAGIC = QColor("#e0873a"), QColor("#5b8cff")
WARN = QColor("#f0a45d")
LEFT, RIGHT = Qt.AlignLeft | Qt.AlignVCenter, Qt.AlignRight | Qt.AlignVCenter


class Canvas(QWidget):
    def __init__(self, catalog: ChampionCatalog, items: ItemCatalog | None = None, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.items = items
        self._images: dict[tuple[str, int], QPixmap] = {}
        self._scaled: dict[tuple, QPixmap] = {}
        self._tips: list[tuple[QRectF, str]] = []  # 마우스를 올리면 보이는 이름 (그릴 때마다 새로 채운다)

    def reload_assets(self) -> None:
        self._images.clear()
        self._scaled.clear()
        self.update()

    def event(self, e) -> bool:
        if e.type() == QEvent.ToolTip:
            text = next((t for r, t in self._tips if r.contains(QPointF(e.pos()))), "")
            QToolTip.showText(e.globalPos(), text, self)
            return True
        return super().event(e)

    def _path(self, kind: str, id_: int) -> Path:
        return self.items.path(kind, id_) if kind in (ITEM, PERK) else self.catalog.path(kind, id_)

    def _image(self, kind: str, champ: int) -> QPixmap | None:
        if champ <= 0:
            return None
        key = (kind, champ)
        if key not in self._images:
            path = self._path(kind, champ)
            self._images[key] = QPixmap(str(path)) if path.exists() else QPixmap()
        pm = self._images[key]
        return None if pm.isNull() else pm

    def _draw_cover(self, p: QPainter, r: QRectF, kind: str, champ: int, top: float = 0.5) -> bool:
        """그림을 r 에 꽉 차게(넘치는 부분은 잘라서) 그린다. top: 세로로 넘칠 때 위쪽에서 자를 비율."""
        pm = self._image(kind, champ)
        if pm is None:
            return False
        ratio = self.devicePixelRatioF()
        w, h = max(1, round(r.width() * ratio)), max(1, round(r.height() * ratio))
        key = (kind, champ, w, h)
        if key not in self._scaled:
            if len(self._scaled) > 120:  # 창 크기를 계속 바꾸면 쌓이므로
                self._scaled.clear()
            big = pm.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            self._scaled[key] = big.copy((big.width() - w) // 2, int((big.height() - h) * top), w, h)
        p.drawPixmap(r, self._scaled[key], QRectF(0, 0, w, h))
        return True

    def _font(self, px: float, weight=QFont.Bold) -> QFont:
        f = QFont(self.font())
        f.setFamilies(["Bahnschrift", "Malgun Gothic", *f.families()])
        f.setWeight(weight)
        f.setPixelSize(max(11, round(px)))
        return f

    def _width(self, text: str, px: float, weight=QFont.Bold) -> float:
        return QFontMetricsF(self._font(px, weight)).horizontalAdvance(text) + 2

    def _text(self, p: QPainter, r: QRectF, text: str, px: float, color=Qt.white, flags=Qt.AlignCenter,
              weight=QFont.Bold) -> None:
        p.setFont(self._font(px, weight))
        p.setPen(QColor(color))
        p.drawText(r, int(flags) | Qt.TextSingleLine, p.fontMetrics().elidedText(text, Qt.ElideRight, int(r.width())))

    def _box(self, p: QPainter, r: QRectF, u: float, accent: QColor, side: str, border: QColor | None = None) -> None:
        """어두운 판. accent 색 줄을 위(top)나 왼쪽(left)에 긋는다."""
        p.setPen(QPen(border or QColor(255, 255, 255, 32), 1))
        p.setBrush(QColor(9, 11, 18, 232))
        p.drawRoundedRect(r, 5 * u, 5 * u)
        p.fillRect(QRectF(r.left(), r.top(), r.width(), 3 * u) if side == "top" else
                   QRectF(r.left(), r.top(), 5 * u, r.height()), accent)
