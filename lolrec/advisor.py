"""밴픽 추천: 내가 자주 하는 챔피언 / 승률 모델의 픽, 그리고 조합 요약.

  * 내 선호: 저장된 내 경기(Match-v5 원본)에서 그 포지션으로 많이 한 순. 전적은 센 그대로 보여준다
  * 모델 픽: 승률 모델(draft_model)이 지금 조합에서 높게 보는 순. 모델 파일이 없으면 나오지 않는다.
    3판 계수 파일이면 왜 그렇게 보는지(맞상대, 아군 궁합, 조합 규칙 등 갈래별 몫)도 함께 낸다

한 판의 승패를 맞힐 만큼 정확하지 않으므로 여러 후보를 근거와 함께 보여준다 (무엇을 고를지는 사용자가 정한다).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .analysis import find_me
from .builds import BuildBook
from .draft import Draft
from .draft_model import DraftModel
from .storage import Storage

log = logging.getLogger(__name__)

POSITION_FROM_LCU = {"top": "TOP", "jungle": "JUNGLE", "middle": "MIDDLE", "bottom": "BOTTOM", "utility": "UTILITY"}

@dataclass(frozen=True)
class Record:
    """한 경기: 두 팀의 챔피언과 결과. mine 은 내가 있던 팀."""
    game_id: int
    me: int
    position: str
    win: bool
    mine: tuple[int, ...]
    theirs: tuple[int, ...]


@dataclass
class Tally:
    wins: int = 0
    games: int = 0

    def add(self, win: bool) -> None:
        self.wins += win
        self.games += 1

    @property
    def rate(self) -> float:
        return self.wins / self.games if self.games else 0.0


MIN_REASON = 0.3  # 승률을 이만큼(%p)은 움직이는 근거만 남긴다
MAX_REASONS = 3


@dataclass(frozen=True)
class Reason:
    """모델이 이 챔피언을 그렇게 본 까닭 하나."""
    kind: str        # base 챔피언 자체 / shape 조합 규칙 / lane 맞상대 / cross 다른 라인 상대 / ally 아군 궁합
    champion: int    # 관련된 상대나 아군 챔피언 (base, shape 는 0)
    points: float    # 예상 승률에 더하는 정도 (%p, 어림값)


@dataclass
class Suggestion:
    champion: int
    record: Tally                   # 이 챔피언으로 한 내 전적
    model: float | None = None      # 모델이 예상한 우리 팀 승률 (모델이 없으면 None)
    why: tuple[Reason, ...] = ()    # 크게 움직인 순 (3판 모델일 때만)
    games: int = 0                  # 모델의 기준 티어에서 이 챔피언이 그 포지션으로 나온 판수 (모르면 0)


@dataclass
class Advice:
    games: int                                      # 저장된 내 경기 수
    favorites: list[Suggestion] = field(default_factory=list)
    model_picks: list[Suggestion] = field(default_factory=list)
    current: Suggestion | None = None               # 내가 고르는 중이거나 확정한 챔피언


def to_record(match: dict, puuid: str = "", riot_id: str = "") -> Record | None:
    """소환사의 협곡 경기만. 다시하기나 포지션이 없는 모드는 뺀다."""
    me = find_me(match, puuid, riot_id)
    if me is None or not me.get("teamPosition") or me.get("gameEndedInEarlySurrender") or not me.get("championId"):
        return None
    info = match["info"]
    teams: dict[bool, list[int]] = {True: [], False: []}
    for p in info["participants"]:
        if p.get("championId"):
            teams[p.get("teamId") == me.get("teamId")].append(int(p["championId"]))
    return Record(int(info.get("gameId") or 0), int(me["championId"]), me["teamPosition"], bool(me.get("win")),
                  tuple(teams[True]), tuple(teams[False]))


class _Stats:
    def __init__(self, records: list[Record]):
        self.games = len(records)
        self.mine: dict[int, Tally] = defaultdict(Tally)
        self.mine_at: dict[tuple[str, int], Tally] = defaultdict(Tally)
        for r in records:
            self.mine[r.me].add(r.win)
            self.mine_at[r.position, r.me].add(r.win)

    def favorites(self, position: str) -> list[int]:
        """그 포지션에서 많이 한 순 (같으면 많이 이긴 순)."""
        mine = [(t.games, t.wins, c) for (p, c), t in self.mine_at.items() if p == position]
        return [c for _, _, c in sorted(mine, reverse=True)]


class Advisor:
    def __init__(self, storage: Storage, model_path: Path | None = None, builds_path: Path | None = None):
        self.builds = BuildBook(builds_path)
        self.storage = storage
        self.model_path = model_path
        self.model: DraftModel | None = None
        self._model_time: float | None = None
        self.records: list[Record] = []
        self._cache: dict[str, Record | None] = {}
        self._stats_cache: tuple[list, int, _Stats] | None = None

    def refresh(self) -> bool:
        """새로 저장된 경기와 모델 파일을 읽는다 (백그라운드 스레드에서). 바뀌었으면 True."""
        changed = self._refresh_model() | self.builds.refresh()
        for g in self.storage.list_games():
            if not g.match_id or g.api_status != "done" or g.match_id in self._cache:
                continue
            match = self.storage.load_match(g.match_id)
            if match is None:
                continue  # 지금 읽을 수 없는 파일은 다음에 다시
            try:
                self._cache[g.match_id] = to_record(match, g.puuid or "", g.riot_id or "")
            except (KeyError, TypeError, ValueError):
                log.warning("경기 기록을 분석하지 못함: %s", g.match_id, exc_info=True)
                self._cache[g.match_id] = None
        records = [r for r in self._cache.values() if r]
        if len(records) != len(self.records):
            self.records = records
            changed = True
        return changed

    def _refresh_model(self) -> bool:
        try:
            changed_at = self.model_path.stat().st_mtime if self.model_path else None
        except OSError:
            changed_at = None
        if changed_at == self._model_time:
            return False
        self._model_time = changed_at
        self.model = DraftModel.load(self.model_path) if changed_at is not None else None
        if self.model:
            log.info("승률 모델: %s %d판", self.model.tier, self.model.games)
        return True

    def _stats(self, exclude_game: int) -> _Stats:
        records = self.records
        c = self._stats_cache
        if c is None or c[0] is not records or c[1] != exclude_game:
            c = (records, exclude_game, _Stats([r for r in records if not exclude_game or r.game_id != exclude_game]))
            self._stats_cache = c
        return c[2]

    def pool(self, position: str) -> list[int]:
        """그 포지션에서 추천으로 나올 만한 챔피언 (그림을 미리 받아 두는 용도)."""
        pos = POSITION_FROM_LCU.get(position, "")
        model = self.model.candidates(pos)[:20] if self.model else []
        return list(dict.fromkeys([*self._stats(0).favorites(pos)[:15], *model]))

    def advise(self, draft: Draft, count: int = 3) -> Advice | None:
        """지금 밴픽에서 내 후보. 포지션이 없거나(칼바람 등) 쓸 자료가 없으면 None."""
        me = draft.me
        if me is None or me.position not in POSITION_FROM_LCU or not (self.records or self.model):
            return None
        model = self.model
        st = self._stats(draft.game_id)  # 다시 볼 때 그 경기 자신의 결과는 쓰지 않는다
        pos = POSITION_FROM_LCU[me.position]
        mates = [s for s in draft.mine if s.champion > 0 and s.locked and not s.is_me]
        allies = [s.champion for s in mates]
        enemies = [s.champion for s in draft.theirs if s.champion > 0]
        team = their_team = {}
        side = 0 if me.cell < 0 else 1 if me.cell < 5 else -1  # 블루 1 / 레드 -1 / 모름 0
        if model:
            placed = {POSITION_FROM_LCU[s.position]: s.champion for s in mates
                      if POSITION_FROM_LCU.get(s.position, pos) != pos}
            rest = [c for c in allies if c not in placed.values()]
            team = model.assign(rest, {**placed, pos: 0})
            their_team = model.assign(enemies)

        def suggestion(c: int) -> Suggestion:
            if not model:
                return Suggestion(c, st.mine.get(c, Tally()))
            mine = {**team, pos: c}
            p = model.win_rate(mine, their_team, side)
            why = [Reason(kind, champ, 100 * p * (1 - p) * z) for kind, champ, z in model.explain(mine, their_team, pos)]
            why = sorted((r for r in why if abs(r.points) >= MIN_REASON), key=lambda r: -abs(r.points))[:MAX_REASONS]
            return Suggestion(c, st.mine.get(c, Tally()), p, tuple(why), model.sample(pos, c))

        advice = Advice(st.games)
        if me.champion > 0:
            advice.current = suggestion(me.champion)
        if not me.locked:
            taken = {*allies, *enemies, *draft.my_bans, *draft.their_bans}
            pickable = set(draft.pickable)  # 비어 있으면 모름

            def free(champs: list[int]) -> list[int]:
                return [c for c in champs if c not in taken and (not pickable or c in pickable)]

            advice.favorites = [suggestion(c) for c in free(st.favorites(pos))[:count]]
            if model:
                rated = sorted(free(model.candidates(pos)), key=lambda c: -model.win_rate({**team, pos: c}, their_team, side))
                advice.model_picks = [suggestion(c) for c in rated[:count]]  # 근거는 보여줄 것만 계산한다
        return advice


# --------------------------------------------------------------------------- 조합 요약

@dataclass
class TeamShape:
    known: int = 0       # 특성을 아는 챔피언 수
    physical: float = 0  # 피해 종류 (섞인 챔피언은 반씩)
    magic: float = 0
    tanks: int = 0       # 앞라인을 설 수 있는 챔피언
    control: int = 0     # 군중 제어가 강한 챔피언


def team_shape(champions: list[int], traits) -> TeamShape:
    """traits: champion id -> {"damage", "durability", "control"} 또는 None."""
    s = TeamShape()
    for c in champions:
        t = traits(c)
        if not t:
            continue
        s.known += 1
        magic = {"magic": 1.0, "mixed": 0.5}.get(t.get("damage"), 0.0)
        s.magic += magic
        s.physical += 1 - magic
        s.tanks += t.get("durability", 0) >= 3
        s.control += t.get("control", 0) >= 3
    return s
