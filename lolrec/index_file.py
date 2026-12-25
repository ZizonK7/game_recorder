"""다른 도구가 읽는 경기 목록 (data/index.json). 원본은 복사하지 않고 위치만 적는다. 형식은 docs/game-data.md."""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

from .draft import DRAFT_FILE
from .storage import GameRow, Storage

log = logging.getLogger(__name__)

INDEX_FILE = "index.json"
FORMAT = 1
_lock = threading.Lock()


def build_index(storage: Storage) -> list[dict]:
    """경기마다 한 줄 (최근 것부터). 나눠 녹화한 경기도 한 줄로 합친다."""
    base = storage.data_dir

    def where(path: Path | None) -> str | None:
        if path is None or not path.exists():
            return None
        try:
            return os.path.relpath(path, base).replace("\\", "/")
        except ValueError:  # 다른 드라이브
            return path.as_posix()

    groups: dict[str, list[GameRow]] = {}
    for g in storage.list_games():
        if g.match_id:
            groups.setdefault(g.match_id, []).append(g)
    ranks = storage.ranks()
    out = []
    for match_id, rows in groups.items():
        rows.sort(key=lambda g: g.session)
        first = rows[0]
        folders = [Path(g.folder) for g in rows if g.folder]

        def recorded(name: str) -> str | None:
            return next((p for f in folders if (p := where(f / name))), None)

        match = where(storage.raw_file("matches", f"{match_id}.json"))
        timeline = where(storage.raw_file("timelines", f"{match_id}_timeline.json"))
        rank = ranks.get(match_id)
        out.append({
            "match_id": match_id, "account": first.riot_id or None, "queue_id": first.queue_id,
            "started_at": first.started_at,
            "ready": any(g.api_status == "done" for g in rows) and bool(match and timeline),
            "match": match, "timeline": timeline, "events": recorded("events.json"), "draft": recorded(DRAFT_FILE),
            "rank_after": {"tier": rank["tier"], "division": rank["division"] or None, "lp": rank["lp"]}
            if rank and rank["tier"] else None,
        })
    return out


def write_index(storage: Storage) -> None:
    """목록을 새로 쓴다. 실패해도 앱은 계속 동작하고, 다음에 경기가 바뀔 때 다시 쓴다."""
    try:
        with _lock:
            data = {"format": FORMAT, "games": build_index(storage)}
            rows = ",\n".join(json.dumps(g, ensure_ascii=False) for g in data["games"])
            text = f'{{"format": {FORMAT}, "games": [\n{rows}\n]}}\n'
            path = storage.data_dir / INDEX_FILE
            if path.exists() and path.read_text(encoding="utf-8") == text:
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
    except Exception:
        log.warning("경기 목록(index.json) 저장 실패", exc_info=True)
