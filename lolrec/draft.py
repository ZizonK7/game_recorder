"""밴픽(챔피언 선택) 읽기.

롤 클라이언트(LCU)의 챔피언 선택 상태를 읽기만 한다. 픽/밴을 대신 하거나 클라이언트에 무언가를 보내지 않는다.

  * parse_session : LCU 응답 -> Draft (화면/저장용)
  * ChampionCatalog : 챔피언 이름/그림. 클라이언트에서 받아 PC 에 저장해 두고 다시 쓴다
  * DraftWatcher : 백그라운드에서 밴픽을 지켜보며 시그널로 알린다

클라이언트가 아직 공개하지 않은 것(상대의 동시 밴, 상대가 고르는 중인 챔피언)은 응답에 섞여 있어도 보여주지 않고,
소환사 이름은 읽지 않는다 (솔로랭크 챔피언 선택에서는 이름이 숨겨진다).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from .riot.local import LcuClient

log = logging.getLogger(__name__)

DRAFT_FILE = "draft.json"
MINE, THEIRS = "mine", "theirs"
NO_BAN = -1  # 밴을 하지 않고 넘어감
TEAM_SIZE = 5


@dataclass
class Slot:
    cell: int = -1
    position: str = ""      # top / jungle / middle / bottom / utility / ""
    champion: int = 0       # 0 = 아직 없음
    locked: bool = False
    active: str = ""        # 지금 차례면 "pick" / "ban"
    is_me: bool = False
    order: int = 0          # 몇 번째로 뽑힌 챔피언인지 (0 = 아직이거나 모름)
    turn: int = 0           # 아직 안 뽑았으면 몇 번째로 뽑을 차례인지 (픽 순서를 바꾸면 달라진다)
    ban: int = 0            # 이 사람이 밴한 챔피언 (0 = 아직이거나 모름, NO_BAN = 밴 안 함)


@dataclass
class Draft:
    phase: str = ""         # PLANNING / BAN_PICK / FINALIZATION / GAME_STARTING
    game_id: int = 0
    mine: list[Slot] = field(default_factory=list)
    theirs: list[Slot] = field(default_factory=list)
    my_bans: list[int] = field(default_factory=list)      # 0 = 아직, NO_BAN = 밴 안 함
    their_bans: list[int] = field(default_factory=list)
    steps: list[dict] = field(default_factory=list)       # 끝난 순서대로 {"team", "type", "champion"}
    time_left: float = 0.0
    time_total: float = 0.0
    pickable: list[int] = field(default_factory=list)     # 내가 고를 수 있는 챔피언 (비면 모름). 저장하지 않음

    @property
    def me(self) -> Slot | None:
        return next((s for s in self.mine if s.is_me), None)

    @property
    def acting(self) -> set[str]:
        """지금 차례인 팀 (동시 밴이면 둘 다)."""
        return {t for t, slots in ((MINE, self.mine), (THEIRS, self.theirs)) if any(s.active for s in slots)}

    @property
    def acting_type(self) -> str:
        return next((s.active for s in (*self.mine, *self.theirs) if s.active), "")

    def picks(self) -> list[int]:
        return [s.champion for s in (*self.mine, *self.theirs) if s.champion > 0]

    def champions(self) -> set[int]:
        return {c for c in (*self.picks(), *self.my_bans, *self.their_bans) if c > 0}


def parse_session(session: dict, now_ms: float | None = None) -> Draft:
    """/lol-champ-select/v1/session 응답을 Draft 로 바꾼다."""
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    my_team = [p for p in session.get("myTeam") or [] if isinstance(p, dict)]
    their_team = [p for p in session.get("theirTeam") or [] if isinstance(p, dict)]
    my_cells = {p.get("cellId") for p in my_team}
    local = session.get("localPlayerCellId")

    steps: list[dict] = []
    bans: dict[str, list[int]] = {MINE: [], THEIRS: []}
    banned: dict[int, int] = {}
    active: dict[int, str] = {}
    locked: set[int] = set()
    turns: dict[int, int] = {}
    pick_no = 0
    has_pick_actions = False
    groups = [[a for a in g or [] if isinstance(a, dict) and a.get("type") in ("ban", "pick")]
              for g in session.get("actions") or []]
    # 밴 뒤의 픽이 시작됐으면 그 밴은 끝난 것이다 (시간이 지나 안 한 밴이 완료로 오지 않아도 노밴으로 본다)
    last_pick = max((i for i, g in enumerate(groups) for a in g
                     if a["type"] == "pick" and (a.get("completed") or a.get("isInProgress"))), default=-1)
    for i, group in enumerate(groups):
        over = i < last_pick
        # 동시 밴은 모두 끝나야 공개된다. 그 전에는 상대 밴을 보여주지 않는다
        revealed = over or all(a.get("completed") for a in group if a["type"] == "ban")
        for a in group:
            cell, kind, champ = a.get("actorCellId"), a["type"], int(a.get("championId") or 0)
            team = MINE if cell in my_cells else THEIRS
            has_pick_actions |= kind == "pick"
            done = bool(a.get("completed"))
            if not done and a.get("isInProgress"):
                active[cell] = kind
            if kind == "pick":
                pick_no += 1
                if not done:
                    turns.setdefault(cell, pick_no)
                if done:
                    locked.add(cell)
                    if champ > 0:
                        steps.append({"team": team, "type": "pick", "champion": champ})
                continue
            shown = (done or over) and (team == MINE or revealed)
            value = (champ if done and champ > 0 else NO_BAN) if shown else 0
            bans[team].append(value)
            if shown:
                banned[cell] = value
                steps.append({"team": team, "type": "ban", "champion": value})

    raw_bans = session.get("bans") or {}
    for team, key in ((MINE, "myTeamBans"), (THEIRS, "theirTeamBans")):
        if not bans[team]:
            bans[team] = [int(c) for c in raw_bans.get(key) or [] if c]

    order = {}
    for i, st in enumerate((s for s in steps if s["type"] == "pick"), 1):
        order.setdefault((st["team"], st["champion"]), i)

    def slot(p: dict, team: str) -> Slot:
        cell = p.get("cellId", -1)
        champ = int(p.get("championId") or 0)
        done = cell in locked if has_pick_actions else champ > 0
        if team == THEIRS and not done:
            champ = 0  # 상대가 고르는 중인 챔피언은 공개되지 않은 정보
        elif champ <= 0:
            champ = max(0, int(p.get("championPickIntent") or 0))
        return Slot(cell=cell, position=(p.get("assignedPosition") or "").lower(), champion=max(0, champ),
                    locked=done and champ > 0, active=active.get(cell, ""),
                    is_me=team == MINE and cell == local, order=order.get((team, champ), 0) if done else 0,
                    turn=0 if done else turns.get(cell, 0), ban=banned.get(cell, 0))

    timer = session.get("timer") or {}
    total = max(0.0, float(timer.get("totalTimeInPhase") or 0))
    left = float(timer.get("adjustedTimeLeftInPhase") or 0)
    sent = float(timer.get("internalNowInEpochMs") or 0)
    if sent and 0 <= now_ms - sent <= total:
        left -= now_ms - sent  # 응답은 마지막으로 상태가 바뀐 때의 값이다
    if timer.get("isInfinite"):
        left = total = 0.0
    return Draft(
        phase=str(timer.get("phase") or ""), game_id=int(session.get("gameId") or 0),
        mine=[slot(p, MINE) for p in my_team], theirs=[slot(p, THEIRS) for p in their_team],
        my_bans=bans[MINE], their_bans=bans[THEIRS], steps=steps,
        time_left=min(max(left, 0.0), total) / 1000, time_total=total / 1000,
    )


# --------------------------------------------------------------------------- 저장

def save_draft(path: Path, draft: Draft) -> None:
    data = asdict(draft)
    data["time_left"] = data["time_total"] = 0.0
    del data["pickable"]
    for s in (*data["mine"], *data["theirs"]):
        s["active"] = ""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load_draft(path: Path) -> Draft | None:
    """저장된 밴픽. 없거나 손상됐으면 None."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        slot_keys = {f.name for f in fields(Slot)}
        for team in (MINE, THEIRS):
            data[team] = [Slot(**{k: v for k, v in s.items() if k in slot_keys}) for s in data.get(team) or []]
        return Draft(**{k: v for k, v in data.items() if k in {f.name for f in fields(Draft)}})
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, AttributeError):
        log.warning("저장된 밴픽을 읽지 못함: %s", path, exc_info=True)
        return None


# --------------------------------------------------------------------------- 챔피언 이름/그림

# 클라이언트는 한국어 이름과 내부 이름(alias)만 준다. 내부 이름을 띄어 쓴 것과 다른 영어 이름들
ENGLISH_NAMES = {
    "Belveth": "Bel'Veth", "Chogath": "Cho'Gath", "DrMundo": "Dr. Mundo", "FiddleSticks": "Fiddlesticks",
    "JarvanIV": "Jarvan IV", "KSante": "K'Sante", "Kaisa": "Kai'Sa", "Khazix": "Kha'Zix", "KogMaw": "Kog'Maw",
    "Leblanc": "LeBlanc", "MonkeyKing": "Wukong", "Nunu": "Nunu & Willump", "RekSai": "Rek'Sai",
    "Renata": "Renata Glasc", "Velkoz": "Vel'Koz",
}


def english_name(alias: str) -> str:
    return ENGLISH_NAMES.get(alias) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", alias)


def write_file(dst: Path, data: bytes) -> bool:
    """쓰다가 끊겨도 깨진 파일이 남지 않게 임시 파일로 쓴 뒤 바꾼다."""
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(dst)
        return True
    except OSError:
        log.warning("그림 저장 실패: %s", dst, exc_info=True)
        return False


class ChampionCatalog:
    """챔피언 이름과 그림. 롤 클라이언트가 가진 파일을 받아 저장해 두므로 클라이언트가 꺼져 있어도 보인다."""

    SUMMARY = "/lol-game-data/assets/v1/champion-summary.json"
    DETAIL = "/lol-game-data/assets/v1/champions/{}.json"
    ICON = "/lol-game-data/assets/v1/champion-icons/{}.png"
    KINDS = {"portrait": "loadScreenPath", "splash": "splashPath"}
    EXTRA_PER_CALL = 5  # 후보 챔피언 자료는 조금씩 받아 밴픽 갱신이 늦어지지 않게 한다

    def __init__(self, folder: Path):
        self.folder = folder
        self.names: dict[int, str] = {}
        self.aliases: dict[int, str] = {}
        self._traits: dict[int, dict] = {}  # 피해 종류 / 단단함 / 군중 제어 (0~3)
        self._failed: set[tuple[str, int]] = set()
        self._names_fresh = False
        for file, target, kind in (("names.json", self.names, str), ("aliases.json", self.aliases, str),
                                   ("traits.json", self._traits, dict)):
            try:
                raw = json.loads((folder / file).read_text(encoding="utf-8"))
                target.update({int(k): kind(v) for k, v in raw.items()})
            except FileNotFoundError:
                pass
            except (OSError, ValueError, AttributeError, TypeError):
                log.warning("챔피언 자료를 읽지 못함: %s", file, exc_info=True)

    def name(self, champ: int) -> str:
        return self.names.get(champ, "") or (f"#{champ}" if champ > 0 else "")

    def english(self, champ: int) -> str:
        alias = self.aliases.get(champ)
        return english_name(alias) if alias else self.name(champ)

    def traits(self, champ: int) -> dict | None:
        return self._traits.get(champ)

    def path(self, kind: str, champ: int) -> Path:
        return self.folder / f"{champ}_{kind}.{'png' if kind == 'icon' else 'jpg'}"

    def new_session(self) -> None:
        """새 밴픽: 이름을 다시 받고(신규 챔피언), 지난번에 못 받은 그림도 다시 시도한다."""
        self._names_fresh = False
        self._failed.clear()

    def ensure(self, lcu: LcuClient, icons: set[int], arts: set[int], extra: list[int] = ()) -> bool:
        """없는 이름/그림을 클라이언트에서 받는다. 새로 받은 것이 있으면 True.

        icons: 아이콘만, arts: 큰 그림과 특성까지, extra: 아이콘과 특성 (급하지 않으므로 나눠서)."""
        got = self._load_names(lcu)
        for c in icons | arts:
            got |= self._fetch(lcu, "icon", c, self.ICON.format(c))
        for c in arts:
            todo = [k for k in self.KINDS if (k, c) not in self._failed and not self.path(k, c).exists()]
            if not todo and not self._need_traits(c):
                continue
            detail = lcu.get(self.DETAIL.format(c))
            got |= self._keep_traits(c, detail)
            skins = detail.get("skins") if isinstance(detail, dict) else None
            base = skins[0] if skins else {}
            for k in todo:
                got |= self._fetch(lcu, k, c, base.get(self.KINDS[k]))
        waiting = [c for c in extra if self._need_traits(c)
                   or (("icon", c) not in self._failed and not self.path("icon", c).exists())]
        for c in waiting[:self.EXTRA_PER_CALL]:
            got |= self._fetch(lcu, "icon", c, self.ICON.format(c))
            if self._need_traits(c):
                got |= self._keep_traits(c, lcu.get(self.DETAIL.format(c)))
        return got

    def _need_traits(self, champ: int) -> bool:
        return champ not in self._traits and ("traits", champ) not in self._failed

    def _keep_traits(self, champ: int, detail) -> bool:
        if not self._need_traits(champ):
            return False
        try:
            play = detail["playstyleInfo"]
            self._traits[champ] = {
                "damage": str(detail["tacticalInfo"]["damageType"]).removeprefix("k").lower(),
                "durability": int(play["durability"]), "control": int(play["crowdControl"])}
        except (KeyError, TypeError, ValueError):
            self._failed.add(("traits", champ))
            return False
        write_file(self.folder / "traits.json", json.dumps(self._traits).encode("utf-8"))
        return True

    def _load_names(self, lcu: LcuClient) -> bool:
        if self._names_fresh:
            return False
        self._names_fresh = True
        data = lcu.get(self.SUMMARY)
        if not isinstance(data, list):
            return False
        names = {int(c["id"]): str(c["name"]) for c in data
                 if isinstance(c, dict) and c.get("name") and int(c.get("id") or 0) > 0}
        aliases = {int(c["id"]): str(c["alias"]) for c in data
                   if isinstance(c, dict) and c.get("alias") and int(c.get("id") or 0) > 0}
        if not names or (names, aliases) == (self.names, self.aliases):
            return False
        self.names, self.aliases = names, aliases
        write_file(self.folder / "aliases.json", json.dumps(aliases).encode("utf-8"))
        write_file(self.folder / "names.json", json.dumps(names, ensure_ascii=False).encode("utf-8"))
        return True

    def _fetch(self, lcu: LcuClient, kind: str, champ: int, url: str | None) -> bool:
        dst = self.path(kind, champ)
        if (kind, champ) in self._failed or dst.exists():
            return False
        data = lcu.get_bytes(url) if url else None
        if data and write_file(dst, data):
            return True
        self._failed.add((kind, champ))
        return False


# --------------------------------------------------------------------------- 감시

class DraftWatcher(QObject):
    updated = Signal(object)    # Draft
    ended = Signal(bool)        # True = 게임 시작, False = 닷지 등으로 취소
    assets_changed = Signal()   # 챔피언 이름/그림을 새로 받음

    # 밴픽이 끝난 뒤에도 그 밴픽이 "지금 게임의 것"인 상태
    GAME_PHASES = {"GameStart", "InProgress", "Reconnect"}

    def __init__(self, catalog: ChampionCatalog, advisor=None, items=None):
        super().__init__()
        self.catalog = catalog
        self.items = items      # items.ItemCatalog (추천 룬/아이템 그림)
        self.advisor = advisor  # advisor.Advisor (없으면 추천 없이 밴픽만)
        self.last: Draft | None = None
        self._live = False
        self._pickable: tuple[tuple, list[int]] = ((), [])
        self._lcu: LcuClient | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="draft-watcher")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(10)

    def draft_for(self, game_id: int | None) -> Draft | None:
        """지금 시작한 게임의 밴픽. 다른 게임의 것이 분명하면 None."""
        d = self.last
        if d is None or (d.game_id and game_id and d.game_id != game_id):
            return None
        return d

    def _refresh_advisor(self) -> None:
        try:
            if self.advisor is not None and self.advisor.refresh():
                self.assets_changed.emit()
        except Exception:
            log.exception("경기 기록 분석 실패")

    def _run(self) -> None:
        self._refresh_advisor()
        while not self._stop.is_set():
            try:
                delay = self._tick()
            except Exception:  # 밴픽 표시가 실패해도 녹화에는 영향이 없어야 한다
                log.exception("밴픽 읽기 오류")
                delay = 5.0
            self._stop.wait(delay)

    def _tick(self) -> float:
        """한 번 확인하고, 다음 확인까지 기다릴 시간(초)을 돌려준다."""
        if self._lcu is None:
            self._lcu = LcuClient.connect()
            if self._lcu is None:
                self._finish(started=False)
                return 5.0
        phase = self._lcu.gameflow_phase()
        if phase is None:  # 클라이언트가 꺼졌거나 다시 켜짐 -> 다음에 다시 연결
            self._lcu = None
            return 2.0
        if phase == "ChampSelect":
            session = self._lcu.get("/lol-champ-select/v1/session")
            if isinstance(session, dict) and session.get("myTeam") and not session.get("isSpectating"):
                if not self._live:
                    self._live = True
                    self._pickable = ((), [])
                    self.catalog.new_session()
                    self._refresh_advisor()  # 지난번 밴픽 뒤에 끝난 경기까지
                d = self.last = parse_session(session)
                d.pickable = self._read_pickable(d)
                self.updated.emit(d)
                pool = self.advisor.pool(d.me.position) if self.advisor and d.me else []
                got = self.catalog.ensure(self._lcu, d.champions(), set(d.picks()), pool)
                build = self.advisor.builds.build(d) if self.advisor and self.items else None
                if build:
                    got |= self.items.ensure(self._lcu, build.item_ids(), build.perk_ids())
                if got:
                    self.assets_changed.emit()
            return 0.5
        started = phase in self.GAME_PHASES
        self._finish(started)
        if not started:
            self.last = None
        return 2.0

    def _read_pickable(self, d: Draft) -> list[int]:
        """내가 가진(고를 수 있는) 챔피언. 밴/픽이 진행될 때만 다시 읽는다."""
        key = (len(d.steps), d.phase, d.acting_type)
        if self._pickable[0] != key:
            ids = self._lcu.get("/lol-champ-select/v1/pickable-champion-ids")
            ids = [i for i in ids if isinstance(i, int) and i > 0] if isinstance(ids, list) else []
            self._pickable = (key, ids)
        return self._pickable[1]

    def _finish(self, started: bool) -> None:
        if self._live:
            self._live = False
            self.ended.emit(started)
