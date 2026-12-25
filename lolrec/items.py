"""아이템과 룬의 이름, 그림. 롤 클라이언트에서 받아 PC 에 저장해 두고 다시 쓴다 (draft.ChampionCatalog 와 같은 방식)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from .draft import write_file
from .riot.local import LcuClient

log = logging.getLogger(__name__)

BASE = "/lol-game-data/assets/v1/"
ITEM, PERK = "item", "perk"
# 아이템 종류: 완성품 / 시작 아이템 / 재료 / 소모품과 장신구
DONE, START, PART, USED = "done", "start", "part", "used"


def item_type(raw: dict) -> str:
    tags = raw.get("categories") or []
    if "Consumable" in tags or "Trinket" in tags:
        return USED
    if raw.get("from"):
        return DONE if not raw.get("to") or "Boots" in tags else PART
    return PART if raw.get("to") else START


class ItemCatalog:
    def __init__(self, folder: Path):
        self.folder = folder
        self.info: dict[str, dict[int, dict]] = {ITEM: {}, PERK: {}}  # id -> {"name", "icon", "type"}
        self._failed: set[tuple[str, int]] = set()
        self._fresh = False
        try:
            raw = json.loads((folder / "items.json").read_text(encoding="utf-8"))
            self.info = {k: {int(i): dict(v) for i, v in raw[k].items()} for k in (ITEM, PERK)}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError, TypeError, KeyError):
            log.warning("아이템 자료를 읽지 못함", exc_info=True)

    def name(self, kind: str, id_: int) -> str:
        return self.info[kind].get(id_, {}).get("name") or f"#{id_}"

    def type(self, item: int) -> str:
        return self.info[ITEM].get(item, {}).get("type", PART)

    def path(self, kind: str, id_: int) -> Path:
        return self.folder / f"{kind}_{id_}.png"

    def missing(self, items: set[int], perks: set[int] = frozenset()) -> bool:
        return any((k, i) not in self._failed and not self.path(k, i).exists()
                   for k, ids in ((ITEM, items), (PERK, perks)) for i in ids)

    def ensure(self, lcu: LcuClient, items: set[int], perks: set[int] = frozenset()) -> bool:
        """없는 그림을 클라이언트에서 받는다. 새로 받은 것이 있으면 True."""
        if not self.missing(items, perks):
            return False
        got = self._load_info(lcu)
        for kind, ids in ((ITEM, items), (PERK, perks)):
            for i in ids:
                if (kind, i) in self._failed or self.path(kind, i).exists():
                    continue
                url = self.info[kind].get(i, {}).get("icon")
                data = lcu.get_bytes(url) if url else None
                if data and write_file(self.path(kind, i), data):
                    got = True
                else:
                    self._failed.add((kind, i))
        return got

    def _load_info(self, lcu: LcuClient) -> bool:
        """이름표는 앱을 켤 때마다 처음 한 번 다시 받는다 (패치로 바뀐다)."""
        if self._fresh:
            return False
        items, perks, styles = (lcu.get(BASE + f) for f in ("items.json", "perks.json", "perkstyles.json"))
        if not isinstance(items, list) or not isinstance(perks, list):
            return False
        styles = styles.get("styles") if isinstance(styles, dict) else styles
        try:
            info = {
                ITEM: {int(i["id"]): {"name": i["name"], "icon": i["iconPath"], "type": item_type(i)} for i in items},
                PERK: {int(i["id"]): {"name": i["name"], "icon": i["iconPath"]} for i in [*perks, *(styles or [])]},
            }
        except (KeyError, TypeError, ValueError):
            log.warning("아이템 자료의 형식이 예상과 다름", exc_info=True)
            return False
        self._fresh, self.info = True, info
        write_file(self.folder / "items.json", json.dumps(info, ensure_ascii=False).encode("utf-8"))
        return True
