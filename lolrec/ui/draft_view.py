"""대회 중계 느낌의 밴픽 화면 (보기 전용). 중계처럼 화면 글씨는 영어로 쓴다.

  위    : 중계의 선수 카메라 자리 (_paint_stage). 지금 고르는 챔피언 그림을 가리지 않게 후보를 양옆에 둔다
          (왼쪽: 내가 자주 하는 챔피언 / 오른쪽: 승률 모델). 그림 아래에 고른 챔피언의 전적과 모델 승률
  가운데: 한 줄 띠 (_paint_header). 양 팀 밴과 조합 요약, 내 차례 표시
  아래  : 양 팀 픽 5칸과 남은 시간. 이름은 초상화를 가리지 않게 그림 아래에 쓴다

금색은 "나"(내 차례, 내 픽)에만 쓴다. 다른 강조는 팀 색으로 한다.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QToolButton, QWidget

from ..advisor import Advice, Advisor, Suggestion, team_shape
from ..draft import MINE, NO_BAN, TEAM_SIZE, THEIRS, ChampionCatalog, Draft, Slot
from ..draft_text import draft_text

POSITIONS = {"top": "TOP", "jungle": "JUNGLE", "middle": "MID", "bottom": "BOT", "utility": "SUPPORT"}
TEAM_NAMES = {MINE: "OUR TEAM", THEIRS: "ENEMY"}
TIERS = {"플래티넘": "Platinum"}
TEAM_COLORS = {MINE: QColor("#3987e5"), THEIRS: QColor("#e0453f")}
GOLD = QColor("#e8c26a")
BG = QColor("#07080c")
MUTED = QColor("#8d93a3")
SOFT = QColor("#c5ccda")  # 모델 승률: 예측력이 약해서 내 전적보다 약하게 보인다
PHYSICAL, MAGIC = QColor("#e0873a"), QColor("#5b8cff")
WARN = QColor("#f0a45d")
LEFT, RIGHT = Qt.AlignLeft | Qt.AlignVCenter, Qt.AlignRight | Qt.AlignVCenter
NOTICE_SEC = 8.0
BASE_W, BASE_H = 1340.0, 760.0


class DraftView(QWidget):
    def __init__(self, catalog: ChampionCatalog, advisor: Advisor | None = None, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.advisor = advisor
        self.advice: Advice | None = None
        self.draft: Draft | None = None
        self.live = False
        self.title = ""
        self.empty_text = "밴픽이 시작되면 여기에 실시간으로 보입니다"
        self._deadline = 0.0
        self._notice: tuple[str, float] = ("", 0.0)  # 순서/포지션이 바뀌었다는 안내와 사라질 시각
        self._images: dict[tuple[str, int], QPixmap] = {}
        self._scaled: dict[tuple, QPixmap] = {}
        self.setMinimumSize(480, 300)
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self.update)
        self.copy_btn = QToolButton(self)
        self.copy_btn.setText("COPY TEXT")
        self.copy_btn.setToolTip("지금 밴픽 상황을 글로 복사합니다 (LLM 등에 붙여 넣기)")
        self.copy_btn.setCursor(Qt.PointingHandCursor)
        self.copy_btn.setFocusPolicy(Qt.NoFocus)
        self.copy_btn.clicked.connect(self.copy_text)
        self.copy_btn.hide()
        self._copied = QTimer(self)
        self._copied.setSingleShot(True)
        self._copied.setInterval(1800)
        self._copied.timeout.connect(lambda: self.copy_btn.setText("COPY TEXT"))

    # ------------------------------------------------------------------ public
    def set_draft(self, draft: Draft | None, live: bool = False, title: str = "", empty_text: str = "") -> None:
        if live and draft and self.live and self.draft:
            self._detect_change(self.draft, draft)
        else:
            self._notice = ("", 0.0)
        self.draft, self.live, self.title = draft, live, title
        self._update_advice()
        if empty_text:
            self.empty_text = empty_text
        if live and draft:
            self._deadline = time.monotonic() + draft.time_left
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
        self.copy_btn.setVisible(draft is not None)
        self.update()

    def set_live(self, live: bool) -> None:
        self.set_draft(self.draft, live, self.title)

    def reload_assets(self) -> None:
        self._images.clear()
        self._scaled.clear()
        self._update_advice()
        self.update()

    def text(self) -> str:
        if self.draft is None:
            return ""
        return draft_text(self.draft, self.catalog, self.advice, self.advisor.model if self.advisor else None,
                          self.live, self.time_left(), self.title)

    def copy_text(self) -> None:
        if self.draft is None:
            return
        QApplication.clipboard().setText(self.text())
        self.copy_btn.setText("COPIED")
        self._copied.start()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        u = min(self.width() / BASE_W, self.height() / BASE_H)
        w, h = max(76, round(104 * u)), max(20, round(30 * u))
        self.copy_btn.setGeometry(self.width() - w - round(18 * u), max(4, round(14 * u)), w, h)
        self.copy_btn.setStyleSheet(
            "QToolButton { background: rgba(9, 11, 18, 225); color: #c5ccda; border: 1px solid #3a4152; padding: 0;"
            f" border-radius: 4px; font-family: Bahnschrift, 'Malgun Gothic'; font-weight: 700;"
            f" font-size: {max(11, round(13 * u))}px; }}"
            "QToolButton:hover { background: #1b2230; color: white; }")

    def _detect_change(self, old: Draft, new: Draft) -> None:
        """픽 순서 교환, 포지션 교환, 챔피언 교환을 알아차리면 잠시 안내한다 (추천은 매번 새로 계산된다)."""
        a, b = old.me, new.me
        if a is None or b is None:
            return
        text = ""
        if a.turn and b.turn and a.turn != b.turn:
            text = f"PICK ORDER {a.turn} → {b.turn}"
        elif a.position != b.position and a.position and b.position:
            text = f"ROLE {POSITIONS.get(a.position, '')} → {POSITIONS.get(b.position, '')}"
        elif a.locked and b.locked and a.champion != b.champion:
            text = f"TRADED → {self.name(b.champion)}"
        if text:
            self._notice = (text, time.monotonic() + NOTICE_SEC)

    def name(self, champ: int) -> str:
        return self.catalog.english(champ)

    def notice(self) -> str:
        return self._notice[0] if time.monotonic() < self._notice[1] else ""

    def my_turn(self) -> bool:
        me = self.draft.me if self.live and self.draft else None
        return bool(me and me.active)

    def headline(self) -> str:
        """가운데 띠의 글: 지금 내가 할 일."""
        if not self.live:
            return "DRAFT COMPLETE"
        me = self.draft.me
        if me is None:
            return ""
        if me.active:
            return "YOUR BAN" if me.active == "ban" else "YOUR PICK"
        if me.locked:
            return "LOCKED IN"
        return f"MY PICK #{me.turn}" if me.turn else ""

    def _update_advice(self) -> None:
        self.advice = self.advisor.advise(self.draft) if self.advisor and self.draft else None

    def time_left(self) -> float:
        return max(0.0, self._deadline - time.monotonic()) if self.live else 0.0

    def focus(self) -> tuple[str, Slot] | None:
        """크게 보여줄 챔피언: 저장된 밴픽이면 내 챔피언, 진행 중이면 지금 고르는 챔피언 -> 마지막 픽 -> 내 챔피언."""
        d = self.draft
        if d is None:
            return None
        slots = [(MINE, s) for s in d.mine] + [(THEIRS, s) for s in d.theirs]
        shown = [x for x in slots if x[1].champion > 0]
        mine = [x for x in shown if x[1].is_me]
        if not self.live:
            return next(iter(mine or shown), None)
        choosing = [x for x in shown if x[1].active == "pick"]
        last = sorted((x for x in shown if x[1].locked and x[1].order), key=lambda x: -x[1].order)
        return next(iter([x for x in choosing if x[1].is_me] or choosing or last or mine), None)

    # ------------------------------------------------------------------ helpers
    def _image(self, kind: str, champ: int) -> QPixmap | None:
        if champ <= 0:
            return None
        key = (kind, champ)
        if key not in self._images:
            path = self.catalog.path(kind, champ)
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

    # ------------------------------------------------------------------ painting
    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
        w, h = float(self.width()), float(self.height())
        p.fillRect(self.rect(), BG)
        u = min(w / BASE_W, h / BASE_H)
        if self.draft is None:
            self._text(p, QRectF(0, 0, w, h), self.empty_text, 22 * u, MUTED)
            return
        strip_h, head_h = h * 0.303, 48 * u
        stage = QRectF(0, 0, w, h - strip_h - head_h)
        strip = QRectF(0, h - strip_h, w, strip_h)
        center_w = w * 0.166
        self._paint_stage(p, stage, u)
        self._paint_header(p, QRectF(0, stage.bottom(), w, head_h), center_w, u)
        slot_w = (w - center_w) / (2 * TEAM_SIZE)
        for team, slots, x0 in ((MINE, self.draft.mine, 0.0), (THEIRS, self.draft.theirs, w - slot_w * TEAM_SIZE)):
            for i in range(TEAM_SIZE):
                r = QRectF(x0 + i * slot_w, strip.top(), slot_w, strip_h)
                self._paint_slot(p, r, team, slots[i] if i < len(slots) else Slot(), u)
        self._paint_center(p, QRectF((w - center_w) / 2, strip.top(), center_w, strip_h), u)
        self._paint_timer(p, strip, u)

    def _paint_icon(self, p: QPainter, r: QRectF, champ: int, banned: bool, u: float) -> None:
        p.fillRect(r, QColor("#171a22"))
        if champ > 0:
            if banned:
                p.setOpacity(0.6)
            if not self._draw_cover(p, r, "icon", champ):
                self._text(p, r, self.name(champ), 11 * u)
            p.setOpacity(1.0)
        if banned and champ == NO_BAN:  # 아직 밴하지 않은 빈칸과 헷갈리지 않게 글로 쓴다
            p.setPen(QPen(QColor(150, 158, 176, 120), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRect(r.adjusted(0.5, 0.5, -0.5, -0.5))
            if r.height() >= 22:
                half = r.height() * 0.4
                for text, y in (("NO", r.center().y() - half), ("BAN", r.center().y())):
                    self._text(p, QRectF(r.left(), y, r.width(), half), text, 12.5 * u, SOFT)
            else:  # 아주 작은 창
                self._text(p, r, "–", 14 * u, SOFT)
        elif banned and champ > 0:
            p.setPen(QPen(QColor(255, 255, 255, 210), max(1.2, 1.8 * u)))
            p.drawLine(r.topLeft() + QPointF(3 * u, 3 * u), r.bottomRight() - QPointF(3 * u, 3 * u))

    def _paint_stage(self, p: QPainter, r: QRectF, u: float) -> None:
        """중계의 카메라 자리. 다른 것(웹캠 등)으로 바꾸려면 여기만 바꾸면 된다."""
        p.save()
        p.setClipRect(r)
        bg = QLinearGradient(r.topLeft(), r.topRight())
        bg.setColorAt(0, QColor("#0f2038"))
        bg.setColorAt(0.5, QColor("#0a0c14"))
        bg.setColorAt(1, QColor("#35131a"))
        p.fillRect(r, bg)
        found = self.focus()
        options = bool(self.live and self.advice and (self.advice.favorites or self.advice.model_picks))
        if found is None:
            if options:
                self._paint_start(p, r, u)
            else:
                self._text(p, r, "WAITING FOR PICKS" if self.live else "", 24 * u, MUTED)
        else:
            self._paint_focus(p, r, found, options, u)
        if self.notice() and self.live:
            self._paint_notice(p, r, u)
        p.restore()

    def _paint_focus(self, p: QPainter, r: QRectF, found: tuple[str, Slot], options: bool, u: float) -> None:
        """챔피언 그림을 가운데에 두고, 후보는 양옆, 전적 띠는 그림 아래."""
        team, s = found
        current = self.advice.current if self.advice else None
        if current:  # 내가 챔피언을 띄웠으면 그림과 아래 띠가 같은 챔피언이어야 한다
            team, s = MINE, self.draft.me
        self._draw_cover(p, r, "splash", s.champion, top=0.14)
        if options:
            side = QLinearGradient(r.topLeft(), r.topRight())
            for at, alpha in ((0, 225), (0.25, 185), (0.36, 12), (0.64, 12), (0.75, 185), (1, 225)):
                side.setColorAt(at, QColor(6, 8, 13, alpha))
            p.fillRect(r, side)
        shade = QLinearGradient(r.topLeft(), r.bottomLeft())
        shade.setColorAt(0.64, QColor(6, 8, 13, 0))
        shade.setColorAt(1, QColor(6, 8, 13, 230))
        p.fillRect(r, shade)
        if options:
            w, y = 344 * u, r.top() + 56 * u
            a, lines = self.advice, self._basis()
            if a.favorites:
                self._paint_panel(p, r.left() + 18 * u, y, w, a.favorites, False, () if a.model_picks else lines, u)
            if a.model_picks:
                self._paint_panel(p, r.right() - 18 * u - w, y, w, a.model_picks, True, lines, u)
        bottom = r.bottom() - 16 * u
        if current and not options:
            self._text(p, QRectF(r.left(), r.bottom() - 26 * u, r.width(), 20 * u), " · ".join(self._basis()), 12 * u,
                       MUTED)
            bottom = r.bottom() - 32 * u
        self._paint_bar(p, r, bottom, s, team, current, u)  # 내 챔피언이면 전적과 모델 승률을 항상 보여준다

    def _paint_start(self, p: QPainter, r: QRectF, u: float) -> None:
        """아직 아무도 챔피언을 안 띄웠을 때: 내 순서와 포지션, 가운데에 넓은 후보 판 두 개."""
        me = self.draft.me
        parts = [(f"PICK ORDER #{me.turn}", GOLD)] if me.turn else []
        parts += [(" · ".join(x for x in ("ME", POSITIONS.get(me.position, "")) if x), QColor(Qt.white)),
                  ("WAITING FOR PICKS", MUTED)]
        if not self.notice():  # 안내가 뜨는 동안은 같은 자리에 안내를 보여준다
            pad = 18 * u
            widths = [self._width(t, 15 * u) + 2 * pad for t, _ in parts]
            box = QRectF(r.center().x() - sum(widths) / 2, r.top() + 14 * u, sum(widths), 38 * u)
            self._box(p, box, u, GOLD, "top")
            x = box.left()
            for i, ((text, color), cell) in enumerate(zip(parts, widths)):
                self._text(p, QRectF(x, box.top() + 2 * u, cell, box.height() - 2 * u), text, 15 * u, color)
                if i:
                    p.fillRect(QRectF(x, box.top() + 12 * u, 1, 15 * u), QColor(255, 255, 255, 50))
                x += cell
        columns = [c for c in ((self.advice.favorites, False), (self.advice.model_picks, True)) if c[0]]
        w, gap, h = 560 * u, 26 * u, self._panel_height((), u)
        x = r.center().x() - (len(columns) * w + (len(columns) - 1) * gap) / 2
        top, foot = r.top() + 60 * u, 30 * u
        y = top + max(0.0, (r.bottom() - foot - top - h) / 2)
        for cards, by_model in columns:
            self._paint_panel(p, x, y, w, cards, by_model, (), u)
            x += w + gap
        self._text(p, QRectF(r.left(), y + h + 6 * u, r.width(), 20 * u), " · ".join(self._basis()), 12 * u, MUTED)

    def _paint_notice(self, p: QPainter, r: QRectF, u: float) -> None:
        w = self._width(self.notice(), 17 * u) + 40 * u
        box = QRectF(r.center().x() - w / 2, r.top() + 14 * u, w, 36 * u)
        self._box(p, box, u, MAGIC, "left", QColor(91, 140, 255, 130))
        self._text(p, box.adjusted(5 * u, 0, 0, 0), self.notice(), 17 * u)

    def _paint_bar(self, p: QPainter, r: QRectF, bottom: float, s: Slot, team: str, info: Suggestion | None,
                   u: float) -> None:
        """챔피언 이름 띠. 내 챔피언이면 내 전적과 모델 승률을 나란히."""
        w, h = 600 * u, 64 * u
        box = QRectF(r.center().x() - w / 2, bottom - h, w, h)
        tone = GOLD if s.is_me else TEAM_COLORS[team]
        border = QColor(tone)
        border.setAlpha(165)
        self._box(p, box, u, tone, "left", border)
        inner = box.adjusted(20 * u, 0, -18 * u, 0)
        stats = []  # (이름, 값, 크기, 색)
        if info:
            t = info.record
            stats.append(("MY RECORD", f"{t.wins}W {t.games - t.wins}L" if t.games else "NEW", 23, Qt.white))
            if t.games:
                stats.append(("MY WIN RATE", f"{t.rate:.0%}", 23, Qt.white))
            if info.model is not None:
                stats.append(("MODEL", f"{info.model:.1%}", 20, SOFT))
        cell = 106 * u
        name_w = inner.width() - cell * len(stats)
        who = "MY PICK" if s.is_me else TEAM_NAMES[team]
        state = "" if s.locked or not self.live else "PICKING" if s.active == "pick" else "PLANNED"
        caption = " · ".join(x for x in (who, POSITIONS.get(s.position, ""), state) if x)
        name = self.name(s.champion).upper()
        self._text(p, QRectF(inner.left(), box.top() + 7 * u, name_w, 32 * u), name, (26 if len(name) <= 11 else 20) * u,
                   flags=LEFT, weight=QFont.Black)
        self._text(p, QRectF(inner.left(), box.top() + 39 * u, name_w, 18 * u), caption, 13 * u,
                   GOLD if s.is_me else tone.lighter(140), LEFT)
        for i, (label, value, px, color) in enumerate(stats):
            x = inner.right() - cell * (len(stats) - i)
            self._text(p, QRectF(x, box.top() + 7 * u, cell, 32 * u), value, px * u, color, RIGHT, QFont.Black)
            if self._width(label, 12 * u) > cell - 4 * u:  # 작은 창
                label = label.removeprefix("MY ")
            self._text(p, QRectF(x, box.top() + 39 * u, cell, 18 * u), label, 12 * u, MUTED, RIGHT)

    # ---- 추천 / 조합
    def _basis(self) -> tuple[str, ...]:
        m = self.advisor.model
        if m is None:
            return (f"Based on my {self.advice.games} saved games",)
        return (f"Model: {TIERS.get(m.tier, m.tier)}, {m.games:,} games ({m.patches})",
                "Weak predictor, use it only to compare picks")

    def _fit(self, champ: int) -> str:
        """이 챔피언이 우리 조합에 채워 주는 것 (3명 이상 뽑혔을 때부터)."""
        t = self.catalog.traits(champ)
        shape = team_shape([s.champion for s in self.draft.mine if s.locked and not s.is_me], self.catalog.traits)
        if not t or shape.known < 3:
            return ""
        if shape.magic < 1 and t["damage"] == "magic":
            return "+ AP"
        if shape.physical < 1 and t["damage"] == "physical":
            return "+ AD"
        if not shape.tanks and t["durability"] >= 3:
            return "+ FRONTLINE"
        if not shape.control and t["control"] >= 3:
            return "+ CC"
        return ""

    @staticmethod
    def _panel_height(foot: tuple[str, ...], u: float) -> float:
        return (38 + 3 * 70 + 6 + (len(foot) * 17 + 12 if foot else 0)) * u

    def _paint_panel(self, p: QPainter, x: float, y: float, w: float, cards: list[Suggestion], by_model: bool,
                     foot: tuple[str, ...], u: float) -> None:
        """후보 판 하나: 내가 자주 하는 챔피언(내 전적) 또는 모델 픽(예상 승률)."""
        box = QRectF(x, y, w, self._panel_height(foot, u))
        self._box(p, box, u, QColor("#6b7489") if by_model else TEAM_COLORS[MINE], "top")
        head = QRectF(x + 12 * u, y + 4 * u, w - 24 * u, 32 * u)
        title = "MODEL PICKS" if by_model else "MY MOST PLAYED"
        pos = POSITIONS.get(self.draft.me.position, "")
        self._text(p, head, f"{title} · {pos}" if pos else title, 15 * u,
                   QColor("#cfd5e3") if by_model else QColor("#7db8ff"), LEFT)
        self._text(p, head, "EXPECTED WIN" if by_model else "MY RECORD", 12 * u, MUTED, RIGHT)
        p.fillRect(QRectF(x + 1, y + 37 * u, w - 2, 1), QColor(255, 255, 255, 22))
        for i, s in enumerate(cards):
            self._paint_option(p, QRectF(x + 7 * u, y + (42 + 70 * i) * u, w - 14 * u, 66 * u), s, by_model, u)
        for i, line in enumerate(foot):
            if self._width(line, 12 * u) > w - 24 * u:  # 작은 창
                line = line.split(",")[0]
            top = box.bottom() - ((len(foot) - i) * 17 + 6) * u
            self._text(p, QRectF(x + 12 * u, top, w - 24 * u, 17 * u), line, 12 * u, MUTED, LEFT)

    def in_both(self, champ: int) -> bool:
        """내가 자주 하는 챔피언이면서 모델 픽이기도 한 챔피언."""
        a = self.advice
        return bool(a) and all(any(s.champion == champ for s in cards) for cards in (a.favorites, a.model_picks))

    def _paint_option(self, p: QPainter, r: QRectF, s: Suggestion, by_model: bool, u: float) -> None:
        chosen = self.advice.current is not None and s.champion == self.advice.current.champion
        both = self.in_both(s.champion)
        fill, edge = QColor(255, 255, 255, 6), None
        if chosen:
            fill, edge = QColor(232, 194, 106, 30), QPen(GOLD, 2 * u)
        elif both:
            fill, edge = QColor(57, 135, 229, 32), QPen(QColor(57, 135, 229, 90), 1)
        p.setPen(edge or Qt.NoPen)
        p.setBrush(fill)
        p.drawRoundedRect(r, 5 * u, 5 * u)
        size = 46 * u
        self._paint_icon(p, QRectF(r.left() + 8 * u, r.center().y() - size / 2, size, size), s.champion, False, u)
        t = s.record
        record = f"{t.wins}W {t.games - t.wins}L"
        left, right = r.left() + 65 * u, r.right() - 9 * u
        line1, line2 = QRectF(left, r.top() + 8 * u, right - left, 28 * u), QRectF(left, r.top() + 37 * u, right - left,
                                                                                20 * u)
        # 윗줄: 이름 (+ BOTH) ........ 큰 숫자
        big, px, tone = (f"{s.model:.1%}", 19 * u, SOFT) if by_model else (record, 21 * u, QColor(Qt.white))
        self._text(p, line1, big, px, tone, RIGHT, QFont.Black)
        pill_w = self._width("BOTH", 12 * u) + 10 * u if both else 0.0
        room = line1.width() - self._width(big, px, QFont.Black) - 8 * u - (pill_w + 7 * u if both else 0)
        name = self.name(s.champion)
        name_w = min(room, self._width(name, 18 * u))
        self._text(p, QRectF(left, line1.top(), name_w, line1.height()), name, 18 * u, flags=LEFT)
        if both:
            pill = QRectF(left + name_w + 7 * u, line1.center().y() - 9 * u, pill_w, 18 * u)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(57, 135, 229, 72))
            p.drawRoundedRect(pill, 3 * u, 3 * u)
            self._text(p, pill, "BOTH", 12 * u, QColor("#9ec8ff"))
        # 아랫줄: 다른 갈래의 숫자, 조합에 채워 주는 것 ........ 내 승률
        if by_model:
            note = f"My record {record}" if t.games else "Never played"
        else:
            note = f"Model {s.model:.1%}" if s.model is not None else ""
            self._text(p, line2, f"{t.rate:.0%}", 13 * u, QColor("#8ab8f5") if t.rate >= 0.5 else MUTED, RIGHT)
        self._text(p, line2, note, 13 * u, QColor("#a4acbe"), LEFT)
        fit = self._fit(s.champion)
        if fit:
            skip = self._width(note, 13 * u) + 8 * u if note else 0.0
            self._text(p, line2.adjusted(skip, 0, 0 if by_model else -40 * u, 0), fit, 13 * u, WARN, LEFT)

    # ---- 가운데 띠
    def _paint_header(self, p: QPainter, r: QRectF, center_w: float, u: float) -> None:
        """양 팀 밴(바깥쪽)과 조합 요약(안쪽), 가운데에 내 차례."""
        d = self.draft
        p.fillRect(r, QColor("#0a0d14"))
        team_w = (r.width() - center_w) / 2
        for team, slots, bans, x in ((MINE, d.mine, d.my_bans, r.left()),
                                     (THEIRS, d.theirs, d.their_bans, r.right() - team_w)):
            box = QRectF(x, r.top(), team_w, r.height())
            p.fillRect(QRectF(x, r.top(), team_w, 2 * u), TEAM_COLORS[team])
            inner = box.adjusted(12 * u, 2 * u, -12 * u, 0)
            used = self._paint_bans(p, inner, bans, team == MINE, u) if d.my_bans or d.their_bans else 0.0
            shape = team_shape([s.champion for s in slots if s.locked], self.catalog.traits)
            if shape.known:
                self._paint_shape(p, inner, shape, team == MINE, inner.width() - used - 10 * u, u)
        mid = QRectF(r.left() + team_w, r.top(), center_w, r.height())
        mine = self.my_turn()
        p.fillRect(mid, QColor("#2a210d") if mine else QColor("#07090e"))
        p.fillRect(QRectF(mid.left(), mid.top(), mid.width(), 2 * u), GOLD if mine else QColor("#2a2e39"))
        self._text(p, mid.adjusted(0, 2 * u, 0, 0), self.headline(), (22 if mine else 15) * u,
                   QColor("#f8dc92") if mine else MUTED, weight=QFont.Black)

    def _paint_bans(self, p: QPainter, r: QRectF, bans: list[int], left: bool, u: float) -> float:
        """밴 그림을 바깥쪽 끝에서부터. 쓴 너비를 돌려준다."""
        count = max(TEAM_SIZE, len(self.draft.my_bans), len(self.draft.their_bans))
        icon, gap = 34 * u, 4 * u
        icons_w = count * icon + (count - 1) * gap
        label_w = self._width("BANS", 12 * u) + 7 * u
        if u < 0.7:  # 작은 창에서는 그림만
            label_w = 0.0
        else:
            self._text(p, r, "BANS", 12 * u, MUTED, LEFT if left else RIGHT)
        x = r.left() + label_w if left else r.right() - label_w - icons_w
        for i in range(count):
            box = QRectF(x + i * (icon + gap), r.center().y() - icon / 2, icon, icon)
            self._paint_icon(p, box, bans[i] if i < len(bans) else 0, banned=True, u=u)
        return label_w + icons_w

    def _paint_shape(self, p: QPainter, r: QRectF, shape, left: bool, room: float, u: float) -> None:
        """조합 요약: 피해 종류 비율, 앞라인, 군중 제어. 확정된 챔피언만 센다. 하나도 없는 것은 주황색."""
        px, gap, bar_w = 12 * u, 8 * u, 126 * u
        pills = [(k, n, self._width(f"{k} {n}", px) + 14 * u) for k, n in (("FRONT", shape.tanks),
                                                                          ("CC", shape.control))]
        width = bar_w + sum(w + gap for _, _, w in pills)
        if width > room:  # 창이 좁으면 비율 막대를 줄인다
            bar_w -= width - room
            width = room
        x = r.right() - width if left else r.left()
        total = shape.physical + shape.magic
        ad, ap = f"AD {shape.physical / total:.0%}", f"AP {shape.magic / total:.0%}"
        if bar_w >= self._width(ad, px) + self._width(ap, px):
            row = QRectF(x, r.top() + 6 * u, bar_w, 18 * u)
            self._text(p, row, ad, px, PHYSICAL.lighter(120), LEFT)
            self._text(p, row, ap, px, MAGIC.lighter(120), RIGHT)
        if bar_w > 0:
            bar = QRectF(x, r.top() + 28 * u, bar_w, 6 * u)
            p.fillRect(bar, MAGIC)
            p.fillRect(QRectF(bar.left(), bar.top(), bar_w * shape.physical / total, bar.height()), PHYSICAL)
        x += max(0.0, bar_w) + gap
        for label, n, w in pills:
            box = QRectF(x, r.center().y() - 12 * u, w, 24 * u)
            p.fillRect(box, QColor("#151a27"))
            inner = box.adjusted(6 * u, 0, -6 * u, 0)
            self._text(p, inner, label, px, QColor("#9ea6b8"), LEFT)
            self._text(p, inner, str(n), px, Qt.white if n else WARN, RIGHT)
            x += w + gap

    # ---- 아래 칸
    def _paint_slot(self, p: QPainter, r: QRectF, team: str, s: Slot, u: float) -> None:
        """초상화 위에는 글씨를 쓰지 않는다. 이름과 포지션은 아래 칸에, 차례 번호는 빈 칸에만."""
        color = TEAM_COLORS[team]
        art = r.adjusted(0, 4 * u, 0, -50 * u)
        foot = QRectF(r.left(), art.bottom(), r.width(), r.bottom() - art.bottom())
        g = QLinearGradient(art.topLeft(), art.bottomLeft())
        g.setColorAt(0, QColor("#1a1e29"))
        g.setColorAt(1, color.darker(420))
        p.fillRect(art, g)
        if s.champion > 0:
            p.setOpacity(1.0 if s.locked or not self.live else 0.55)
            if not self._draw_cover(p, art, "portrait", s.champion, top=0.15):
                self._draw_cover(p, art, "icon", s.champion)
            p.setOpacity(1.0)
        elif self.live and s.turn:
            self._text(p, art, str(s.turn), 40 * u, GOLD if s.is_me else QColor(255, 255, 255, 60), weight=QFont.Black)
        p.fillRect(foot, QColor("#141109") if s.is_me else QColor("#0b0d13"))
        p.fillRect(QRectF(foot.left(), foot.top(), foot.width(), 3 * u), GOLD if s.is_me else color)
        name = self.name(s.champion).upper()
        px = 17 * u if len(name) <= 9 else 13 * u if len(name) <= 13 else 11 * u
        self._text(p, QRectF(foot.left() + 3 * u, foot.top() + 5 * u, foot.width() - 6 * u, 24 * u), name, px,
                   weight=QFont.Black)
        action = {"ban": "BANNING", "pick": "PICKING"}.get(s.active, "") if self.live else ""
        label = action or " · ".join(x for x in ("ME" if s.is_me else "", POSITIONS.get(s.position, "")) if x)
        tone = GOLD if s.is_me else color.lighter(140) if action else MUTED
        self._text(p, QRectF(foot.left(), foot.top() + 28 * u, foot.width(), 18 * u), label, 13 * u, tone)
        if action:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(GOLD if s.is_me else color, 3 * u))
            p.drawRect(r.adjusted(2 * u, 5 * u, -2 * u, -2 * u))
        p.fillRect(QRectF(r.right() - 1, r.top(), 1, r.height()), QColor(0, 0, 0))

    def _paint_center(self, p: QPainter, r: QRectF, u: float) -> None:
        d = self.draft
        p.fillRect(r, QColor(0, 0, 0))
        half = r.width() / 2
        for team, x in ((MINE, r.left()), (THEIRS, r.left() + half)):
            on = self.live and team in d.acting
            self._text(p, QRectF(x, r.top() + 18 * u, half, 28 * u), TEAM_NAMES[team], 18 * u,
                       Qt.white if on or not self.live else MUTED, weight=QFont.Black)
            p.fillRect(QRectF(x + half * 0.2, r.top() + 50 * u, half * 0.6, 4 * u),
                       TEAM_COLORS[team] if on or not self.live else QColor("#2a2e39"))
        mid = QRectF(r.left(), r.top() + 62 * u, r.width(), 76 * u)
        if self.live:
            self._text(p, mid, str(int(self.time_left() + 0.99)) if d.time_total else "-", 60 * u,
                       QColor("#fff4d6") if self.my_turn() else Qt.white, weight=QFont.Black)
            state = {"ban": "BAN PHASE", "pick": "PICK PHASE"}.get(d.acting_type) or {
                "PLANNING": "PLANNING", "FINALIZATION": "FINALIZING", "GAME_STARTING": "STARTING"}.get(d.phase, "")
        else:
            self._text(p, mid, "VS", 46 * u, weight=QFont.Black)
            state = self.title
        self._text(p, QRectF(r.left(), mid.bottom() + 6 * u, r.width(), 26 * u), state, 17 * u, MUTED)
        if self.live and len(d.acting) == 1:
            ours = MINE in d.acting
            x = mid.center().x() - 86 * u if ours else mid.center().x() + 52 * u
            self._text(p, QRectF(x, mid.top(), 34 * u, mid.height()), "◀" if ours else "▶", 20 * u,
                       GOLD if self.my_turn() else TEAM_COLORS[MINE if ours else THEIRS])

    def _paint_timer(self, p: QPainter, strip: QRectF, u: float) -> None:
        """칸 위의 줄: 남은 시간만큼 가운데로 줄어든다. 내 차례면 금색, 아니면 차례인 팀 색."""
        p.fillRect(QRectF(strip.left(), strip.top(), strip.width(), 4 * u), QColor("#1c1e26"))
        total = self.draft.time_total
        if self.live and total:
            w = strip.width() * min(1.0, self.time_left() / total)
            color = GOLD if self.my_turn() else TEAM_COLORS[THEIRS if self.draft.acting == {THEIRS} else MINE]
            p.fillRect(QRectF(strip.center().x() - w / 2, strip.top(), w, 4 * u), color)
