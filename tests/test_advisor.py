"""밴픽 후보/예상 승률 테스트."""

import struct

import pytest

from lolrec.advisor import MAX_P, MIN_P, Advisor, Record, team_shape, to_record
from lolrec.draft import MINE, ChampionCatalog, Draft, Slot
from lolrec.storage import Storage
from lolrec.ui.draft_view import DraftView

from .fakes import ME, make_match


def _advisor(records) -> Advisor:
    a = Advisor(None)
    a.records = records
    return a


def _games(champ, wins, losses, position="BOTTOM", enemy=90, ally=80, start=1):
    return [Record(start + i, champ, position, i < wins, (champ, ally), (enemy, 91)) for i in range(wins + losses)]


def _draft(me=0, locked=False, enemies=(), allies=(), bans=(), position="bottom", game_id=0) -> Draft:
    return Draft(game_id=game_id, my_bans=list(bans),
                 mine=[Slot(3, position, me, locked, "" if locked else "pick", True),
                       *[Slot(i, "", c, True) for i, c in enumerate(allies)]],
                 theirs=[Slot(5 + i, "", c, True) for i, c in enumerate(enemies)])


def test_better_record_ranks_higher_but_stays_modest():
    a = _advisor(_games(1, 9, 1) + _games(2, 5, 5, start=100) + _games(3, 1, 9, start=200))
    options = a.advise(_draft()).options
    assert [o.champion for o in options] == [1, 2, 3]
    assert 0.5 < options[0].win_rate < 0.62  # 10판 90% 라고 90% 로 예상하지 않는다
    assert (options[0].record.wins, options[0].record.games) == (9, 10)
    extreme = _advisor(_games(1, 500, 0)).advise(_draft(enemies=[90])).options[0]
    assert MIN_P <= extreme.win_rate <= MAX_P


def test_taken_and_banned_champions_are_not_suggested():
    a = _advisor(_games(1, 5, 5) + _games(2, 5, 5, start=100) + _games(3, 5, 5, start=200) + _games(4, 5, 5, "TOP"))
    got = a.advise(_draft(enemies=[1], bans=[2, -1])).options
    assert [o.champion for o in got] == [3]  # 4 는 다른 포지션


def test_matchup_moves_estimate_and_is_reported():
    a = _advisor(_games(1, 0, 8, enemy=70) + _games(1, 8, 0, enemy=71, start=100))
    bad = a.advise(_draft(1, enemies=[70])).current
    good = a.advise(_draft(1, enemies=[71])).current
    assert bad.win_rate < good.win_rate
    champ, record = bad.versus
    assert champ == 70 and (record.wins, record.games) == (0, 8)


def test_past_game_does_not_use_its_own_result():
    a = _advisor(_games(1, 1, 0) + _games(2, 3, 3, start=100))
    assert a.advise(_draft(1, locked=True, game_id=1)).current.record.games == 0
    advice = a.advise(_draft(1, locked=True))
    assert advice.current.record.games == 1 and advice.options == []  # 확정 뒤에는 후보를 내지 않는다


def test_no_advice_without_records_or_position():
    assert _advisor([]).advise(_draft()) is None
    assert _advisor(_games(1, 3, 3)).advise(_draft(position="")) is None  # 칼바람 등
    assert _advisor(_games(1, 3, 3)).advise(Draft()) is None


def _match(mid, **kw):
    m = make_match(mid, **kw)
    for i, p in enumerate(m["info"]["participants"]):
        p["championId"] = i + 1
    return m


def test_records_come_from_saved_matches_once(tmp_path, monkeypatch):
    st = Storage(tmp_path / "db.sqlite", tmp_path / "data")
    for n in (1, 2):
        st.save_raw(f"KR_{n}", _match(f"KR_{n}", win=n == 1), None)
        st.create_game(match_id=f"KR_{n}", puuid=ME, api_status="done")
    st.create_game(match_id="KR_3", api_status="done")  # 원본이 없는 경기
    a = Advisor(st)
    assert a.refresh() and len(a.records) == 2
    assert {r.game_id: r.win for r in a.records} == {1: True, 2: False}
    assert a.records[0].mine == (1, 2, 3, 4, 5) and a.pool("middle") == [1] and a.pool("top") == []
    assert not a.refresh()

    remake = _match("KR_4")
    remake["info"]["participants"][0]["gameEndedInEarlySurrender"] = True
    assert to_record(remake, ME) is None


def test_team_shape_counts_known_champions_only():
    traits = {1: {"damage": "magic", "durability": 3, "control": 3}, 2: {"damage": "physical", "durability": 1},
              3: {"damage": "mixed", "durability": 0, "control": 1}}.get
    s = team_shape([1, 2, 3, 4], traits)
    assert (s.known, s.magic, s.physical, s.tanks, s.control) == (3, 1.5, 1.5, 1, 1)


class _Lcu:
    def __init__(self): self.details = []
    def get_bytes(self, path): return b"img"

    def get(self, path):
        if "summary" in path:
            return []
        self.details.append(path)
        return {"tacticalInfo": {"damageType": "kMagic"}, "playstyleInfo": {"durability": 1, "crowdControl": 2}}


def test_catalog_fetches_candidates_in_small_batches(tmp_path):
    cat, lcu = ChampionCatalog(tmp_path), _Lcu()
    pool = list(range(1, 9))
    assert cat.ensure(lcu, set(), set(), pool) and len(lcu.details) == cat.EXTRA_PER_CALL
    assert cat.ensure(lcu, set(), set(), pool) and len(lcu.details) == 8
    assert not cat.ensure(lcu, set(), set(), pool) and len(lcu.details) == 8
    assert ChampionCatalog(tmp_path).traits(8) == {"damage": "magic", "durability": 1, "control": 2}


@pytest.mark.parametrize("live", [True, False])
def test_view_shows_advice(qapp, tmp_path, live):
    cat = ChampionCatalog(tmp_path)
    cat._traits = {c: {"damage": "physical", "durability": 1, "control": 1} for c in (80, 81, 82)}
    cat._traits[1] = {"damage": "magic", "durability": 1, "control": 1}
    v = DraftView(cat, _advisor(_games(1, 5, 5) + _games(2, 5, 5, start=100)))
    v.resize(1000, 600)
    for d in (_draft(), _draft(9, enemies=[90], allies=[80, 81, 82]), _draft(1, True, [90], [80])):
        v.set_draft(d, live)
        assert v.advice is not None and not v.grab().isNull()
    v.set_draft(_draft(allies=[80, 81, 82]), live)
    assert v._fit(1) == "+ 마법 피해" and v._fit(2) == ""
    assert v.draft.mine and MINE in v.draft.acting


def test_ico_contains_every_size(qapp, tmp_path):
    from lolrec.ui.icon import SIZES, make_icon, write_ico

    write_ico(tmp_path / "a.ico")
    data = (tmp_path / "a.ico").read_bytes()
    assert struct.unpack("<HHH", data[:6]) == (0, 1, len(SIZES))
    for i in range(len(SIZES)):
        size, offset = struct.unpack("<II", data[6 + 16 * i + 8:6 + 16 * i + 16])
        assert data[offset:offset + 4] == b"\x89PNG" and offset + size <= len(data)
    assert not make_icon(True).isNull()
