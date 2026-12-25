"""대회 중계 느낌의 밴픽 화면 (보기 전용).

  위    : 밴픽 진행 순서
  가운데: 중계의 선수 카메라 자리 (_paint_stage). 지금 고르는 챔피언 그림 위에 양 팀 조합 요약과
          두 갈래 챔피언 후보 (내가 자주 하는 챔피언 / 승률 모델)
  아래  : 양 팀 밴 5개와 픽 5칸, 가운데에 남은 시간
"""

from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from ..advisor import Advice, Advisor, Suggestion, team_shape
from ..draft import MINE, TEAM_SIZE, THEIRS, ChampionCatalog, Draft, Slot

POSITIONS = {"top": "탑", "jungle": "정글", "middle": "미드", "bottom": "원딜", "utility": "서폿"}
TEAM_NAMES = {MINE: "우리 팀", THEIRS: "상대 팀"}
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
            text = f"픽 순서 변경 {a.turn} → {b.turn}번째"
        elif a.position != b.position and a.position and b.position:
            text = f"포지션 변경 {POSITIONS.get(a.position, '')} → {POSITIONS.get(b.position, '')}"
        elif a.locked and b.locked and a.champion != b.champion:
            text = f"챔피언 교환 → {self.catalog.name(b.champion)}"
        if text:
            self._notice = (text, time.monotonic() + NOTICE_SEC)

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
        f.setFamilies(["Malgun Gothic", *f.families()])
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
        top_h, strip_h = 60 * u, h * 0.29
        stage = QRectF(0, top_h, w, h - top_h - strip_h)
        strip = QRectF(0, h - strip_h, w, strip_h)
        self._paint_stage(p, stage, u)
        self._paint_top(p, QRectF(0, 0, w, top_h), u)
        self._paint_bans(p, stage, u)
        center_w = w * 0.166
        slot_w = (w - center_w) / (2 * TEAM_SIZE)
        for team, slots, x0 in ((MINE, self.draft.mine, 0.0), (THEIRS, self.draft.theirs, w - slot_w * TEAM_SIZE)):
            for i in range(TEAM_SIZE):
                r = QRectF(x0 + i * slot_w, strip.top(), slot_w, strip_h)
                self._paint_slot(p, r, team, slots[i] if i < len(slots) else Slot(), u)
        self._paint_center(p, QRectF((w - center_w) / 2, strip.top(), center_w, strip_h), u)
        self._paint_timer(p, strip, u)

    def _paint_top(self, p: QPainter, r: QRectF, u: float) -> None:
        """진행 순서: 밴은 회색에 빗금, 픽은 팀 색 밑줄."""
        p.fillRect(r, QColor(0, 0, 0))
        label_w = 190 * u
        self._text(p, QRectF(r.left() + 14 * u, r.top(), label_w - 14 * u, r.height()),
                   "● 밴픽 진행 중" if self.live else (self.title or "밴픽"), 16 * u,
                   RED.lighter(130) if self.live else Qt.white, Qt.AlignLeft | Qt.AlignVCenter)
        steps = self.draft.steps
        if not steps:
            return
        avail = r.width() - label_w - 14 * u
        size = min(36 * u, avail / len(steps) - 4 * u)
        x = r.left() + label_w
        prev = None
        for st in steps:
            if prev and prev != st["type"]:
                x += min(14 * u, size * 0.4)  # 밴 단계와 픽 단계 사이
            prev = st["type"]
            box = QRectF(x, r.center().y() - size / 2 - 2 * u, size, size)
            self._paint_icon(p, box, st["champion"], banned=st["type"] == "ban", u=u)
            p.fillRect(QRectF(x, box.bottom() + 2 * u, size, 3 * u), TEAM_COLORS[st["team"]])
            x += size + 4 * u

    def _paint_icon(self, p: QPainter, r: QRectF, champ: int, banned: bool, u: float) -> None:
        p.fillRect(r, QColor("#171a22"))
        if champ > 0:
            if banned:
                p.setOpacity(0.6)
            if not self._draw_cover(p, r, "icon", champ):
                self._text(p, r, self.catalog.name(champ), 11 * u)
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
                self._text(p, r, "챔피언을 고르는 중입니다" if self.live else "", 24 * u, MUTED)
            self._paint_shapes(p, r, u)
            p.restore()
            return
        team, s = found
        self._draw_cover(p, r, "splash", s.champion, top=0.25)
        shade = QLinearGradient(r.topLeft(), r.bottomLeft())
        shade.setColorAt(0, QColor(0, 0, 0, 40))
        shade.setColorAt(0.5, QColor(0, 0, 0, 0))
        shade.setColorAt(1, QColor(0, 0, 0, 215))
        p.fillRect(r, shade)
        who = "내 챔피언" if s.is_me else TEAM_NAMES[team]
        state = "선택 중" if self.live and not s.locked else ""
        current = self.advice.current if self.advice else None
        model = f"모델 {current.model:.1%}" if options and s.is_me and current and current.model is not None else ""
        caption = " · ".join(x for x in (who, POSITIONS.get(s.position, ""), state, model) if x)
        side = 280 * u  # 양쪽 밴 상자를 피한다
        if options:  # 후보 카드가 아래를 쓰므로 이름은 위로
            box = QRectF(r.left() + side, r.top() + 10 * u, r.width() - 2 * side, 104 * u)
        else:
            up = 150 * u if current else 118 * u
            box = QRectF(r.left() + side, r.bottom() - up, r.width() - 2 * side, 104 * u)
        self._text(p, QRectF(box.left(), box.top(), box.width(), 66 * u), self.catalog.name(s.champion), 50 * u,
                   weight=QFont.Black)
        self._text(p, QRectF(box.left(), box.top() + 68 * u, box.width(), 28 * u), caption, 19 * u,
                   GOLD if s.is_me else TEAM_COLORS[team].lighter(140))
        if options:
            self._paint_options(p, r, u)
        elif current:
            name = "" if s.is_me else f"내 {self.catalog.name(current.champion)} "
            model = [f"모델 예상 승률 {current.model:.0%}"] if current.model is not None else []
            line = name + "   ".join([*model, *self._reasons(current)])
            self._text(p, QRectF(box.left() - 20 * u, box.bottom(), box.width() + 40 * u, 24 * u), line, 16 * u)
            self._text(p, QRectF(box.left(), box.bottom() + 22 * u, box.width(), 18 * u), self._basis(), 12 * u, MUTED)
        self._paint_shapes(p, r, u)
        p.restore()

    # ---- 추천 / 조합
    def _basis(self) -> str:
        m = self.advisor.model
        if m is None:
            return f"저장된 내 경기 {self.advice.games}판 기준"
        return (f"모델: {m.tier} {m.games:,}판({m.patches}) · 한 판을 맞히는 힘은 약하니 후보 비교용으로만 보세요")

    def _reasons(self, s: Suggestion) -> list[str]:
        t = s.record
        out = [f"내 전적 {t.games}판 {t.rate:.0%}" if t.games else "내 전적 없음"]
        for pair, text in ((s.versus, "상대 {}전"), (s.partner, "아군 {}와")):
            if pair:
                c, rec = pair
                out.append(f"{text.format(self.catalog.name(c))} {rec.wins}승 {rec.games - rec.wins}패")
        return out

    def _fit(self, champ: int) -> str:
        """이 챔피언이 우리 조합에 채워 주는 것 (3명 이상 뽑혔을 때부터)."""
        t = self.catalog.traits(champ)
        shape = team_shape([s.champion for s in self.draft.mine if s.locked and not s.is_me], self.catalog.traits)
        if not t or shape.known < 3:
            return ""
        if shape.magic < 1 and t["damage"] == "magic":
            return "+ 마법 피해"
        if shape.physical < 1 and t["damage"] == "physical":
            return "+ 물리 피해"
        if not shape.tanks and t["durability"] >= 3:
            return "+ 앞라인"
        if not shape.control and t["control"] >= 3:
            return "+ 군중 제어"
        return ""

    def _paint_options(self, p: QPainter, r: QRectF, u: float) -> None:
        """두 갈래 후보: 왼쪽은 내가 자주 하는 챔피언(내 전적), 오른쪽은 모델 픽(예상 승률)."""
        a = self.advice
        pos = POSITIONS.get(self.draft.me.position, "")
        columns = [(f"내가 자주 하는 {pos}", a.favorites, False), (f"모델 추천 {pos}", a.model_picks, True)]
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
            self._text(p, title_r, "모델 예상 승률" if by_model else "내 전적", 12 * u, MUTED,
                       Qt.AlignRight | Qt.AlignVCenter)
            for i, s in enumerate(cards):
                row = QRectF(x + 6 * u, y + head + i * row_h, w - 12 * u, row_h - 4 * u)
                self._paint_option(p, row, s, by_model, u)
            x += w + gap
        self._text(p, QRectF(r.left(), r.bottom() - 26 * u, r.width(), 20 * u), self._basis(), 12 * u, MUTED)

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
        self._text(p, QRectF(left, r.top() + 6 * u, text_w, 26 * u), self.catalog.name(s.champion), 18 * u,
                   flags=Qt.AlignLeft | Qt.AlignVCenter)
        t = s.record
        if by_model:
            big = f"{s.model:.1%}"
            notes = [f"내 전적 {t.wins}승 {t.games - t.wins}패" if t.games else "해 본 적 없음"]
        else:
            big = f"{t.wins}승 {t.games - t.wins}패"
            notes = [f"모델 {s.model:.1%}"] if s.model is not None else [f"승률 {t.rate:.0%}"]
        notes += [x for x in ("고르는 중" if chosen else "", self._fit(s.champion)) if x]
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
            self._text(p, QRectF(inner.left(), box.top() + 8 * u, inner.width(), 22 * u), f"{TEAM_NAMES[team]} 조합",
                       15 * u, TEAM_COLORS[team].lighter(140), Qt.AlignLeft | Qt.AlignVCenter)
            total = shape.physical + shape.magic
            bar = QRectF(inner.left(), box.top() + 36 * u, inner.width(), 8 * u)
            cut = bar.width() * shape.physical / total
            p.fillRect(bar, MAGIC)
            p.fillRect(QRectF(bar.left(), bar.top(), cut, bar.height()), PHYSICAL)
            row = QRectF(inner.left(), box.top() + 48 * u, inner.width(), 20 * u)
            self._text(p, row, f"물리 {shape.physical / total:.0%}", 13 * u, PHYSICAL.lighter(120),
                       Qt.AlignLeft | Qt.AlignVCenter)
            self._text(p, row, f"마법 {shape.magic / total:.0%}", 13 * u, MAGIC.lighter(120),
                       Qt.AlignRight | Qt.AlignVCenter)
            for i, (label, n) in enumerate((("앞라인", shape.tanks), ("군중 제어", shape.control))):
                row = QRectF(inner.left(), box.top() + (76 + 24 * i) * u, inner.width(), 22 * u)
                self._text(p, row, label, 14 * u, flags=Qt.AlignLeft | Qt.AlignVCenter)
                self._text(p, row, f"{n}명" if n else "없음", 14 * u, Qt.white if n else MUTED,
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
            self._text(p, QRectF(x, box.top(), w, head), f"{TEAM_NAMES[team]} 밴", 15 * u)
            for i in range(count):
                r = QRectF(x + gap + i * (icon + gap), box.top() + head, icon, icon)
                self._paint_icon(p, r, bans[i] if i < len(bans) else 0, banned=True, u=u)

    def _paint_slot(self, p: QPainter, r: QRectF, team: str, s: Slot, u: float) -> None:
        color = TEAM_COLORS[team]
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, QColor("#1a1e29"))
        g.setColorAt(1, color.darker(420))
        p.fillRect(r, g)
        if s.champion > 0:
            p.setOpacity(1.0 if s.locked or not self.live else 0.45)
            if not self._draw_cover(p, r, "portrait", s.champion, top=0.2):
                self._draw_cover(p, r, "icon", s.champion)
            p.setOpacity(1.0)
        shade = QLinearGradient(r.topLeft(), r.bottomLeft())
        shade.setColorAt(0.35, QColor(0, 0, 0, 0))
        shade.setColorAt(1, QColor(0, 0, 0, 230))
        p.fillRect(r, shade)

        pad = 8 * u
        # 중계처럼 세로로 눕힌 이름 (왼쪽 아래에서 위로)
        name = self.catalog.name(s.champion)
        if name:
            p.save()
            p.translate(r.left() + pad, r.bottom() - pad)
            p.rotate(-90)
            self._text(p, QRectF(0, 0, r.height() - 44 * u, 28 * u), name, 21 * u,
                       flags=Qt.AlignLeft | Qt.AlignVCenter, weight=QFont.Black)
            p.restore()
        pos = POSITIONS.get(s.position, "")
        if pos:
            self._text(p, QRectF(r.left() + pad, r.bottom() - 30 * u, r.width() - 2 * pad, 22 * u), pos, 16 * u,
                       GOLD if s.is_me else QColor("#d7dae3"), Qt.AlignRight | Qt.AlignVCenter)
        if s.order:
            self._text(p, QRectF(r.left() + pad, r.top() + 10 * u, r.width() - 2 * pad, 18 * u), f"{s.order}픽",
                       13 * u, QColor(255, 255, 255, 210), Qt.AlignLeft | Qt.AlignVCenter)
        elif self.live and s.turn:
            self._text(p, QRectF(r.left() + pad, r.top() + 10 * u, r.width() - 2 * pad, 18 * u), f"{s.turn}번째",
                       13 * u, GOLD if s.is_me else MUTED, Qt.AlignLeft | Qt.AlignVCenter)
        if s.is_me:
            tag = QRectF(r.right() - 34 * u, r.top() + 10 * u, 26 * u, 20 * u)
            p.fillRect(tag, GOLD)
            self._text(p, tag, "나", 13 * u, QColor("#1a1408"))
        if self.live and s.active:
            glow = QColor(RED if s.active == "ban" else GOLD)
            self._text(p, QRectF(r.left(), r.center().y() - 14 * u, r.width(), 28 * u),
                       "밴 중" if s.active == "ban" else "픽 중", 20 * u, glow.lighter(125), weight=QFont.Black)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(glow, 3 * u))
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
            state = {"ban": "밴 단계", "pick": "픽 단계"}.get(d.acting_type) or {
                "PLANNING": "준비", "FINALIZATION": "마무리", "GAME_STARTING": "곧 시작"}.get(d.phase, "")
        else:
            self._text(p, mid, "VS", 46 * u, weight=QFont.Black)
            state = "밴픽 완료"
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
