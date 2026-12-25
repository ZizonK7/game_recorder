"""대회 중계 느낌의 밴픽 화면 (보기 전용). 중계처럼 화면 글씨는 영어로 쓴다.

  가운데: 중계의 선수 카메라 자리 (_paint_stage). 지금 고르는 챔피언 그림 위에 양 팀 조합 요약,
          두 갈래 챔피언 후보 (내가 자주 하는 챔피언 / 승률 모델), 고른 챔피언의 전적과 모델 승률
  아래  : 양 팀 밴 5개와 픽 5칸, 가운데에 남은 시간. 이름은 초상화를 가리지 않게 그림 아래에 쓴다
"""

from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from ..advisor import Advice, Advisor, Suggestion, team_shape
from ..draft import MINE, TEAM_SIZE, THEIRS, ChampionCatalog, Draft, Slot

POSITIONS = {"top": "TOP", "jungle": "JUNGLE", "middle": "MID", "bottom": "BOT", "utility": "SUPPORT"}
TEAM_NAMES = {MINE: "OUR TEAM", THEIRS: "ENEMY"}
TIERS = {"플래티넘": "Platinum"}
TEAM_COLORS = {MINE: QColor("#3987e5"), THEIRS: QColor("#e0453f")}
GOLD = QColor("#e8c26a")
RED = QColor("#d3231f")
BG = QColor("#07080c")
MUTED = QColor("#8d93a3")
PHYSICAL, MAGIC = QColor("#e0873a"), QColor("#5b8cff")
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
        self.update()

    def set_live(self, live: bool) -> None:
        self.set_draft(self.draft, live, self.title)

    def reload_assets(self) -> None:
        self._images.clear()
        self._scaled.clear()
        self._update_advice()
        self.update()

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

    def _text(self, p: QPainter, r: QRectF, text: str, px: float, color=Qt.white, flags=Qt.AlignCenter,
              weight=QFont.Bold) -> None:
        f = QFont(self.font())
        f.setFamilies(["Bahnschrift", "Malgun Gothic", *f.families()])
        f.setWeight(weight)
        f.setPixelSize(max(11, round(px)))
        p.setFont(f)
        p.setPen(QColor(color))
        p.drawText(r, int(flags) | Qt.TextSingleLine, p.fontMetrics().elidedText(text, Qt.ElideRight, int(r.width())))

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
        strip_h = h * 0.31
        stage = QRectF(0, 0, w, h - strip_h)
        strip = QRectF(0, h - strip_h, w, strip_h)
        self._paint_stage(p, stage, u)
        self._paint_bans(p, stage, u)
        center_w = w * 0.166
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
        if banned and champ != 0:  # 밴 안 함(-1)도 빗금으로 표시
            p.setPen(QPen(QColor(255, 255, 255, 220), max(1.5, 2 * u)))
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
                self._paint_options(p, r, u)
            else:
                self._text(p, r, "WAITING FOR PICKS" if self.live else "", 24 * u, MUTED)
            self._paint_shapes(p, r, u)
            p.restore()
            return
        team, s = found
        self._draw_cover(p, r, "splash", s.champion, top=0.2)
        shade = QLinearGradient(r.topLeft(), r.bottomLeft())
        shade.setColorAt(0.45, QColor(0, 0, 0, 0))
        shade.setColorAt(1, QColor(0, 0, 0, 200))
        p.fillRect(r, shade)
        current = self.advice.current if self.advice else None
        bottom = r.bottom() - 32 * u
        if options:
            bottom = self._paint_options(p, r, u) - 8 * u
        elif current:
            self._text(p, QRectF(r.left(), r.bottom() - 26 * u, r.width(), 20 * u), self._basis(), 12 * u, MUTED)
        if current:  # 내가 챔피언을 띄우거나 확정하면 전적과 모델 승률을 항상 보여준다
            self._paint_bar(p, r, bottom, self.draft.me, MINE, current, u)
        else:
            self._paint_bar(p, r, bottom, s, team, None, u)
        self._paint_shapes(p, r, u)
        p.restore()

    def _paint_bar(self, p: QPainter, r: QRectF, bottom: float, s: Slot, team: str, info: Suggestion | None,
                   u: float) -> None:
        """챔피언 이름 띠. 내 챔피언이면 내 전적과 모델 승률을 나란히."""
        w, h = 782 * u, 58 * u
        box = QRectF(r.center().x() - w / 2, bottom - h, w, h)
        p.setPen(QPen(GOLD, 2 * u) if s.is_me else Qt.NoPen)
        p.setBrush(QColor(8, 10, 16, 225))
        p.drawRoundedRect(box, 8 * u, 8 * u)
        inner = box.adjusted(16 * u, 0, -16 * u, 0)
        stats = []
        if info:
            t = info.record
            stats.append(("MY RECORD", f"{t.wins}W {t.games - t.wins}L" if t.games else "NEW"))
            if t.games:
                stats.append(("MY WIN RATE", f"{t.rate:.0%}"))
            if info.model is not None:
                stats.append(("MODEL", f"{info.model:.1%}"))
        cell = 122 * u
        name_w = inner.width() - cell * len(stats)
        who = "MY PICK" if s.is_me else TEAM_NAMES[team]
        state = "" if s.locked or not self.live else "PICKING" if s.active else "PLANNED"
        caption = " · ".join(x for x in (who, POSITIONS.get(s.position, ""), state) if x)
        self._text(p, QRectF(inner.left(), box.top() + 5 * u, name_w, 30 * u), self.name(s.champion).upper(), 25 * u,
                   flags=Qt.AlignLeft | Qt.AlignVCenter, weight=QFont.Black)
        self._text(p, QRectF(inner.left(), box.top() + 34 * u, name_w, 18 * u), caption, 13 * u,
                   GOLD if s.is_me else TEAM_COLORS[team].lighter(140), Qt.AlignLeft | Qt.AlignVCenter)
        for i, (label, value) in enumerate(stats):
            x = inner.right() - cell * (len(stats) - i)
            self._text(p, QRectF(x, box.top() + 5 * u, cell, 30 * u), value, 24 * u,
                       flags=Qt.AlignRight | Qt.AlignVCenter, weight=QFont.Black)
            self._text(p, QRectF(x, box.top() + 34 * u, cell, 18 * u), label, 12 * u, MUTED,
                       Qt.AlignRight | Qt.AlignVCenter)

    # ---- 추천 / 조합
    def _basis(self) -> str:
        m = self.advisor.model
        if m is None:
            return f"Based on my {self.advice.games} saved games"
        return (f"Model: {TIERS.get(m.tier, m.tier)}, {m.games:,} games ({m.patches}) · "
                "weak predictor, use it only to compare picks")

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

    def _paint_options(self, p: QPainter, r: QRectF, u: float) -> float:
        """두 갈래 후보: 왼쪽은 내가 자주 하는 챔피언(내 전적), 오른쪽은 모델 픽(예상 승률). 맨 위 y 를 돌려준다."""
        a = self.advice
        pos = POSITIONS.get(self.draft.me.position, "")
        columns = [(f"MY MOST PLAYED · {pos}", a.favorites, False), (f"MODEL PICKS · {pos}", a.model_picks, True)]
        columns = [c for c in columns if c[1]]
        w, gap, row_h, head = 384 * u, 14 * u, 62 * u, 36 * u
        x = r.center().x() - (len(columns) * w + (len(columns) - 1) * gap) / 2
        h = head + 3 * row_h + 8 * u
        y = r.bottom() - h - 30 * u
        for title, cards, by_model in columns:
            p.setPen(QPen(QColor(255, 255, 255, 45), 1))
            p.setBrush(QColor(8, 10, 16, 215))
            p.drawRoundedRect(QRectF(x, y, w, h), 8 * u, 8 * u)
            title_r = QRectF(x + 14 * u, y + 4 * u, w - 28 * u, head - 6 * u)
            self._text(p, title_r, title, 16 * u, GOLD, Qt.AlignLeft | Qt.AlignVCenter)
            self._text(p, title_r, "EXPECTED WIN RATE" if by_model else "MY RECORD", 12 * u, MUTED,
                       Qt.AlignRight | Qt.AlignVCenter)
            for i, s in enumerate(cards):
                row = QRectF(x + 6 * u, y + head + i * row_h, w - 12 * u, row_h - 4 * u)
                self._paint_option(p, row, s, by_model, u)
            x += w + gap
        self._text(p, QRectF(r.left(), r.bottom() - 26 * u, r.width(), 20 * u), self._basis(), 12 * u, MUTED)
        return y

    def _paint_option(self, p: QPainter, r: QRectF, s: Suggestion, by_model: bool, u: float) -> None:
        chosen = self.advice.current is not None and s.champion == self.advice.current.champion
        if chosen:
            p.setPen(QPen(GOLD, 2 * u))
            p.setBrush(QColor(232, 194, 106, 30))
            p.drawRoundedRect(r, 6 * u, 6 * u)
        size = 46 * u
        self._paint_icon(p, QRectF(r.left() + 8 * u, r.center().y() - size / 2, size, size), s.champion, False, u)
        left = r.left() + 66 * u
        big_w = 118 * u
        text_w = r.right() - big_w - 8 * u - left
        self._text(p, QRectF(left, r.top() + 6 * u, text_w, 26 * u), self.name(s.champion), 18 * u,
                   flags=Qt.AlignLeft | Qt.AlignVCenter)
        t = s.record
        if by_model:
            big = f"{s.model:.1%}"
            notes = [f"My record {t.wins}W {t.games - t.wins}L" if t.games else "Never played"]
        else:
            big = f"{t.wins}W {t.games - t.wins}L"
            notes = [f"Model {s.model:.1%}"] if s.model is not None else [f"Win rate {t.rate:.0%}"]
        notes += [x for x in (self._fit(s.champion),) if x]
        self._text(p, QRectF(left, r.top() + 31 * u, text_w, 20 * u), " · ".join(notes), 13 * u,
                   QColor("#aeb4c3"), Qt.AlignLeft | Qt.AlignVCenter)
        self._text(p, QRectF(r.right() - big_w - 8 * u, r.top(), big_w, r.height()), big, (25 if by_model else 21) * u,
                   flags=Qt.AlignRight | Qt.AlignVCenter, weight=QFont.Black)

    def _paint_shapes(self, p: QPainter, r: QRectF, u: float) -> None:
        """양 팀 조합 요약: 피해 종류 비율, 앞라인, 군중 제어. 확정된 챔피언만 센다."""
        for team, slots, left in ((MINE, self.draft.mine, True), (THEIRS, self.draft.theirs, False)):
            shape = team_shape([s.champion for s in slots if s.locked], self.catalog.traits)
            if not shape.known:
                continue
            w, h, m = 236 * u, 134 * u, 14 * u
            box = QRectF(r.left() + m if left else r.right() - w - m, r.top() + m, w, h)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 170))
            p.drawRoundedRect(box, 8 * u, 8 * u)
            inner = box.adjusted(14 * u, 0, -14 * u, 0)
            self._text(p, QRectF(inner.left(), box.top() + 8 * u, inner.width(), 22 * u), f"{TEAM_NAMES[team]} COMP",
                       15 * u, TEAM_COLORS[team].lighter(140), Qt.AlignLeft | Qt.AlignVCenter)
            total = shape.physical + shape.magic
            bar = QRectF(inner.left(), box.top() + 36 * u, inner.width(), 8 * u)
            cut = bar.width() * shape.physical / total
            p.fillRect(bar, MAGIC)
            p.fillRect(QRectF(bar.left(), bar.top(), cut, bar.height()), PHYSICAL)
            row = QRectF(inner.left(), box.top() + 48 * u, inner.width(), 20 * u)
            self._text(p, row, f"AD {shape.physical / total:.0%}", 13 * u, PHYSICAL.lighter(120),
                       Qt.AlignLeft | Qt.AlignVCenter)
            self._text(p, row, f"AP {shape.magic / total:.0%}", 13 * u, MAGIC.lighter(120),
                       Qt.AlignRight | Qt.AlignVCenter)
            for i, (label, n) in enumerate((("FRONTLINE", shape.tanks), ("HARD CC", shape.control))):
                row = QRectF(inner.left(), box.top() + (76 + 24 * i) * u, inner.width(), 22 * u)
                self._text(p, row, label, 14 * u, flags=Qt.AlignLeft | Qt.AlignVCenter)
                self._text(p, row, str(n), 14 * u, Qt.white if n else MUTED,
                           Qt.AlignRight | Qt.AlignVCenter)

    def _paint_bans(self, p: QPainter, stage: QRectF, u: float) -> None:
        d = self.draft
        count = max(TEAM_SIZE, len(d.my_bans), len(d.their_bans))
        if not (d.my_bans or d.their_bans):
            return  # 밴이 없는 모드 (칼바람 등)
        icon, gap, head = 46 * u, 4 * u, 30 * u
        w = count * icon + (count + 1) * gap
        h = head + icon + gap
        for team, bans, x in ((MINE, d.my_bans, stage.left()), (THEIRS, d.their_bans, stage.right() - w)):
            box = QRectF(x, stage.bottom() - h, w, h)
            p.fillRect(box, QColor(0, 0, 0, 235))
            self._text(p, QRectF(x, box.top(), w, head), f"{TEAM_NAMES[team]} BANS", 15 * u)
            for i in range(count):
                r = QRectF(x + gap + i * (icon + gap), box.top() + head, icon, icon)
                self._paint_icon(p, r, bans[i] if i < len(bans) else 0, banned=True, u=u)

    def _paint_slot(self, p: QPainter, r: QRectF, team: str, s: Slot, u: float) -> None:
        """초상화 위에는 글씨를 쓰지 않는다. 이름과 포지션은 아래 칸에, 차례 번호는 빈 칸에만."""
        color = TEAM_COLORS[team]
        art = r.adjusted(0, 5 * u, 0, -50 * u)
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
        p.fillRect(foot, QColor("#0b0d13"))
        p.fillRect(QRectF(foot.left(), foot.top(), foot.width(), 3 * u), GOLD if s.is_me else color)
        name = self.name(s.champion).upper()
        px = 17 * u if len(name) <= 9 else 13 * u if len(name) <= 13 else 11 * u
        self._text(p, QRectF(foot.left() + 3 * u, foot.top() + 5 * u, foot.width() - 6 * u, 24 * u), name, px,
                   weight=QFont.Black)
        action = {"ban": "BANNING", "pick": "PICKING"}.get(s.active, "") if self.live else ""
        label = action or " · ".join(x for x in ("ME" if s.is_me else "", POSITIONS.get(s.position, "")) if x)
        tone = RED.lighter(140) if s.active == "ban" and action else GOLD if action or s.is_me else MUTED
        self._text(p, QRectF(foot.left(), foot.top() + 28 * u, foot.width(), 18 * u), label, 13 * u, tone)
        if action:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(RED if s.active == "ban" else GOLD, 3 * u))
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
            self._text(p, mid, str(int(self.time_left() + 0.99)) if d.time_total else "-", 60 * u, weight=QFont.Black)
            state = {"ban": "BAN PHASE", "pick": "PICK PHASE"}.get(d.acting_type) or {
                "PLANNING": "PLANNING", "FINALIZATION": "FINALIZING", "GAME_STARTING": "STARTING"}.get(d.phase, "")
        else:
            self._text(p, mid, "VS", 46 * u, weight=QFont.Black)
            state = self.title or "DRAFT COMPLETE"
        self._text(p, QRectF(r.left(), mid.bottom() + 6 * u, r.width(), 26 * u), state, 17 * u, MUTED)
        if self.live and self.notice():
            note = QRectF(r.left() + 8 * u, r.bottom() - 42 * u, r.width() - 16 * u, 30 * u)
            p.setPen(Qt.NoPen)
            p.setBrush(GOLD)
            p.drawRoundedRect(note, 5 * u, 5 * u)
            self._text(p, note, self.notice(), 15 * u, QColor("#1a1408"))
        if self.live and len(d.acting) == 1:
            arrow = "◀" if MINE in d.acting else "▶"
            x = r.left() if MINE in d.acting else r.right() - 34 * u
            self._text(p, QRectF(x, mid.top(), 34 * u, mid.height()), arrow, 18 * u)

    def _paint_timer(self, p: QPainter, strip: QRectF, u: float) -> None:
        """칸 위의 빨간 줄: 남은 시간만큼 가운데로 줄어든다."""
        p.fillRect(QRectF(strip.left(), strip.top(), strip.width(), 5 * u), QColor("#1c1e26"))
        total = self.draft.time_total
        if self.live and total:
            w = strip.width() * min(1.0, self.time_left() / total)
            p.fillRect(QRectF(strip.center().x() - w / 2, strip.top(), w, 5 * u), RED)
