"""룬과 아이템 카드: 많이들 가는 것 / 이 조합에서 평소보다 더 고르는 것 / 내가 산 것.

밴픽 화면(draft_view)과 게임 중 옆 칸(BuildPanel)이 같은 카드를 쓴다. 산 아이템에는 금색 테두리를 친다.
승률은 보여주지 않고, 게임 중에는 추천을 바꾸지 않는다 (게임 전에 정해진 자료).
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen

from ..builds import Build, ItemPath, Shift
from ..draft import MINE
from ..items import DONE, ITEM, PART, PERK, START
from ..live_game import LiveGame, Purchase
from .canvas import BG, GOLD, LEFT, MUTED, RIGHT, TEAM_COLORS, Canvas

HEAD, FOOT, NOTE = 42.0, 24.0, 46.0
RUNES, PATH, SHIFT = 50.0, 48.0, 40.0
SHIFT_COLOR = QColor("#6b7489")


class BuildCards(Canvas):
    def _icon(self, p: QPainter, r: QRectF, kind: str, id_: int, u: float, state: str = "") -> None:
        """state: "own" = 산 것, "wait" = 아직 안 산 것, "" = 구분하지 않음."""
        p.setOpacity(0.5 if state == "wait" else 1.0)
        if kind == ITEM:
            p.fillRect(r, QColor("#171a22"))
        if not self._draw_cover(p, r, kind, id_) and kind == PERK:
            p.fillRect(r, QColor("#171a22"))
        p.setOpacity(1.0)
        if state == "own":
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(GOLD, 2 * u))
            p.drawRect(r)
        self._tips.append((QRectF(r), self.items.name(kind, id_)))

    def _card(self, p: QPainter, x: float, y: float, w: float, h: float, title: str, right: str, accent: QColor,
              tone: QColor, u: float) -> None:
        self._box(p, QRectF(x, y, w, h), u, accent, "top")
        head = QRectF(x + 12 * u, y + 4 * u, w - 24 * u, 32 * u)
        self._text(p, head, title, 15 * u, tone, LEFT)
        self._text(p, head, right, 12 * u, MUTED, RIGHT)
        p.fillRect(QRectF(x + 1, y + 37 * u, w - 2, 1), QColor(255, 255, 255, 22))

    def _note(self, p: QPainter, x: float, y: float, w: float, text: str, u: float) -> None:
        self._text(p, QRectF(x + 12 * u, y + HEAD * u, w - 24 * u, (NOTE - 8) * u), text, 15 * u, MUTED)

    # ---- 카드 (그린 높이를 돌려준다)
    def _paint_popular(self, p: QPainter, x: float, y: float, w: float, b: Build, u: float,
                       owned: set[int] | None = None) -> float:
        rows = (RUNES if b.runes else 0) + PATH * len(b.items)
        h = (HEAD + (rows + FOOT if rows else NOTE)) * u
        self._card(p, x, y, w, h, "MOST POPULAR", "PICK RATE" if rows else "", TEAM_COLORS[MINE], QColor("#7db8ff"), u)
        if not rows:
            self._note(p, x, y, w, b.popular_note, u)
            return h
        top, inner = y + HEAD * u, w - 24 * u
        if b.runes:
            self._paint_runes(p, QRectF(x + 12 * u, top, inner, RUNES * u), b.runes[0], u)
            top += RUNES * u
        for path in b.items:
            self._paint_path(p, QRectF(x + 12 * u, top, inner, PATH * u), path, u, owned)
            top += PATH * u
        self._text(p, QRectF(x + 12 * u, y + h - 22 * u, inner, 17 * u), b.source, 12 * u, MUTED, LEFT)
        return h

    def _paint_shifts(self, p: QPainter, x: float, y: float, w: float, b: Build, u: float,
                      owned: set[int] | None = None) -> float:
        """게임 중(owned 가 있으면)에는 이미 바꿀 수 없는 룬은 뺀다."""
        rows = [(ITEM, s) for s in b.item_shifts]
        if owned is None:
            rows = [(PERK, s) for s in b.rune_shifts] + rows
        h = (HEAD + (SHIFT * len(rows) + 6 if rows else NOTE)) * u
        self._card(p, x, y, w, h, "FOR THIS DRAFT", "USUAL → NOW" if rows else "", SHIFT_COLOR, QColor("#cfd5e3"), u)
        if not rows:
            self._note(p, x, y, w, b.shift_note, u)
        for i, (kind, s) in enumerate(rows):
            self._paint_shift(p, QRectF(x + 12 * u, y + (HEAD + SHIFT * i) * u, w - 24 * u, SHIFT * u), kind, s, u, owned)
        return h

    def _paint_brief(self, p: QPainter, x1: float, x2: float, bottom: float, w: float, b: Build, u: float) -> None:
        """확정하기 전: 핵심 룬과 첫 번째 아이템 순서만 한 줄로."""
        h = 56 * u
        y = bottom - h
        if b.runes or b.items:
            self._box(p, QRectF(x1, y, w, h), u, TEAM_COLORS[MINE], "left")
            x = x1 + 14 * u
            if b.runes:
                self._icon(p, QRectF(x, y + 9 * u, 38 * u, 38 * u), PERK, b.runes[0].perks[0], u)
                x += 46 * u
            if b.items:
                self._paint_path(p, QRectF(x, y, x1 + w - 12 * u - x, h), b.items[0], u, None, start=False)
        rows = [(PERK, s) for s in b.rune_shifts[:1]] + [(ITEM, s) for s in b.item_shifts[:3]]
        if rows:
            self._box(p, QRectF(x2, y, w, h), u, SHIFT_COLOR, "left")
            cell = (w - 20 * u) / 4
            for i, (kind, s) in enumerate(rows):
                x = x2 + 14 * u + cell * i
                self._icon(p, QRectF(x, y + 13 * u, 30 * u, 30 * u), kind, s.id, u)
                self._text(p, QRectF(x + 34 * u, y, cell - 36 * u, h), f"{s.here:.0%}", 14 * u, flags=LEFT)

    # ---- 줄
    def _paint_runes(self, p: QPainter, r: QRectF, page, u: float) -> None:
        x = r.left()
        for i, perk in enumerate(page.perks[:9]):
            size = (38 if i == 0 else 27 if i < 6 else 17) * u
            self._icon(p, QRectF(x, r.center().y() - size / 2, size, size), PERK, perk, u)
            x += size + (7 if i in (0, 3, 5) else 2) * u
        self._text(p, r, f"{page.share:.0%}", 17 * u, Qt.white, RIGHT, QFont.Black)

    def _paint_path(self, p: QPainter, r: QRectF, path: ItemPath, u: float, owned: set[int] | None,
                    start: bool = True) -> None:
        def state(item: int) -> str:
            return "" if owned is None else "own" if item in owned else "wait"

        x = r.left()
        if start and path.start:
            for item in dict.fromkeys(path.start[:3]):
                self._icon(p, QRectF(x, r.center().y() - 11 * u, 22 * u, 22 * u), ITEM, item, u, state(item))
                x += 25 * u
            x += 7 * u
        for item in path.core[:5]:
            self._icon(p, QRectF(x, r.center().y() - 18 * u, 36 * u, 36 * u), ITEM, item, u, state(item))
            x += 41 * u
        self._text(p, r, f"{path.share:.0%}", 17 * u, Qt.white, RIGHT, QFont.Black)

    def _paint_shift(self, p: QPainter, r: QRectF, kind: str, s: Shift, u: float, owned: set[int] | None) -> None:
        state = "" if owned is None else "own" if s.id in owned else "wait"
        self._icon(p, QRectF(r.left(), r.center().y() - 16 * u, 32 * u, 32 * u), kind, s.id, u, state)
        text = f"{s.usual:.0%} → {s.here:.0%}"
        room = self._width(text, 16 * u, QFont.Black) + 8 * u
        self._text(p, r.adjusted(42 * u, 0, -room, 0), self.items.name(kind, s.id), 14 * u, flags=LEFT)
        self._text(p, r, text, 16 * u, Qt.white, RIGHT, QFont.Black)


class BuildPanel(BuildCards):
    """게임 중에 옆에 두는 칸: 게임 시작 때 고정한 추천과 내가 산 아이템."""

    PER_ROW, MAX_ITEMS = 6, 18

    def __init__(self, catalog, items, parent=None):
        super().__init__(catalog, items, parent)
        self.build: Build | None = None
        self.game: LiveGame | None = None
        self.ended = False
        self.setMinimumWidth(270)
        self.setMaximumWidth(400)

    def reset(self, build: Build | None = None) -> None:
        self.build, self.game, self.ended = build, None, False
        self.update()

    def set_build(self, build: Build | None) -> None:
        self.build = build
        self.update()

    def set_game(self, game: LiveGame) -> None:
        self.game, self.ended = game, False
        self.update()

    def set_ended(self) -> None:
        self.ended = True
        self.update()

    def owned(self) -> set[int]:
        return {x.item for x in self.game.purchases} if self.game else set()

    def bought(self) -> list[Purchase]:
        """보여줄 아이템: 시작 아이템과 완성품을 처음 산 순서대로, 게임 중에는 뒤에 지금 가진 재료도 (소모품은 뺀다)."""
        out: dict[int, Purchase] = {}
        for x in self.game.purchases if self.game else []:
            if self.items.type(x.item) in (DONE, START):
                out.setdefault(x.item, x)
        if self.game and not self.ended:
            held = set(self.game.items)
            out |= {x.item: x for x in self.game.purchases if x.item in held and self.items.type(x.item) == PART}
        return list(out.values())[-self.MAX_ITEMS:]

    def paintEvent(self, _e) -> None:
        self._tips = []
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
        p.fillRect(self.rect(), BG)
        u = min(self.width() / 344, self.height() / 720)
        w = min(344 * u, self.width()) - 16 * u
        x, y = (self.width() - w) / 2, 10 * u
        if self.build:
            owned = self.owned()
            y += self._paint_popular(p, x, y, w, self.build, u, owned) + 10 * u
            y += self._paint_shifts(p, x, y, w, self.build, u, owned) + 10 * u
        self._paint_bought(p, x, y, w, u)

    def _paint_bought(self, p: QPainter, x: float, y: float, w: float, u: float) -> None:
        items = self.bought()
        rows = max(1, -(-len(items) // self.PER_ROW))
        h = (HEAD + (rows * 62 + 4 if items else NOTE)) * u
        self._card(p, x, y, w, h, "MY ITEM ORDER" if self.ended else "MY ITEMS", "", GOLD, GOLD, u)
        if not items:
            self._note(p, x, y, w, "아이템을 읽지 못했습니다" if self.ended else "아직 산 아이템이 없습니다", u)
            return
        cell = (w - 16 * u) / self.PER_ROW
        for i, item in enumerate(items):
            left, top = x + 8 * u + cell * (i % self.PER_ROW), y + (HEAD + 2 + 62 * (i // self.PER_ROW)) * u
            size = (28 if self.items.type(item.item) == PART else 38) * u  # 재료는 작게
            self._icon(p, QRectF(left + (cell - size) / 2, top + 38 * u - size, size, size), ITEM, item.item, u)
            when = "–" if item.time is None else f"{int(item.time) // 60}:{int(item.time) % 60:02d}"
            self._text(p, QRectF(left, top + 39 * u, cell, 17 * u), when, 12 * u, MUTED)
