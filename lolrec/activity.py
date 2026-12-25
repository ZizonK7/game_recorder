"""내 선택 기록: 밴픽 때 본 추천, 띄운 챔피언, 확정한 픽, 산 아이템, 누른 버튼을 games.db 의 activity 표에 남긴다.

나중에 분석하려고 남기는 자료다. 이 PC 밖으로 보내지 않고, 소환사 이름과 설정 값(API 키 등)은 적지 않는다.
화면이 기다리지 않도록 메모리에 모았다가 백그라운드 스레드가 2초마다 한 번에 쓴다. 형식은 docs/game-data.md.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime

from .advisor import Advice, Suggestion
from .builds import Build
from .draft import Draft
from .storage import Storage

log = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


class ActivityLog:
    FLUSH_SEC = 2.0

    def __init__(self, storage: Storage):
        self.storage = storage
        self.session = ""  # 밴픽(또는 게임) 하나를 묶는 값: 시작한 시각
        self.match_id: str | None = None
        self._ops: list[tuple] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="activity-log")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(10)
        self.flush()

    def begin(self) -> None:
        """새 밴픽(또는 밴픽을 못 본 게임)이 시작됨."""
        self.session, self.match_id = _now(), None

    def bind(self, match_id: str | None) -> None:
        """이 게임의 경기 번호를 알게 됨: 앞서 남긴 밴픽 기록에도 붙인다."""
        if not match_id:
            return
        if not self.session or self.match_id not in (None, match_id):
            self.begin()
        self.match_id = match_id
        with self._lock:
            self._ops.append(("bind", self.session, match_id))

    def end(self) -> None:
        self.session, self.match_id = "", None

    def add(self, kind: str, **data) -> None:
        row = (_now(), self.session or None, self.match_id, kind, json.dumps(data, ensure_ascii=False))
        with self._lock:
            self._ops.append(("add", *row))

    def flush(self) -> None:
        with self._lock:
            ops, self._ops = self._ops, []
        if not ops:
            return
        try:
            self.storage.write_activity(ops)
        except Exception:  # 기록을 못 남겨도 앱은 계속 동작해야 한다
            log.warning("선택 기록 %d건을 저장하지 못함", len(ops), exc_info=True)

    def _run(self) -> None:
        while not self._stop.wait(self.FLUSH_SEC):
            self.flush()


def _card(s: Suggestion | None) -> dict | None:
    if s is None:
        return None
    card = {"champion": s.champion, "wins": s.record.wins, "games": s.record.games,
            "model": None if s.model is None else round(s.model, 4)}
    if s.why:
        card["why"] = [[r.kind, r.champion, round(r.points, 2)] for r in s.why]
    return card


def _rank(cards: list[dict], champ: int) -> int | None:
    return next((i for i, c in enumerate(cards, 1) if c["champion"] == champ), None)


class DraftLog:
    """밴픽이 바뀔 때마다 상태와 그때 보여준 추천을 한 줄로, 내 행동(hover / pick / ban)은 따로 한 줄씩 남긴다."""

    def __init__(self, activity: ActivityLog):
        self.activity = activity
        self.reset()

    def reset(self) -> None:
        self._state: dict | None = None
        self._favorites: list[dict] = []   # 마지막으로 보여준 후보 (확정하면 화면에서 사라지므로)
        self._model_picks: list[dict] = []
        self._me = (0, False, 0)

    def update(self, d: Draft, advice: Advice | None, build: Build | None) -> None:
        me = d.me
        fav = [_card(s) for s in advice.favorites] if advice else []
        picks = [_card(s) for s in advice.model_picks] if advice else []
        state = {
            "phase": d.phase, "turn": d.acting_type, "my_turn": me.active if me else "",
            "me": {"champion": me.champion, "locked": me.locked, "position": me.position, "order": me.order or me.turn}
            if me else None,
            "mine": [[s.champion, s.position, s.locked] for s in d.mine],
            "theirs": [[s.champion, s.position, s.locked] for s in d.theirs],
            "my_bans": d.my_bans, "their_bans": d.their_bans,
            "favorites": fav, "model_picks": picks, "current": _card(advice.current) if advice else None,
        }
        if build and build.has_data:
            state["build"] = build.as_dict()
        if state == self._state:
            return
        self._state = state
        self.activity.add("draft", time_left=round(d.time_left, 1), **state)
        if fav or picks:
            self._favorites, self._model_picks = fav, picks
        if me is None:
            return
        old, self._me = self._me, (me.champion, me.locked, me.ban)
        if me.ban and me.ban != old[2]:
            self.activity.add("ban", champion=me.ban)
        if me.champion > 0 and (me.champion, me.locked) != old[:2]:
            self.activity.add("pick" if me.locked else "hover", champion=me.champion,
                              current=state["current"], favorite_rank=_rank(self._favorites, me.champion),
                              model_rank=_rank(self._model_picks, me.champion),
                              favorites=self._favorites, model_picks=self._model_picks)
