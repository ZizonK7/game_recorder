"""조합 -> 승률 모델의 계산부.

계수 파일(%APPDATA%/LoLRecorder/draft_model.json)이 있을 때만 쓴다. 앱에는 들어 있지 않다.
팀의 점수 = 챔피언(포지션별) 효과의 합 + 조합 규칙(탱커 없음, 군중 제어 부족, AD/AP 쏠림, 원딜 챔피언 둘 이상,
제 포지션이 아닌 챔피언 수) 효과이고,
승률은 두 팀 점수 차이의 로지스틱이다. 챔피언끼리의 상성/궁합 항은 없다.

  * 아직 안 뽑힌 자리는 그 포지션에서 많이 쓰는 챔피언으로 여러 번 채워 평균낸다
  * 상대는 포지션이 보이지 않으므로 챔피언별 포지션 사용 횟수로 가장 그럴듯하게 배정한다
"""

from __future__ import annotations

import json
import logging
import math
import random
from itertools import permutations
from operator import add
from pathlib import Path

log = logging.getLogger(__name__)

ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
SAMPLES = 200
MIN_GAMES = 300  # 그 포지션에서 이만큼은 나온 챔피언만 추천 후보로 쓴다
N, STRENGTH, AP, DMG, CC, TANK, OFF_ROLE, MARKSMAN = range(8)  # 뒤의 둘은 예전 계수 파일에 없다 (0 으로 본다)
RULES = ("no_tank", "low_cc", "ad_heavy", "ap_heavy", "two_marksmen", "off_role")


class DraftModel:
    def __init__(self, data: dict):
        self.games = int(data["games"])
        self.tier, self.patches = str(data["tier"]), str(data["patches"])
        self.defects = {k: float(data["defects"].get(k, 0.0)) for k in RULES}
        self.low_cc, self.ad_heavy, self.ap_heavy = (float(data[k]) for k in ("low_cc", "ad_heavy", "ap_heavy"))
        self.table = {r: {int(c): (*map(float, v), 0.0, 0.0)[:8] for c, v in data["champions"][r].items()} for r in ROLES}
        self.mean = {}
        for r, rows in self.table.items():
            total = sum(v[N] for v in rows.values())
            self.mean[r] = tuple(sum(v[N] * v[i] for v in rows.values()) / total for i in range(8))
        self.marksmen = {c for rows in self.table.values() for c, v in rows.items() if v[MARKSMAN]}
        self._fills: dict[frozenset, list[tuple]] = {}

    @classmethod
    def load(cls, path: Path) -> "DraftModel | None":
        try:
            return cls(json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError, IndexError):
            log.warning("승률 모델 파일을 읽지 못함: %s", path, exc_info=True)
            return None

    def candidates(self, role: str) -> list[int]:
        """그 포지션에서 충분히 나온 챔피언 (모델 효과가 큰 순)."""
        rows = self.table.get(role, {})
        return sorted((c for c, v in rows.items() if v[N] >= MIN_GAMES), key=lambda c: -rows[c][STRENGTH])

    def assign(self, champions: list[int], known: dict[str, int] | None = None) -> dict[str, int]:
        """포지션을 모르는 챔피언들을 빈 자리에 가장 그럴듯하게 배정한다."""
        out = dict(known or {})
        free = [r for r in ROLES if r not in out]
        champions = champions[:len(free)]
        best = max(permutations(free, len(champions)),
                   key=lambda roles: sum(math.log(self._count(r, c) + 0.5) for r, c in zip(roles, champions)))
        out.update(zip(best, champions))
        return out

    def _count(self, role: str, champ: int) -> float:
        row = self.table[role].get(champ)
        return row[N] if row else 0.0

    def _fill(self, missing: frozenset) -> list[tuple]:
        """빈 자리를 채운 표본들의 (피해 비중, 마법 피해, 군중 제어, 탱커 수, 제 포지션 아님, 원딜 챔피언) 합."""
        if missing not in self._fills:
            rnd = random.Random(0)  # 같은 밴픽이면 항상 같은 숫자가 나오게
            sums = [(0.0,) * 6] * (SAMPLES if missing else 1)
            for role in sorted(missing):
                rows = list(self.table[role].values())
                picked = rnd.choices(rows, weights=[v[N] for v in rows], k=len(sums))
                sums = [tuple(map(add, s, self._shape(v))) for s, v in zip(sums, picked)]
            self._fills[missing] = sums
        return self._fills[missing]

    @staticmethod
    def _shape(v: tuple) -> tuple:
        return v[DMG], v[AP] * v[DMG], v[CC], v[TANK], v[OFF_ROLE], v[MARKSMAN]

    def _row(self, role: str, champ: int) -> tuple:
        """이 포지션에서 못 본 챔피언: 효과는 0, 성격은 포지션 평균, 제 포지션이 아니다."""
        return self.table[role].get(champ) or (0.0, 0.0, *self.mean[role][AP:OFF_ROLE], 1.0, float(champ in self.marksmen))

    def team_score(self, team: dict[str, int]) -> float:
        score, known = 0.0, (0.0,) * 6
        for role in ROLES:
            if role in team:
                v = self._row(role, team[role])
                score += v[STRENGTH]
                known = tuple(map(add, known, self._shape(v)))
            else:
                score += self.mean[role][STRENGTH]
        fills, rule, total = self._fill(frozenset(r for r in ROLES if r not in team)), self.defects, 0.0
        for fill in fills:
            dmg, ap, cc, tanks, off, marksmen = map(add, known, fill)
            share = ap / max(dmg, 1e-9)
            total += (rule["no_tank"] * (tanks < 0.5) + rule["low_cc"] * (cc <= self.low_cc)
                      + rule["ad_heavy"] * (share < self.ad_heavy) + rule["ap_heavy"] * (share > self.ap_heavy)
                      + rule["two_marksmen"] * (marksmen > 1.5) + rule["off_role"] * off)
        return score + total / len(fills)

    def win_rate(self, mine: dict[str, int], theirs: dict[str, int]) -> float:
        """우리 팀이 이길 확률 (진영은 반영하지 않음)."""
        return 1 / (1 + math.exp(self.team_score(theirs) - self.team_score(mine)))
