"""다른 도구가 읽는 자료(index.json, 랭크)와 룬/아이템, 게임 중 아이템 읽기."""

import json
from collections import Counter
from datetime import datetime, timedelta

import pytest

from lolrec import fetcher as fm
from lolrec import watcher as wm
from lolrec.builds import NO_CHAMPION, PREPARING, BuildBook
from lolrec.config import Settings
from lolrec.draft import ChampionCatalog, Draft, Slot, parse_session
from lolrec.index_file import INDEX_FILE, write_index
from lolrec.items import DONE, PART, START, USED, ItemCatalog, item_type
from lolrec.live_game import ItemTracker, LiveGameWatcher, Purchase
from lolrec.ranks import Rank, read_rank
from lolrec.riot.api import RiotApiError
from lolrec.storage import Storage


@pytest.fixture
def st(tmp_path):
    s = Storage(tmp_path / "db.sqlite", tmp_path / "rec" / "data")
    yield s
    s.close()


# --------------------------------------------------------------------------- index.json

def test_index_lists_each_match_once(st, tmp_path):
    folder = tmp_path / "rec" / "g1"
    folder.mkdir(parents=True)
    (folder / "events.json").write_text("{}", encoding="utf-8")
    common = dict(match_id="KR_1", riot_id="나#KR1", queue_id=420)
    st.create_game(**common, started_at="2026-10-01T10:00:00", folder=str(folder), api_status="done")
    st.create_game(**common, session=2, started_at="2026-10-01T10:20:00", api_status="pending")
    st.create_game(match_id="KR_2", started_at="2026-10-02T10:00:00", api_status="failed")
    st.create_game(started_at="2026-10-03T10:00:00")  # 경기 번호를 모르는 녹화
    st.save_raw("KR_1", {"a": 1}, {"b": 2})
    st.save_rank("KR_1", "나#KR1", 420, Rank("EMERALD", "III", 42, 10, 9))
    write_index(st)
    data = json.loads((st.data_dir / INDEX_FILE).read_text(encoding="utf-8"))
    assert [g["match_id"] for g in data["games"]] == ["KR_2", "KR_1"]
    assert data["games"][1] == {
        "match_id": "KR_1", "account": "나#KR1", "queue_id": 420, "started_at": "2026-10-01T10:00:00", "ready": True,
        "match": "matches/KR_1.json", "timeline": "timelines/KR_1_timeline.json", "events": "../g1/events.json",
        "draft": None, "rank_after": {"tier": "EMERALD", "division": "III", "lp": 42}}
    assert not data["games"][0]["ready"] and data["games"][0]["match"] is None


def test_index_failure_does_not_raise(st):
    (st.data_dir / INDEX_FILE).mkdir(parents=True)  # 쓸 수 없는 자리
    write_index(st)


# --------------------------------------------------------------------------- 받을 수 없는 경기

@pytest.mark.parametrize("queue, age, status, calls", [
    (3140, 0, "missing", 0),   # 연습 모드는 요청하지 않는다
    (420, 3, "missing", 1),    # 오래된 경기가 없으면 앞으로도 없다
    (420, 0, "pending", 1),    # 방금 끝난 경기는 기다렸다 다시
])
def test_missing_games_are_not_requested_again(st, monkeypatch, queue, age, status, calls):
    asked = []

    class Api:
        platform = "KR"

        def match(self, mid):
            asked.append(mid)
            raise RiotApiError(404, "없음")

    f = fm.MatchFetcher(Settings(), st)
    monkeypatch.setattr(f, "api", lambda: Api())
    started = (datetime.now() - timedelta(days=age)).isoformat(timespec="seconds")
    gid = st.create_game(match_id="KR_1", queue_id=queue, started_at=started, api_status="pending")
    retry = f._fetch_game(gid, 0)
    assert st.get_game(gid).api_status == status and len(asked) == calls
    assert (retry is None) == (status == "missing")
    assert len(st.pending_api_games()) == (status != "missing")


# --------------------------------------------------------------------------- 랭크

def _stats(wins, losses, tier="EMERALD"):
    return {"queueMap": {"RANKED_SOLO_5x5": {"tier": tier, "division": "III", "leaguePoints": 21, "wins": wins,
                                             "losses": losses}}}


class Lcu:
    def __init__(self, stats, name="나"):
        self.stats, self.name = stats, name

    def get(self, _path):
        return self.stats.pop(0) if isinstance(self.stats, list) else self.stats

    def current_summoner(self):
        return {"gameName": self.name, "tagLine": "KR1"}


def test_read_rank():
    assert read_rank(Lcu(_stats(3, 2)), 420) == Rank("EMERALD", "III", 21, 3, 2)
    assert read_rank(Lcu(_stats(3, 2, "NONE")), 420).tier == ""  # 배치 중
    assert read_rank(Lcu(_stats(3, 2)), 450) is None and read_rank(Lcu(None), 420) is None
    assert read_rank(None, 420) is None


@pytest.mark.parametrize("after, name, saved", [
    ([_stats(3, 2), _stats(4, 2)], "나", True),   # 반영될 때까지 기다린다
    ([_stats(5, 2)], "나", False),                # 두 판이 늘었으면 이 경기의 랭크라고 할 수 없다
    ([_stats(4, 2)], "부캐", False),              # 다른 계정으로 로그인함
])
def test_rank_is_saved_once_the_game_counts(st, qapp, monkeypatch, after, name, saved):
    w = wm.GameWatcher(Settings(), st, None)
    w.RANK_POLL_SEC, w.RANK_WAIT_SEC = 0.0, 0.2
    lcu = Lcu(after, name)
    monkeypatch.setattr(lcu, "get", lambda _p: after.pop(0) if len(after) > 1 else after[0])
    monkeypatch.setattr(wm.LcuClient, "connect", classmethod(lambda cls: lcu))
    w._track_rank("KR_1", "나#KR1", 420, Rank("EMERALD", "III", 1, 3, 2))
    assert ("KR_1" in st.ranks()) == saved


# --------------------------------------------------------------------------- 룬/아이템 자료

def _draft(champ=51, position="bottom", enemies=(266,)):
    return Draft(mine=[Slot(champion=champ, position=position, is_me=True, locked=True)],
                 theirs=[Slot(champion=c, locked=True) for c in enemies])


def test_builds(tmp_path):
    path = tmp_path / "builds.json"
    book = BuildBook(path)
    book.refresh()
    b = book.build(_draft())
    assert b.popular_note == b.shift_note == PREPARING and not b.has_data
    assert book.build(_draft(champ=0)) is None

    row = {"games": 812, "runes": [{"perks": [8008, 9111], "share": 0.4}],
           "items": [{"start": [1055], "core": [6672, 3006], "share": 0.3}]}
    data = {"format": 1, "tier": "에메랄드", "patch": "16.24", "games": 9, "champions": {"51": {"BOTTOM": row}}}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert book.refresh()
    b = book.build(_draft())
    assert b.items[0].core == (6672, 3006) and b.source == "에메랄드 16.24, 812 games" and b.shift_note == PREPARING
    assert book.build(_draft(position="")).role == "BOTTOM"  # 포지션을 모르면 그 챔피언이 가장 많이 가는 곳
    assert book.build(_draft(champ=1)).popular_note == NO_CHAMPION

    data["model"] = {"51": {"BOTTOM": {"items": {"3036": {"base": 0.12, "enemy": {"266": 1.0}},
                                                 "3026": {"base": 0.2, "enemy": {"1": 1.0}}}}}}
    book.data = data
    shift, = book.build(_draft()).item_shifts  # 평소와 같은 것은 빼고
    assert shift.id == 3036 and shift.usual == 0.12 and 0.26 < shift.here < 0.28
    assert not book.build(_draft(enemies=())).item_shifts
    row36 = data["model"]["51"]["BOTTOM"]["items"]["3036"]
    row36["enemy_mean"] = 5.0  # 상대 다섯이면 5, 하나만 보이면 1 을 뺀다
    assert not book.build(_draft()).item_shifts
    del row36["enemy_mean"]

    data["champions"]["51"]["BOTTOM"]["runes"] = [{"perks": "x"}]
    assert not book.build(_draft()).has_data  # 잘못된 자료로 화면이 멈추지 않는다
    path.write_text("[]", encoding="utf-8")
    book._changed_at = None
    book.refresh()
    assert book.build(_draft()).popular_note == PREPARING


def advice_data(champ=51) -> dict:
    """정석과 견준 승률 자료: 원딜 한 챔피언. 상대 챔피언 41, 11, 21 은 물리 피해, 31 은 탱커."""
    def opt(id_, tag, n=500, share=0.3, **kw):
        return {"id": id_, "n": n, "share": share, "tag": tag, **kw}

    cell = {"games": 900,
            "rune": {"all": [opt(8008, "ref", share=0.8)]},
            "boots": {"all": [opt(3006, "ref"), opt(3047, "similar", gain=-0.2, lo=-1.0, hi=0.6)],
                      "vs_ad": [opt(3047, "lean", gain=0.9, lo=-0.2, hi=2.0), opt(3006, "ref")]},
            "first": {"all": [opt(6672, "ref"), opt(3031, "similar", gain=0.1, lo=-1.0, hi=1.2),
                              opt(3032, "worse", gain=-1.5, lo=-2.6, hi=-0.4)]},
            "second": {"6672": {"all": [opt(3085, "ref")], "vs_tanks": [opt(3036, "better", gain=1.4, lo=0.2, hi=2.6),
                                                                        opt(3085, "ref")]},
                       "3031": {"all": [opt(3094, "ref")]}},
            "pages": {"8008": [8008, 8009, 9103, 8017, 8321, 8313, 5005, 5008, 5011]}}
    ad = [1, 0, 0.0, 0.25, 1.0, [0.2, 0.2, 0.2, 0.2, 0.2]]
    ranged = [0, 0, 0.5, 0.2, 0.8, [0.2, 0.2, 0.2, 0.2, 0.2]]
    traits = {"41": [0, 0, 0.0, 0.25, 1.0, [0.0, 0.0, 0.0, 1.0, 0.0]], "11": ad, "21": ad, "42": ranged, "43": ranged,
              "31": [1, 1, 1.0, 0.15, 2.0, [0.5, 0.5, 0.0, 0.0, 0.0]], "32": [1, 1, 1.0, 0.15, 2.0, [0.5, 0.5, 0.0, 0.0, 0.0]]}
    return {"source": "Master+ 16.19-16.23", "games": 60000, "mean": [0.5, 0.2, 0.8], "traits": traits,
            "champions": {str(champ): {"BOTTOM": cell}}}


def test_build_choices_follow_the_enemy_team(tmp_path):
    from lolrec.builds import Choice, Option, situation

    book = BuildBook(None)
    book.data = {"format": 1, "champions": {}, "advice": advice_data()}
    b = book.build(_draft(enemies=()))
    by = {c.slot: c for c in b.choices if c.slot != "second"}
    assert b.has_data and b.popular_note == NO_CHAMPION and b.choice_source == "Master+ 16.19-16.23, 900 games"
    assert [o.id for o in by["boots"].options] == [3006, 3047] and by["boots"].context == ""
    assert by["rune"].options[0].tag == "ref" and b.rune_pages[8008][1] == 8009
    assert json.loads(json.dumps(b.as_dict()))["choices"][0]["options"][0]["id"] == 8008  # 선택 기록에 그대로 남는다
    assert {3006, 3047, 6672, 3085, 3094} <= b.item_ids() and 8008 in b.perk_ids() and 8008 not in b.item_ids()
    # 둘째 아이템은 첫 아이템 하나에 딸린 것만: 게임 전에는 목록 맨 위, 게임 중에는 내가 산 것. 룬/시작은 게임 중에 뺀다
    assert [(c.slot, c.after) for c in b.shown_choices()] == [("rune", 0), ("boots", 0), ("first", 0), ("second", 6672)]
    assert [(c.slot, c.after) for c in b.shown_choices([3031])] == [("boots", 0), ("first", 0), ("second", 3031)]
    assert [(c.slot, c.after) for c in b.shown_choices([1055])][-1] == ("second", 6672)  # 아직 첫 아이템 전
    assert b.shown_choices([1055, 3031, 6672])[-1].after == 3031 and b.shown_choices([6672, 3031])[-1].after == 6672  # 먼저 산 것

    assert book.build(_draft(enemies=(41,))).choices[1].context == ""  # 상대가 둘은 보여야 조합에 맞춘다
    assert book.build(_draft(enemies=(41, 11))).choices[1].context == "vs_ad"
    b = book.build(_draft(enemies=(41, 11, 21)))
    boots = next(c for c in b.choices if c.slot == "boots")
    assert boots.context == "vs_ad" and [(o.id, o.tag, o.gain) for o in boots.options] == [(3047, "lean", 0.9), (3006, "ref", 0.0)]
    second = book.build(_draft(enemies=(31, 32))).shown_choices()[-1]
    assert second.context == "vs_tanks" and second.options[0].id == 3036  # 탱커 수는 보이는 것만으로도
    assert situation(advice_data(), "BOTTOM", [41]) == {"vs_laner_ranged"} and situation(advice_data(), "TOP", [41]) == set()
    assert "vs_ap_cc" in situation(advice_data(), "BOTTOM", [31, 32, 41, 11])  # 군중 제어 합 6.8
    assert "vs_frontline" in situation(advice_data(), "TOP", [11, 21])  # 둘 다 근접이면 둘만 보여도
    assert "vs_ranged" not in situation(advice_data(), "TOP", [41, 42]) and "vs_ranged" in situation(advice_data(), "TOP", [41, 42, 43])
    heavy = advice_data()  # 물리 위주이면서 군중 제어가 많은 상대: 물리용 목록이 없으면 군중 제어용 목록을 쓴다
    heavy["traits"].update({str(i): [1, 0, 0.0, 0.2, 2.5, [0.2] * 5] for i in (61, 62, 63)})
    assert {"vs_ad", "vs_ap_cc"} <= situation(heavy, "BOTTOM", [61, 62, 63])
    boots = heavy["champions"]["51"]["BOTTOM"]["boots"]
    boots["vs_ap_cc"] = [{"id": 3111, "n": 400, "share": 0.2, "tag": "lean", "gain": 0.7, "lo": -0.3, "hi": 1.7}, boots["all"][0]]
    book.data["advice"] = heavy
    assert next(c for c in book.build(_draft(enemies=(61, 62, 63))).choices if c.slot == "boots").context == "vs_ad"
    del boots["vs_ad"]
    assert next(c for c in book.build(_draft(enemies=(61, 62, 63))).choices if c.slot == "boots").options[0].id == 3111
    book.data["advice"] = advice_data()

    assert book.build(_draft(position="")).choices and not book.build(_draft(position="top")).choices
    # 인기 자료가 다른 포지션 것뿐이어도 승률 자료는 내 포지션 것만 쓴다 (없으면 내지 않는다)
    book.data["champions"] = {"51": {"JUNGLE": {"games": 9, "runes": [{"perks": [], "share": 0.4}], "items": []}}}
    b = book.build(_draft())
    assert b.role == "JUNGLE" and b.runes == [] and [c.slot for c in b.choices][:2] == ["rune", "boots"]
    assert book.build(_draft(position="top")).choices == [] and book.build(_draft(position="jungle")).choices == []
    book.data["champions"] = {}

    opts = [Option(i, 500, 0.3, t) for i, t in ((1, "better"), (2, "lean"), (3, "ref"), (4, "similar"))]
    assert [o.id for o in Choice("first", tuple(opts)).shown()] == [1, 3]  # 맨 위의 것과 정석
    assert [o.id for o in Choice("first", tuple(opts[2:])).shown()] == [3, 4]

    book.data["advice"]["champions"]["51"]["BOTTOM"]["first"] = {"all": [{"id": "x"}]}
    assert book.build(_draft()).choices == []  # 잘못된 자료는 통째로 버린다
    book.data["advice"]["champions"]["51"]["BOTTOM"]["first"] = {"all": [{"id": float("inf"), "n": 1, "share": 1, "tag": "ref"}]}
    assert book.build(_draft()).choices == []
    book.data["advice"] = "x"
    assert book.build(_draft()).choices == []


def test_build_cards_fit_with_choices(qapp, tmp_path):
    from lolrec.live_game import LiveGame
    from lolrec.ui.build_cards import BuildPanel, signed

    row = {"games": 812, "runes": [{"perks": [8008, 9111], "share": 0.4}],
           "items": [{"start": [1055], "core": [6672, 3006], "share": 0.3}] * 3}
    shifts = {str(i): {"base": 0.1, "enemy": {"41": 1.0 + i / 10000}} for i in (3036, 3026, 3033, 3072)}
    book = BuildBook(None)
    book.data = {"format": 1, "champions": {"51": {"BOTTOM": row}}, "advice": advice_data(),
                 "model": {"51": {"BOTTOM": {"items": shifts}}}}
    build = book.build(_draft(enemies=(41, 11, 21)))
    assert len(build.item_shifts) == 4 and build.choices
    panel = BuildPanel(ChampionCatalog(tmp_path / "c"), ItemCatalog(tmp_path / "i"))
    panel.resize(344, 720)
    panel.reset(build)
    seen = []
    paint = panel._paint_shift
    panel._paint_shift = lambda p, r, kind, s, u, owned: (seen.append((s.id, r.bottom())), paint(p, r, kind, s, u, owned))
    panel.set_game(LiveGame(items=[1055], purchases=[Purchase(1055, 5.0)]))
    assert not panel.grab().isNull()
    assert [i for i, _ in seen] == [3072] and seen[0][1] < 720 - 100  # 남는 자리만큼(한 줄), 가장 많이 늘어난 것부터
    seen.clear()
    panel.set_build(book.build(_draft(champ=1)))  # 승률 자료가 없는 챔피언은 예전 그대로
    panel.grab()
    assert seen == [] and signed(-0.04) == "+0.0" and signed(-1.25) in ("-1.2", "-1.3")


def test_item_types():
    assert item_type({"from": [1], "to": []}) == DONE
    assert item_type({"from": [1001], "to": [3172], "categories": ["Boots"]}) == DONE
    assert item_type({"from": [1], "to": [2]}) == PART and item_type({"from": [], "to": [2]}) == PART
    assert item_type({"from": [], "to": []}) == START
    assert item_type({"categories": ["Trinket"]}) == USED


# --------------------------------------------------------------------------- 게임 중

def test_item_tracker_keeps_purchase_order():
    t = ItemTracker()
    t.update(Counter({1055: 1, 2003: 2}), 10.0)
    assert t.update(Counter({1055: 1, 2003: 1}), 100.0) == ([], [2003])  # 물약을 마심
    assert t.update(Counter({1055: 1, 6672: 1}), 600.0) == ([6672], [2003])
    assert [p.item for p in t.purchases] == [1055, 2003, 2003, 6672] and t.purchases[-1] == Purchase(6672, 600.0)
    late = ItemTracker()
    late.update(Counter({3031: 1}), 900.0)  # 게임 도중에 앱을 켬
    assert late.purchases == [Purchase(3031, None)]


def test_live_game_reads_my_items_only(qapp, tmp_path, monkeypatch):
    cat = ChampionCatalog(tmp_path / "c")
    cat.aliases, cat.names = {51: "Caitlyn", 9: "FiddleSticks"}, {51: "케이틀린", 9: "피들스틱"}
    monkeypatch.setattr("lolrec.live_game.LcuClient.connect", classmethod(lambda cls: None))

    class Live:
        stats, items = {"gameTime": 5.0}, [{"itemID": 1055, "count": 1}]

        def game_stats(self): return self.stats
        def active_player_name(self): return "나#KR1"
        def active_runes(self): return [8008]

        def player_list(self):
            return [{"riotId": "나#KR1", "team": "ORDER", "position": "BOTTOM", "items": self.items,
                     "rawChampionName": "game_character_displayname_Caitlyn"},
                    {"riotId": "적#KR1", "team": "CHAOS", "position": "", "items": [{"itemID": 3031}],
                     "rawChampionName": "game_character_displayname_Fiddlesticks"}]

    live = Live()
    w = LiveGameWatcher(cat, ItemCatalog(tmp_path / "i"), live)
    games, changes, ended = [], [], []
    w.updated.connect(games.append)
    w.items_changed.connect(changes.append)
    w.ended.connect(lambda: ended.append(1))
    w._tick()
    w._tick()
    g, = games  # 바뀐 것이 없으면 다시 알리지 않는다
    assert (g.champion, g.position, g.items, g.runes) == (51, "bottom", [1055], [8008])
    assert [s.champion for s in g.theirs] == [9] and g.mine[0].is_me
    live.items = [*live.items, {"itemID": 3006, "count": 1}]
    live.stats = {"gameTime": 300.0}
    w._tick()
    assert changes[-1] == {"time": 300.0, "added": [3006], "removed": [], "items": [1055, 3006]}
    live.stats = None
    w._tick()
    assert not ended  # 잠깐 끊긴 것일 수 있다
    w._seen_at -= 60
    w._tick()
    assert ended == [1]


def test_parse_session_records_who_banned():
    d = parse_session({"localPlayerCellId": 0, "myTeam": [{"cellId": 0}, {"cellId": 1}], "theirTeam": [{"cellId": 5}],
                       "actions": [[{"actorCellId": 0, "type": "ban", "championId": 51, "completed": True},
                                    {"actorCellId": 5, "type": "ban", "championId": 22, "completed": False}]]})
    assert d.me.ban == 51 and d.theirs[0].ban == 0  # 상대 밴은 공개되기 전에는 남기지 않는다


def test_item_panel_shows_parts_only_while_playing(qapp, tmp_path):
    from lolrec.live_game import LiveGame
    from lolrec.ui.build_cards import BuildPanel

    items = ItemCatalog(tmp_path / "i")
    items.info["item"] = {i: {"name": str(i), "icon": "", "type": t} for i, t in
                          ((1, START), (2, PART), (3, PART), (4, DONE), (5, USED))}
    panel = BuildPanel(ChampionCatalog(tmp_path / "c"), items)
    panel.set_game(LiveGame(items=[1, 3, 4, 5], purchases=[Purchase(i, float(i)) for i in (1, 2, 5, 4, 3)]))
    assert [x.item for x in panel.bought()] == [1, 4, 3]  # 2 는 완성품에 들어가 없어졌다
    panel.set_ended()
    assert [x.item for x in panel.bought()] == [1, 4]
