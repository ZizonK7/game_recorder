"""조합 -> 승률 모델의 계산부.

계수 파일(%APPDATA%/LoLRecorder/draft_model.json)이 있을 때만 쓴다. 앱에는 들어 있지 않다. 형식은 docs/draft-model.md.

  * 2판 (DraftModel): 팀의 점수 = 챔피언(포지션별) 효과의 합 + 조합 규칙(탱커 없음, 군중 제어 부족, AD/AP 쏠림,
    원딜 챔피언 둘 이상, 제 포지션이 아닌 챔피언 수). 승률은 두 팀 점수 차이의 로지스틱. 챔피언끼리의 항은 없다
  * 3판 (PairModel, "version": 3): 여기에 라인 맞상대, 아군 궁합, 다른 라인 상성, 진영을 더한다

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
            data = json.loads(path.read_text(encoding="utf-8"))
            return (PairModel if data.get("version") == 3 else cls)(data)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError, IndexError, AttributeError, OverflowError):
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

    def win_rate(self, mine: dict[str, int], theirs: dict[str, int], side: int = 0) -> float:
        """우리 팀이 이길 확률 (2판은 진영을 반영하지 않는다)."""
        return 1 / (1 + math.exp(self.team_score(theirs) - self.team_score(mine)))

    def sample(self, role: str, champ: int) -> int:
        row = self.table.get(role, {}).get(champ)
        return int(row[N]) if row else 0

    def explain(self, mine: dict[str, int], theirs: dict[str, int], role: str) -> list[tuple[str, int, float]]:
        return []  # 2판에는 챔피언끼리의 항이 없다


# --------------------------------------------------------------------------- 3판: 챔피언끼리의 상성/궁합

EM_N, WIDTH = 6, 7
_NONE = (0.0, 0)


class PairModel(DraftModel):
    """3판 계수 파일 ("version": 3). 2판의 챔피언(포지션별) 효과에 라인 맞상대, 아군 궁합, 다른 라인 상성을 더하고,
    조합 규칙은 연속값(AD/AP 쏠림의 정도, 군중 제어 합, 앞라인 수)으로 본다. 진영(블루/레드)도 반영한다.

    계수는 모두 이미 결합 가중치를 곱한 로짓이라 더하기만 하면 된다.
      champions[포지션][챔피언] = [판수, 강함, 마법 비율, 피해 비중, 군중 제어, 앞라인, 기준 티어 판수]
      lane = [포지션 번호, a, b, a 쪽 로짓, 판수] (a < b),  ally = [i, a, j, b, 로짓, 판수] (i < j),
      cross = [i, a, j, b, (i, a) 쪽 로짓] ((i, a) < (j, b), i != j)
    아직 안 뽑힌 자리: 강함은 그 포지션의 평균, 그 자리가 낀 맞상대/궁합/상성은 0, 조합 규칙은 그 포지션에서
    많이 쓰는 챔피언으로 여러 번 채워 평균낸다 (2판과 같음).
    """

    version = 3
    samples = SAMPLES

    def __init__(self, data: dict):
        self.games = int(data["games"])
        self.tier, self.patches = str(data["tier"]), str(data["patches"])
        self.side = float(data.get("side", 0.0))
        self.auc = float(data.get("auc") or 0.0)  # 기준 티어에서 교차 검증한 AUC (0.5 = 동전 던지기)
        sh = data["shape"]
        self.shape_w = tuple(float(x) for x in sh["w"])
        self.ad, self.ap, self.ad_x, self.ap_x = (float(sh[k]) for k in ("ad", "ap", "ad_x", "ap_x"))
        self.cc_std, self.front_cap = float(sh["cc_std"]), float(sh["front_cap"])
        pad = (0.0,) * WIDTH
        self.table = {r: {int(c): (*map(float, v), *pad)[:WIDTH] for c, v in data["champions"][r].items()} for r in ROLES}
        self.mean = {r: (0.0, *map(float, data["mean"][r]), *pad)[:WIDTH] for r in ROLES}  # [강함, 마법, 피해, CC, 앞라인]
        self.any = {int(c): (0.0, *map(float, v), *pad)[:WIDTH] for c, v in (data.get("any") or {}).items()}
        self.picks = {r: [int(c) for c in data["candidates"][r]] for r in ROLES}
        self.lane = {(int(i), int(a), int(b)): (float(w), int(n)) for i, a, b, w, n in data.get("lane") or ()}
        self.ally = {(int(i), int(a), int(j), int(b)): (float(w), int(n)) for i, a, j, b, w, n in data.get("ally") or ()}
        self.cross = {(int(i), int(a), int(j), int(b)): float(w) for i, a, j, b, w in data.get("cross") or ()}
        self._fills: dict[frozenset, list[tuple]] = {}

    def candidates(self, role: str) -> list[int]:
        """추천 후보로 쓸 챔피언. 파일을 만들 때 표본이 충분한 것만 강한 순으로 적어 둔다."""
        return list(self.picks.get(role, ()))

    def sample(self, role: str, champ: int) -> int:
        """기준 티어에서 그 포지션으로 나온 판수."""
        row = self.table.get(role, {}).get(champ)
        return int(row[EM_N]) if row else 0

    def _row(self, role: str, champ: int) -> tuple:
        """이 포지션에서 못 본 챔피언: 포지션을 가리지 않은 값 -> 그것도 없으면 효과 0 에 포지션 평균 성격."""
        return self.table[role].get(champ) or self.any.get(champ) or (0.0, 0.0, *self.mean[role][AP:])

    def _lane(self, i: int, a: int, b: int) -> float:
        return self.lane.get((i, a, b), _NONE)[0] if a < b else -self.lane.get((i, b, a), _NONE)[0]

    def _ally(self, i: int, a: int, j: int, b: int) -> float:
        return self.ally.get((i, a, j, b) if i < j else (j, b, i, a), _NONE)[0]

    def _cross(self, i: int, a: int, j: int, b: int) -> float:
        return self.cross.get((i, a, j, b), 0.0) if (i, a) < (j, b) else -self.cross.get((j, b, i, a), 0.0)

    def pair_games(self, kind: str, i: int, a: int, j: int, b: int) -> int:
        """그 쌍이 계수를 배운 자료에 나온 판수 (근거 표시용). 상성(cross)은 세어 두지 않는다."""
        if kind == "lane":
            return self.lane.get((i, min(a, b), max(a, b)), _NONE)[1]
        return self.ally.get((i, a, j, b) if i < j else (j, b, i, a), _NONE)[1] if kind == "ally" else 0

    def _fill(self, missing: frozenset) -> list[tuple]:
        """빈 자리를 채운 표본들의 (마법 피해, 피해 비중, 군중 제어, 앞라인) 합. samples 가 0 이면 포지션 평균 하나."""
        if missing not in self._fills:
            if not self.samples:
                sums = [tuple(map(sum, zip(*(self._traits(self.mean[r]) for r in missing)))) if missing else (0.0,) * 4]
            else:
                rnd = random.Random(0)  # 같은 밴픽이면 항상 같은 숫자가 나오게
                sums = [(0.0,) * 4] * (self.samples if missing else 1)
                for role in sorted(missing):
                    rows = list(self.table[role].values())
                    picked = rnd.choices(rows, weights=[v[N] for v in rows], k=len(sums))
                    sums = [tuple(map(add, s, self._traits(v))) for s, v in zip(sums, picked)]
            self._fills[missing] = sums
        return self._fills[missing]

    @staticmethod
    def _traits(v: tuple) -> tuple:
        return v[AP] * v[DMG], v[DMG], v[CC], v[TANK]

    def _shape(self, team: dict[str, int]) -> float:
        known = (0.0,) * 4
        for role, champ in team.items():
            known = tuple(map(add, known, self._traits(self._row(role, champ))))
        fills, w, total = self._fill(frozenset(r for r in ROLES if r not in team)), self.shape_w, 0.0
        for fill in fills:
            magic, dmg, cc, front = map(add, known, fill)
            share = magic / max(dmg, 1e-6)
            total += (w[0] * max(0.0, self.ad - share) * 10 + w[1] * max(0.0, share - self.ap) * 10
                      + w[2] * (share < self.ad_x) + w[3] * (share > self.ap_x)
                      + w[4] * cc / self.cc_std + w[5] * min(front, self.front_cap))
        return total / len(fills)

    def team_score(self, team: dict[str, int]) -> float:
        """한 팀만으로 정해지는 것: 챔피언 강함, 아군 궁합, 조합 규칙."""
        known = [(i, team[r]) for i, r in enumerate(ROLES) if r in team]
        score = sum(self.mean[r][STRENGTH] for r in ROLES if r not in team) + self._shape(team)
        for k, (i, a) in enumerate(known):
            score += self._row(ROLES[i], a)[STRENGTH] + sum(self._ally(i, a, j, b) for j, b in known[k + 1:])
        return score

    @staticmethod
    def _known(team: dict[str, int]) -> dict[str, int]:
        return {r: c for r, c in team.items() if c > 0 and r in ROLES}

    def logit(self, mine: dict[str, int], theirs: dict[str, int], side: int = 0) -> float:
        mine, theirs = self._known(mine), self._known(theirs)
        z = self.side * side + self.team_score(mine) - self.team_score(theirs)
        for i, r in enumerate(ROLES):
            if r not in mine:
                continue
            for j, q in enumerate(ROLES):
                if q in theirs:
                    z += self._lane(i, mine[r], theirs[q]) if i == j else self._cross(i, mine[r], j, theirs[q])
        return z

    def win_rate(self, mine: dict[str, int], theirs: dict[str, int], side: int = 0) -> float:
        """우리 팀이 이길 확률. side: 우리가 블루면 1, 레드면 -1, 모르면 0."""
        return 1 / (1 + math.exp(-self.logit(mine, theirs, side)))

    def explain(self, mine: dict[str, int], theirs: dict[str, int], role: str) -> list[tuple[str, int, float]]:
        """mine[role] 의 챔피언이 그 자리에 있어서 달라지는 로짓을 갈래별로: (갈래, 관련 챔피언 또는 0, 로짓).

        갈래: base 챔피언 자체(포지션 평균 대비) / shape 조합 규칙 / lane 맞상대 / ally 아군 궁합 /
        cross 다른 라인 상대와의 상성. 모두 더하면 그 자리를 비웠을 때와의 로짓 차이다.
        """
        mine, theirs = self._known(mine), self._known(theirs)
        if role not in mine:
            return []
        i, a = ROLES.index(role), mine[role]
        rest = {r: c for r, c in mine.items() if r != role}
        out = [("base", 0, self._row(role, a)[STRENGTH] - self.mean[role][STRENGTH]),
               ("shape", 0, self._shape(mine) - self._shape(rest))]
        for j, q in enumerate(ROLES):
            if q in theirs:
                out.append(("lane", theirs[q], self._lane(i, a, theirs[q])) if i == j
                           else ("cross", theirs[q], self._cross(i, a, j, theirs[q])))
            if q in rest:
                out.append(("ally", rest[q], self._ally(i, a, j, rest[q])))
        return [x for x in out if x[2]]
