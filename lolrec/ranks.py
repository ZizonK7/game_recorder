"""랭크와 LP 를 롤 클라이언트에서 읽는다 (Riot API 요청 한도를 쓰지 않는다)."""

from __future__ import annotations

from dataclasses import dataclass

from .riot.local import LcuClient

QUEUES = {420: "RANKED_SOLO_5x5", 440: "RANKED_FLEX_SR"}


@dataclass(frozen=True)
class Rank:
    tier: str      # EMERALD ... (배치 중이거나 없으면 "")
    division: str  # I ~ IV (마스터 이상은 "")
    lp: int
    wins: int
    losses: int

    @property
    def games(self) -> int:
        return self.wins + self.losses


def read_rank(lcu: LcuClient | None, queue_id: int | None) -> Rank | None:
    """지금 로그인한 계정의 랭크. 랭크 게임이 아니거나 읽지 못하면 None."""
    if lcu is None or queue_id not in QUEUES:
        return None
    stats = lcu.get("/lol-ranked/v1/current-ranked-stats")
    row = (stats.get("queueMap") or {}).get(QUEUES[queue_id]) if isinstance(stats, dict) else None
    if not isinstance(row, dict):
        return None

    def text(key: str) -> str:
        value = str(row.get(key) or "")
        return "" if value in ("NONE", "NA") else value

    try:
        return Rank(text("tier"), text("division"), int(row.get("leaguePoints") or 0), int(row["wins"]),
                    int(row["losses"]))
    except (KeyError, TypeError, ValueError):
        return None
