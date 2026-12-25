"""내 챔피언의 룬과 아이템: 많이들 가는 것 / 이 조합에서 평소보다 더 고르는 것 / 정석과 견준 승률.

자료 파일(%APPDATA%/LoLRecorder/builds.json)이 있을 때만 숫자가 나온다. 앱에는 들어 있지 않다. 형식은 docs/builds.md.

  * 많이들 가는 것(champions), 더 고르는 것(model): "더 많이 고른다"는 뜻이지 "더 이긴다"는 뜻이 아니다
  * 정석과 견준 승률(advice): 가장 많이 고르는 것(정석)과 다른 선택지의 승률 차이. 골드 차이나 상대 조합처럼 선택과
    승패에 함께 걸리는 것을 맞춘 뒤의 추정치이고 파일을 만들 때 계산해 둔다. 여기서는 지금 상대 조합에 맞는 목록을
    고르기만 한다. 차이가 작고 불확실하므로 하나를 정해 주지 않고 정석과 함께 구간, 판수를 보여준다
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .draft import Draft

log = logging.getLogger(__name__)

FORMAT = 1
ROLES = {"top": "TOP", "jungle": "JUNGLE", "middle": "MIDDLE", "bottom": "BOTTOM", "utility": "UTILITY"}
MIN_SHIFT = 0.03  # 평소보다 이만큼(3%p)은 더 골라야 보여준다
PREPARING, NO_CHAMPION, NO_SHIFT = "준비 중", "이 챔피언은 자료가 없습니다", "평소와 비슷합니다"
ROLE_ORDER = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
MIN_SEEN = 3       # 상대가 이만큼은 보여야 상대 조합에 맞춘 목록을 쓴다
ABOVE = ("better", "lean")  # 정석보다 위에 놓는 딱지: 구간이 0 을 넘거나, 높을 가능성이 큰 쪽
# 갈래마다 볼 상황 (앞의 것 먼저). 상황별 목록은 기본 목록과 다른 말을 할 때만 파일에 들어 있다
CONTEXTS = {"rune": ("vs_frontline", "vs_ranged", "vs_laner_melee", "vs_laner_ranged"), "start": (),
            "boots": ("vs_ad", "vs_ap_cc"), "first": ("vs_frontline", "vs_ranged"), "second": ("vs_tanks",)}
MELEE, TANK, AP, DMG, CC, SHARES = range(6)  # advice.traits 의 칸


@dataclass(frozen=True)
class RunePage:
    perks: tuple[int, ...]  # 핵심 룬, 주 룬 3개, 보조 룬 2개, 능력치 파편 3개
    share: float


@dataclass(frozen=True)
class ItemPath:
    start: tuple[int, ...]
    core: tuple[int, ...]   # 사는 순서대로 (신발 포함)
    share: float


@dataclass(frozen=True)
class Shift:
    id: int
    usual: float
    here: float


@dataclass(frozen=True)
class Option:
    """한 선택지. tag: ref 정석(가장 많이 고름) / better 구간이 정석보다 위 / lean 높은 쪽 / similar 비슷 / worse 구간이 아래."""
    id: int
    games: int
    share: float
    tag: str
    gain: float = 0.0   # 정석과의 승률 차이 (%p). 표본이 적을수록 0 쪽으로 당겨져 있다
    lo: float = 0.0     # 80% 구간
    hi: float = 0.0


@dataclass(frozen=True)
class Choice:
    slot: str                    # rune 핵심 룬 / start 시작 아이템 / boots 신발 / first 첫 아이템 / second 둘째 아이템
    options: tuple[Option, ...]  # 정석보다 위에 놓인 것, 정석, 나머지 순
    context: str = ""            # 상대 조합에 맞춘 목록이면 그 상황 (vs_frontline 등)
    after: int = 0               # second: 이 첫 아이템을 산 뒤

    def shown(self, count: int = 2) -> tuple[Option, ...]:
        """맨 위의 것과 정석은 꼭 넣는다 (정석이 맨 위면 그 다음 것)."""
        rest = self.options[1:]
        return (*self.options[:1], *(o for o in rest if o.tag == "ref"), *(o for o in rest if o.tag != "ref"))[:count]


@dataclass
class Build:
    champion: int
    role: str = ""
    source: str = ""                     # "에메랄드 16.24, 812 games"
    runes: list[RunePage] = field(default_factory=list)
    items: list[ItemPath] = field(default_factory=list)
    popular_note: str = ""               # 자료가 없을 때 대신 보여줄 글
    rune_shifts: list[Shift] = field(default_factory=list)
    item_shifts: list[Shift] = field(default_factory=list)
    shift_note: str = ""
    choices: list[Choice] = field(default_factory=list)   # 정석과 견준 승률
    choice_source: str = ""              # "Master+ 16.19-16.23, 6,856 games"
    rune_pages: dict[int, tuple[int, ...]] = field(default_factory=dict)  # 핵심 룬 -> 그 룬에서 가장 많이 쓰는 페이지

    @property
    def has_data(self) -> bool:
        return bool(self.runes or self.items or self.rune_shifts or self.item_shifts or self.choices)

    def item_ids(self) -> set[int]:
        picked = {i for c in self.choices if c.slot != "rune" for i in (c.after, *(o.id for o in c.options)) if i}
        return {i for path in self.items for i in (*path.start, *path.core)} | {s.id for s in self.item_shifts} | picked

    def perk_ids(self) -> set[int]:
        picked = {o.id for c in self.choices if c.slot == "rune" for o in c.options}
        return {i for page in self.runes for i in page.perks} | {s.id for s in self.rune_shifts} | picked

    def shown_choices(self, owned: set[int] | None = None) -> list[Choice]:
        """화면에 낼 갈래. 둘째 아이템은 첫 아이템 하나에 딸린 것만: 게임 전에는 목록 맨 위의 첫 아이템,
        게임 중(owned)에는 내가 산 첫 아이템. 게임 중에는 이미 바꿀 수 없는 룬과 시작 아이템을 뺀다."""
        seconds = [c for c in self.choices if c.slot == "second"]
        first = next((c for c in self.choices if c.slot == "first"), None)
        top = first.options[0].id if first and first.options else 0
        second = (next((c for c in seconds if owned and c.after in owned), None)
                  or next((c for c in seconds if c.after == top), None))
        skip = ("second",) if owned is None else ("second", "rune", "start")
        return [c for c in self.choices if c.slot not in skip] + ([second] if second else [])

    def as_dict(self) -> dict:
        return asdict(self)


def _ids(raw) -> tuple[int, ...]:
    return tuple(int(i) for i in raw or ())


def _shifts(table: dict, allies: list[int], enemies: list[int], count: int) -> list[Shift]:
    """평소 비율(base)에 우리 팀/상대 챔피언별 가중치를 더한 로지스틱."""
    out = []
    for key, row in table.items():
        usual = min(max(float(row["base"]), 1e-4), 1 - 1e-4)
        score = math.log(usual / (1 - usual))
        for champs, side, size in ((allies, "ally", 4), (enemies, "enemy", 5)):
            weights = row.get(side) or {}
            score += sum(float(weights.get(str(c), 0.0)) for c in champs)
            score -= float(row.get(side + "_mean", 0.0)) * len(champs) / size  # 평소에 만나는 조합의 몫
        here = 1 / (1 + math.exp(-min(max(score, -30.0), 30.0)))
        if here - usual >= MIN_SHIFT:
            out.append(Shift(int(key), usual, here))
    return sorted(out, key=lambda s: s.usual - s.here)[:count]


def situation(advice: dict, role: str, enemies: list[int]) -> set[str]:
    """보이는 상대 챔피언으로 본 상황. 아직 안 보이는 자리는 평균적인 챔피언으로 친다."""
    traits = advice.get("traits") or {}
    known = [traits[str(c)] for c in enemies if str(c) in traits][:5]
    out = set()
    if len(known) >= MIN_SEEN:
        melee = sum(t[MELEE] for t in known) * 5 / len(known)
        out |= {"vs_frontline"} if melee >= 3.0 else {"vs_ranged"} if melee <= 1.2 else set()
        mean_ap, mean_dmg, mean_cc = (float(x) for x in advice["mean"])
        rest = 5 - len(known)
        dmg = sum(t[DMG] for t in known) + rest * mean_dmg
        magic = (sum(t[AP] * t[DMG] for t in known) + rest * mean_ap * mean_dmg) / max(dmg, 1e-6)
        control = sum(t[CC] for t in known) + rest * mean_cc
        out |= {"vs_ad"} if magic <= 0.34 else {"vs_ap_cc"} if magic >= 0.56 or control >= 6.5 else set()
    if sum(t[TANK] for t in known) >= 2:
        out.add("vs_tanks")
    if role in ROLE_ORDER and known:  # 맞상대: 내 포지션에 주로 가는 상대 챔피언
        i = ROLE_ORDER.index(role)
        laner = max(known, key=lambda t: t[SHARES][i])
        if laner[SHARES][i] >= 0.5:
            out.add("vs_laner_melee" if laner[MELEE] else "vs_laner_ranged")
    return out


def _choice(slot: str, lists: dict, active: set[str], after: int = 0) -> Choice | None:
    context = next((c for c in CONTEXTS[slot] if c in active and lists.get(c)), "")
    rows = lists.get(context or "all") or []
    options = tuple(Option(int(r["id"]), int(r["n"]), float(r["share"]), str(r["tag"]), float(r.get("gain", 0.0)),
                           float(r.get("lo", 0.0)), float(r.get("hi", 0.0))) for r in rows)
    return Choice(slot, options, context, after) if options else None


class BuildBook:
    def __init__(self, path: Path | None = None):
        self.path = path
        self.data: dict | None = None
        self._changed_at: float | None = None

    def refresh(self) -> bool:
        """파일이 바뀌었으면 다시 읽는다. 바뀌었으면 True."""
        try:
            changed_at = self.path.stat().st_mtime if self.path else None
        except OSError:
            changed_at = None
        if changed_at == self._changed_at:
            return False
        self._changed_at = changed_at
        self.data = self._load() if changed_at is not None else None
        return True

    def _load(self) -> dict | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("format") != FORMAT or not isinstance(data.get("champions"), dict):
                raise ValueError(f"모르는 형식: {data.get('format')}")
            return data
        except (OSError, ValueError, AttributeError):
            log.warning("룬/아이템 자료를 읽지 못함: %s", self.path, exc_info=True)
            return None

    def build(self, draft: Draft) -> Build | None:
        """지금 밴픽에서 내 챔피언의 룬과 아이템. 챔피언을 아직 안 띄웠으면 None."""
        me = draft.me
        if me is None or me.champion <= 0:
            return None
        out = Build(me.champion, ROLES.get(me.position, ""), popular_note=PREPARING, shift_note=PREPARING)
        if self.data is None:
            return out
        try:
            self._fill(out, draft)
        except (KeyError, TypeError, ValueError, AttributeError):
            log.warning("룬/아이템 자료의 형식이 잘못됨: 챔피언 %d", me.champion, exc_info=True)
            return Build(me.champion, out.role, popular_note=NO_CHAMPION, shift_note=NO_CHAMPION)
        return out

    def _fill(self, out: Build, draft: Draft) -> None:
        data, key = self.data, str(out.champion)
        roles = data["champions"].get(key) or {}
        if out.role not in roles:  # 포지션을 모르거나 자료에 없는 포지션이면 그 챔피언이 가장 많이 가는 곳
            out.role = max(roles, key=lambda r: roles[r].get("games", 0), default=out.role)
        row = roles.get(out.role)
        out.popular_note = "" if row else NO_CHAMPION
        if row:
            patch = row.get("patch") or data.get("patch", "")
            out.source = f"{data.get('tier', '')} {patch}, {int(row.get('games', 0)):,} games".strip()
            out.runes = [RunePage(_ids(r["perks"]), float(r["share"])) for r in row.get("runes") or []][:2]
            out.items = [ItemPath(_ids(r.get("start")), _ids(r["core"]), float(r["share"]))
                         for r in row.get("items") or []][:3]
        enemies = [s.champion for s in draft.theirs if s.champion > 0]
        try:
            self._advise(out, data.get("advice"), enemies)
        except (KeyError, TypeError, ValueError, AttributeError, IndexError):
            log.warning("룬/아이템 승률 자료의 형식이 잘못됨: 챔피언 %d", out.champion, exc_info=True)
            out.choices, out.rune_pages = [], {}
        if not data.get("model"):
            return
        table = (data["model"].get(key) or {}).get(out.role)
        if not table:
            out.shift_note = NO_CHAMPION
            return
        allies = [s.champion for s in draft.mine if s.champion > 0 and s.locked and not s.is_me]
        out.rune_shifts = _shifts(table.get("runes") or {}, allies, enemies, 2)
        out.item_shifts = _shifts(table.get("items") or {}, allies, enemies, 4)
        out.shift_note = "" if out.rune_shifts or out.item_shifts else NO_SHIFT

    @staticmethod
    def _advise(out: Build, advice: dict | None, enemies: list[int]) -> None:
        """정석과 견준 승률. 이 챔피언/포지션의 자료가 없으면 아무것도 넣지 않는다."""
        if not isinstance(advice, dict):
            return
        roles = (advice.get("champions") or {}).get(str(out.champion)) or {}
        role = out.role if out.role in roles else "" if out.role else max(roles, key=lambda r: roles[r].get("games", 0),
                                                                           default="")
        cell = roles.get(role)
        if not cell:
            return
        active = situation(advice, role, enemies)
        for slot in ("rune", "start", "boots", "first"):
            choice = _choice(slot, cell.get(slot) or {}, active)
            if choice:
                out.choices.append(choice)
        for first, lists in (cell.get("second") or {}).items():
            choice = _choice("second", lists, active, int(first))
            if choice:
                out.choices.append(choice)
        out.rune_pages = {int(k): _ids(v) for k, v in (cell.get("pages") or {}).items()}
        if out.choices:
            out.role = out.role or role
            out.choice_source = f"{advice.get('source', '')}, {int(cell.get('games', 0)):,} games".strip(", ")
