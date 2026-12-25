"""게임 중 내 아이템과 양 팀 챔피언 읽기 (Live Client Data, 읽기 전용).

녹화와 따로 돈다: 여기서 오류가 나도 녹화에는 영향이 없고, 녹화하지 않는 게임에서도 보인다.
상대의 아이템은 읽지 않는다.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, Signal

from .draft import ChampionCatalog, Draft, Slot
from .events import PlayerIdentity
from .items import ItemCatalog
from .riot.local import LcuClient, LiveClient

log = logging.getLogger(__name__)

POSITIONS = {"TOP": "top", "JUNGLE": "jungle", "MIDDLE": "middle", "BOTTOM": "bottom", "UTILITY": "utility"}
LATE_SEC = 90.0  # 이보다 늦게 처음 봤으면 (게임 도중 앱을 켬) 이미 있던 아이템은 산 시각을 모른다


@dataclass(frozen=True)
class Purchase:
    item: int
    time: float | None  # 게임 시간(초). None = 앱을 켜기 전에 산 것


@dataclass
class LiveGame:
    champion: int = 0
    position: str = ""
    time: float = 0.0
    items: list[int] = field(default_factory=list)          # 지금 가진 것
    purchases: list[Purchase] = field(default_factory=list)  # 새로 생긴 순서
    runes: list[int] = field(default_factory=list)
    mine: list[Slot] = field(default_factory=list)
    theirs: list[Slot] = field(default_factory=list)

    def draft(self, seen: Draft | None = None) -> Draft:
        """실제 게임의 양 팀. 이 게임의 밴픽을 봤으면 (seen) 밴은 그대로 가져온다."""
        d = Draft(mine=self.mine, theirs=self.theirs)
        if seen and seen.picks() and set(seen.picks()) <= set(d.picks()):
            d.game_id, d.my_bans, d.their_bans, d.steps = seen.game_id, seen.my_bans, seen.their_bans, seen.steps
            order = {s.champion: s.order for s in (*seen.mine, *seen.theirs)}
            for s in (*d.mine, *d.theirs):
                s.order = order.get(s.champion, 0)
        return d

    def matches(self, d: Draft | None) -> bool:
        """d 가 이 게임의 밴픽인지 (마지막 교환까지 같은지)."""
        return bool(d and d.me and d.me.champion == self.champion
                    and set(d.picks()) == {s.champion for s in (*self.mine, *self.theirs)})


def champion_id(player: dict, catalog: ChampionCatalog) -> int:
    alias = str(player.get("rawChampionName") or "").rsplit("_", 1)[-1].casefold()
    shown = str(player.get("championName") or "")
    return next((c for c, a in catalog.aliases.items() if a.casefold() == alias), 0) or \
        next((c for c, n in catalog.names.items() if n == shown), 0)


class ItemTracker:
    """가진 아이템이 바뀐 것으로 산 순서를 알아낸다."""

    def __init__(self):
        self.owned: Counter | None = None
        self.purchases: list[Purchase] = []

    def update(self, owned: Counter, game_time: float) -> tuple[list[int], list[int]]:
        """(새로 생긴 것, 없어진 것)."""
        late = self.owned is None and game_time > LATE_SEC
        old, self.owned = self.owned or Counter(), owned
        added = list((owned - old).elements())
        self.purchases += [Purchase(i, None if late else game_time) for i in added]
        return added, list((old - owned).elements())


class LiveGameWatcher(QObject):
    updated = Signal(object)            # LiveGame (처음, 그리고 아이템이 바뀔 때)
    items_changed = Signal(object)      # {"time", "added", "removed", "items"}
    ended = Signal()
    assets_changed = Signal()

    IDLE_SEC, POLL_SEC, GONE_SEC = 5.0, 3.0, 15.0

    def __init__(self, champions: ChampionCatalog, items: ItemCatalog, live: LiveClient | None = None):
        super().__init__()
        self.champions, self.items = champions, items
        self.live = live or LiveClient()
        self._tracker: ItemTracker | None = None
        self._runes: list[int] = []
        self._seen_at = 0.0
        self._lcu: LcuClient | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="live-game")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(10)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                delay = self._tick()
            except Exception:
                log.exception("게임 중 아이템 읽기 오류")
                delay = self.IDLE_SEC
            self._stop.wait(delay)

    def _tick(self) -> float:
        stats = self.live.game_stats()
        if stats is None:
            if self._tracker is not None and time.monotonic() - self._seen_at > self.GONE_SEC:
                self._tracker = None
                self.ended.emit()
            return self.IDLE_SEC if self._tracker is None else self.POLL_SEC
        self._seen_at = time.monotonic()
        game_time = float(stats.get("gameTime") or 0)
        name, players = self.live.active_player_name(), self.live.player_list()
        who = PlayerIdentity(name or "", players)
        me = next((p for p in players if who.is_me(p.get("riotId") or p.get("summonerName"))), None) if name else None
        if me is None:  # 로딩 중이거나 관전
            return self.POLL_SEC
        first = self._tracker is None
        if first:
            self._tracker, self._runes = ItemTracker(), []
        if not self._runes:
            self._runes = self.live.active_runes()
        owned = Counter({int(i["itemID"]): max(1, int(i.get("count") or 1)) for i in me.get("items") or []
                         if i.get("itemID")})
        added, removed = self._tracker.update(owned, game_time)
        if not (first or added or removed):
            return self.POLL_SEC

        def slots(mine: bool) -> list[Slot]:
            return [Slot(champion=champion_id(p, self.champions), locked=True, is_me=p is me,
                         position=POSITIONS.get(p.get("position") or "", ""))
                    for p in players if (p.get("team") == me.get("team")) == mine]

        game = LiveGame(champion_id(me, self.champions), POSITIONS.get(me.get("position") or "", ""), game_time,
                        sorted(owned.elements()), list(self._tracker.purchases), list(self._runes),
                        slots(True), slots(False))
        self.updated.emit(game)
        if added or removed:
            self.items_changed.emit({"time": round(game_time, 1), "added": added, "removed": removed,
                                     "items": game.items})
        self._fetch_images(game)
        return self.POLL_SEC

    def _fetch_images(self, game: LiveGame) -> None:
        champs = {s.champion for s in (*game.mine, *game.theirs) if s.champion > 0}
        need = self.items.missing(set(game.items)) or any(not self.champions.path("portrait", c).exists() for c in champs)
        if not need:
            return
        self._lcu = self._lcu or LcuClient.connect()
        if self._lcu is None:
            return
        got = self.items.ensure(self._lcu, set(game.items))
        got |= self.champions.ensure(self._lcu, champs, champs)
        if got:
            self.assets_changed.emit()
        else:
            self._lcu = None  # 클라이언트가 다시 켜졌을 수 있으니 다음에는 새로 연결
