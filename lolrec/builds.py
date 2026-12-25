"""내 챔피언의 룬과 아이템: 많이들 가는 것 / 이 조합에서 평소보다 더 고르는 것.

자료 파일(%APPDATA%/LoLRecorder/builds.json)이 있을 때만 숫자가 나온다. 앱에는 들어 있지 않다. 형식은 docs/builds.md.
"더 많이 고른다"는 뜻이지 "더 이긴다"는 뜻이 아니므로 승률은 다루지 않는다.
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

    @property
    def has_data(self) -> bool:
        return bool(self.runes or self.items or self.rune_shifts or self.item_shifts)

    def item_ids(self) -> set[int]:
        return {i for path in self.items for i in (*path.start, *path.core)} | {s.id for s in self.item_shifts}

    def perk_ids(self) -> set[int]:
        return {i for page in self.runes for i in page.perks} | {s.id for s in self.rune_shifts}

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
        if not data.get("model"):
            return
        table = (data["model"].get(key) or {}).get(out.role)
        if not table:
            out.shift_note = NO_CHAMPION
            return
        allies = [s.champion for s in draft.mine if s.champion > 0 and s.locked and not s.is_me]
        enemies = [s.champion for s in draft.theirs if s.champion > 0]
        out.rune_shifts = _shifts(table.get("runes") or {}, allies, enemies, 2)
        out.item_shifts = _shifts(table.get("items") or {}, allies, enemies, 4)
        out.shift_note = "" if out.rune_shifts or out.item_shifts else NO_SHIFT
