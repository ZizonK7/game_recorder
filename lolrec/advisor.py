"""내 경기 기록으로 하는 간단한 밴픽 분석: 챔피언 후보와 예상 승률, 조합 요약.

저장된 경기(Match-v5 원본)만 쓴다. 표본이 작으므로 모든 승률은 기준값 쪽으로 당겨서(shrink) 쓰고,
후보는 여러 개를 근거와 함께 보여준다 (무엇을 고를지는 사용자가 정한다).

예상 승률 = 그 챔피언으로 한 내 승률
          + 상대/우리 팀에 있는 챔피언과의 상성 (저장된 경기의 10명 모두에서 센다)
          + 양 팀에 이미 뽑힌 챔피언들의 승률 차이
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from dataclasses import dataclass, field

from .analysis import find_me
from .draft import Draft
from .storage import Storage

log = logging.getLogger(__name__)

POSITION_FROM_LCU = {"top": "TOP", "jungle": "JUNGLE", "middle": "MIDDLE", "bottom": "BOTTOM", "utility": "UTILITY"}
# 표본이 이만큼(판) 쌓여야 기준값과 반반으로 섞인다. 실제 차이의 크기에서 정한 값 (k = 0.25 / 표준편차^2):
# 내 챔피언별 실력 차이 약 8%p, 상성·궁합 약 3%p, 챔피언 자체의 강함 약 2%p.
# 이보다 작게 잡으면 백여 판의 우연을 실력처럼 보여준다 (내 기록으로 검증했을 때 반반 찍기보다 나빴다).
K_BASE, K_CHAMPION, K_PAIR, K_STRENGTH = 40, 40, 250, 600
MIN_P, MAX_P = 0.35, 0.65  # 이 정도 데이터로 이보다 강하게 말하지 않는다
MIN_REASON_GAMES = 3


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

    def shrunk(self, k: float, prior: float) -> float:
        return (self.wins + k * prior) / (self.games + k)


@dataclass
class Suggestion:
    champion: int
    win_rate: float             # 예상 승률 (0~1)
    record: Tally               # 이 챔피언으로 한 내 전적
    versus: tuple[int, Tally] | None = None   # 눈에 띄는 상대 상성 (챔피언, 전적)
    partner: tuple[int, Tally] | None = None  # 눈에 띄는 우리 팀 궁합


@dataclass
class Advice:
    games: int                                  # 분석에 쓴 경기 수
    options: list[Suggestion] = field(default_factory=list)
    current: Suggestion | None = None           # 내가 고르는 중이거나 확정한 챔피언


def _logit(p: float) -> float:
    return math.log(p / (1 - p))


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
        self.overall = Tally()
        self.position: dict[str, Tally] = defaultdict(Tally)
        self.mine: dict[int, Tally] = defaultdict(Tally)
        self.mine_at: dict[tuple[str, int], Tally] = defaultdict(Tally)
        self.champ: dict[int, Tally] = defaultdict(Tally)
        self.versus: dict[tuple[int, int], Tally] = defaultdict(Tally)
        self.together: dict[tuple[int, int], Tally] = defaultdict(Tally)
        for r in records:
            for t in (self.overall, self.position[r.position], self.mine[r.me], self.mine_at[r.position, r.me]):
                t.add(r.win)
            for team, other, win in ((r.mine, r.theirs, r.win), (r.theirs, r.mine, not r.win)):
                for c in team:
                    self.champ[c].add(win)
                    for e in other:
                        self.versus[c, e].add(win)
                    for a in team:
                        if a != c:
                            self.together[c, a].add(win)

    def suggest(self, champ: int, position: str, allies: list[int], enemies: list[int]) -> Suggestion:
        base = self.position.get(position, Tally()).shrunk(K_BASE, 0.5)
        x = _logit(self.mine.get(champ, Tally()).shrunk(K_CHAMPION, base))
        own = self.champ.get(champ, Tally()).shrunk(K_STRENGTH, 0.5)
        notable = {}
        for name, table, others in (("versus", self.versus, enemies), ("partner", self.together, allies)):
            found = []
            for o in others:
                t = table.get((champ, o), Tally())
                delta = _logit(t.shrunk(K_PAIR, own)) - _logit(own)
                x += delta
                if t.games >= MIN_REASON_GAMES:
                    found.append((abs(delta), o, t))
            if found:
                _, o, t = max(found, key=lambda f: f[0])
                notable[name] = (o, t)
        for sign, others in ((1, allies), (-1, enemies)):
            for o in others:
                x += sign * _logit(self.champ.get(o, Tally()).shrunk(K_STRENGTH, 0.5))
        p = 1 / (1 + math.exp(-x))
        return Suggestion(champ, min(max(p, MIN_P), MAX_P), self.mine.get(champ, Tally()), **notable)


class Advisor:
    def __init__(self, storage: Storage):
        self.storage = storage
        self.records: list[Record] = []
        self._cache: dict[str, Record | None] = {}
        self._stats_cache: tuple[list, int, _Stats] | None = None

    def refresh(self) -> bool:
        """새로 저장된 경기를 읽는다 (파일을 읽으므로 백그라운드 스레드에서). 바뀌었으면 True."""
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
        changed = len(records) != len(self.records)
        if changed:
            self.records = records
        return changed

    def _stats(self, exclude_game: int) -> _Stats:
        records = self.records
        c = self._stats_cache
        if c is None or c[0] is not records or c[1] != exclude_game:
            c = (records, exclude_game, _Stats([r for r in records if not exclude_game or r.game_id != exclude_game]))
            self._stats_cache = c
        return c[2]

    def pool(self, position: str) -> list[int]:
        """그 포지션에서 해 본 챔피언 (많이 한 순)."""
        st = self._stats(0)
        pos = POSITION_FROM_LCU.get(position, "")
        mine = [(t.games, c) for (p, c), t in st.mine_at.items() if p == pos]
        return [c for n, c in sorted(mine, reverse=True)]

    def advise(self, draft: Draft, count: int = 3) -> Advice | None:
        """지금 밴픽에서 내 후보와 예상 승률. 기록이나 포지션이 없으면 None."""
        me = draft.me
        if me is None or me.position not in POSITION_FROM_LCU or not self.records:
            return None
        st = self._stats(draft.game_id)  # 다시 볼 때 그 경기 자신의 결과는 쓰지 않는다
        pos = POSITION_FROM_LCU[me.position]
        allies = [s.champion for s in draft.mine if s.champion > 0 and s.locked and not s.is_me]
        enemies = [s.champion for s in draft.theirs if s.champion > 0]
        advice = Advice(st.overall.games)
        if me.champion > 0:
            advice.current = st.suggest(me.champion, pos, allies, enemies)
        if not me.locked:
            taken = {*allies, *enemies, *draft.my_bans, *draft.their_bans}
            played = {c: t.games for (p, c), t in st.mine_at.items() if p == pos and c not in taken}
            usual = [c for c, n in played.items() if n >= 2]
            pool = usual if len(usual) >= count else list(played)
            options = [st.suggest(c, pos, allies, enemies) for c in pool]
            advice.options = sorted(options, key=lambda s: (-s.win_rate, -s.record.games))[:count]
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
