"""밴픽 후보(내 선호 / 승률 모델) 테스트."""

import json
import struct

import pytest

from lolrec.advisor import Advisor, Record, team_shape, to_record
from lolrec.draft import MINE, ChampionCatalog, Draft, Slot
from lolrec.draft_model import ROLES, DraftModel
from lolrec.storage import Storage
from lolrec.ui.draft_view import DraftView

from .fakes import ME, make_match


def model_data(**over) -> dict:
    """작은 모델: 포지션마다 챔피언 2명 (id = 포지션 번호 * 10 + 1, 2). [판수, 효과, 마법 비율, 피해 비중, CC, 탱커]"""
    champs = {r: {str(i * 10 + 1): [1000, 0.1, 0.0, 0.2, 1.0, 1], str(i * 10 + 2): [1000, -0.1, 1.0, 0.2, 1.0, 1]}
              for i, r in enumerate(ROLES, 1)}
    champs["BOTTOM"]["43"] = [50, 0.9, 0.0, 0.2, 1.0, 1]  # 판수가 적은 챔피언
    return {"games": 5000, "tier": "플래티넘", "patches": "16.1~16.24", "low_cc": 2.0, "ad_heavy": 0.3,
            "ap_heavy": 0.65, "defects": {"no_tank": 0.0, "low_cc": 0.0, "ad_heavy": -0.5, "ap_heavy": -0.5},
            "champions": champs, **over}


def _advisor(records, model=False) -> Advisor:
    a = Advisor(None)
    a.records = records
    a.model = DraftModel(model_data()) if model else None
    return a


def _games(champ, wins, losses, position="BOTTOM", enemy=90, ally=80, start=1):
    return [Record(start + i, champ, position, i < wins, (champ, ally), (enemy, 91)) for i in range(wins + losses)]


def _draft(me=0, locked=False, enemies=(), allies=(), bans=(), position="bottom", game_id=0, pickable=()) -> Draft:
    return Draft(game_id=game_id, my_bans=list(bans), pickable=list(pickable),
                 mine=[Slot(3, position, me, locked, "" if locked else "pick", True),
                       *[Slot(i, "", c, True) for i, c in enumerate(allies)]],
                 theirs=[Slot(5 + i, "", c, True) for i, c in enumerate(enemies)])


def test_favorites_are_most_played_with_plain_record():
    a = _advisor(_games(1, 3, 1) + _games(2, 5, 5, start=100) + _games(3, 0, 2, start=200) + _games(4, 9, 9, "TOP"))
    advice = a.advise(_draft())
    assert [(s.champion, s.record.wins, s.record.games) for s in advice.favorites] == [(2, 5, 10), (1, 3, 4), (3, 0, 2)]
    assert advice.model_picks == [] and advice.favorites[0].model is None  # 모델 파일이 없으면 내 기록만


def test_taken_banned_and_unowned_champions_are_not_suggested():
    a = _advisor(_games(41, 5, 5) + _games(42, 5, 5, start=100) + _games(3, 5, 5, start=200), model=True)
    advice = a.advise(_draft(enemies=[41], bans=[3, -1]))
    assert [s.champion for s in advice.favorites] == [42] and [s.champion for s in advice.model_picks] == [42]
    advice = a.advise(_draft(pickable=[3, 41]))
    assert {s.champion for s in advice.favorites} == {3, 41} and [s.champion for s in advice.model_picks] == [41]


def test_model_lane_ranks_by_prediction_and_reacts_to_team():
    a = _advisor([], model=True)
    picks = a.advise(_draft()).model_picks
    assert [s.champion for s in picks] == [41, 42]  # 효과가 큰 순, 판수가 적은 43 은 없음
    # 나머지 넷이 전부 물리 피해면 마법 피해 챔피언이 쏠림을 풀지는 못해도(20%) 상대적으로 달라진다
    m = DraftModel(model_data(ad_heavy=0.1))
    ad = {"TOP": 11, "JUNGLE": 21, "MIDDLE": 31, "UTILITY": 51}
    assert m.win_rate({**ad, "BOTTOM": 42}, {}) > m.win_rate({**ad, "BOTTOM": 41}, {})
    a.model = m
    allies = _draft(allies=[11, 21, 31, 51])
    for s, pos in zip(allies.mine[1:], ("top", "jungle", "middle", "utility")):
        s.position = pos
    assert a.advise(allies).model_picks[0].champion == 42


def test_model_math_is_symmetric_and_repeatable():
    m = DraftModel(model_data())
    a = dict(zip(ROLES, (11, 22, 31, 42, 51)))
    b = dict(zip(ROLES, (12, 21, 32, 41, 52)))
    assert m.win_rate(a, a) == 0.5
    assert abs(m.win_rate(a, b) + m.win_rate(b, a) - 1) < 1e-12
    assert m.win_rate(a, b) == pytest.approx(1 / (1 + 2.718281828 ** -0.2))  # 효과 합 0.1 대 -0.1, 쏠림 없음
    assert m.win_rate({"TOP": 11}, {}) == DraftModel(model_data()).win_rate({"TOP": 11}, {})
    assert 0.4 < m.win_rate({"TOP": 999}, {}) < 0.6  # 모르는 챔피언


def test_two_marksmen_and_off_role_picks_cost_the_team():
    """행 뒤에 [제 포지션 아님, 원딜 챔피언] 이 붙은 새 계수 파일. 없는 파일(옛 형식)에서는 규칙이 꺼진다."""
    data = model_data(defects={"two_marksmen": -0.2, "off_role": -0.3})
    data["champions"]["BOTTOM"]["41"] += [0, 1]
    data["champions"]["TOP"]["12"] += [0, 1]
    data["champions"]["TOP"]["13"] = [40, -0.1, 1.0, 0.2, 1.0, 1, 1, 0]
    m = DraftModel(data)
    team = {"JUNGLE": 21, "MIDDLE": 31, "UTILITY": 51}
    base = m.team_score({**team, "TOP": 12, "BOTTOM": 42})
    assert m.team_score({**team, "TOP": 12, "BOTTOM": 41}) == pytest.approx(base + 0.2 - 0.2)  # 효과 차이 0.2, 원딜 둘 -0.2
    assert m.team_score({**team, "TOP": 13, "BOTTOM": 42}) == pytest.approx(base - 0.3)
    unseen = m.team_score({**team, "TOP": 41, "BOTTOM": 42})  # 탑에서 한 번도 안 나온 원딜 챔피언
    assert unseen == pytest.approx(base + 0.1 - 0.3)
    old = DraftModel(model_data())
    assert old.defects["two_marksmen"] == old.defects["off_role"] == 0


def test_enemy_positions_are_guessed_from_usage():
    m = DraftModel(model_data())
    assert m.assign([51, 11, 31]) == {"UTILITY": 51, "TOP": 11, "MIDDLE": 31}
    assert m.assign([11], {"TOP": 12})["TOP"] == 12
    assert m.assign([]) == {}


def test_broken_or_missing_model_file_is_ignored(tmp_path):
    st = Storage(tmp_path / "db.sqlite", tmp_path / "data")
    path = tmp_path / "draft_model.json"
    a = Advisor(st, path)
    assert not a.refresh() and a.model is None
    path.write_text("{잘린", encoding="utf-8")
    a.refresh()
    assert a.model is None
    path.write_text(json.dumps(model_data()), encoding="utf-8")
    import os
    os.utime(path, (1, 1))
    assert a.refresh() and a.model.games == 5000  # 앱을 켜 둔 채 파일을 바꿔도 다음 밴픽부터 쓴다
    assert not a.refresh()


def test_past_game_does_not_use_its_own_result():
    a = _advisor(_games(1, 1, 0) + _games(2, 3, 3, start=100))
    assert a.advise(_draft(1, locked=True, game_id=1)).current.record.games == 0
    advice = a.advise(_draft(1, locked=True))
    assert advice.current.record.games == 1 and advice.favorites == []  # 확정 뒤에는 후보를 내지 않는다


def test_no_advice_without_data_or_position():
    assert _advisor([]).advise(_draft()) is None
    assert _advisor(_games(1, 3, 3), model=True).advise(_draft(position="")) is None  # 칼바람 등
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


@pytest.mark.parametrize("model", [True, False])
@pytest.mark.parametrize("live", [True, False])
def test_view_shows_advice(qapp, tmp_path, live, model):
    cat = ChampionCatalog(tmp_path)
    cat._traits = {c: {"damage": "physical", "durability": 1, "control": 1} for c in (80, 81, 82)}
    cat._traits[1] = {"damage": "magic", "durability": 1, "control": 1}
    v = DraftView(cat, _advisor(_games(1, 5, 5) + _games(2, 5, 5, start=100), model))
    v.resize(1000, 600)
    for d in (_draft(), _draft(9, enemies=[90], allies=[80, 81, 82]), _draft(1, True, [90], [80])):
        v.set_draft(d, live)
        assert v.advice is not None and not v.grab().isNull()
    v.set_draft(_draft(allies=[80, 81, 82]), live)
    assert v._fit(1) == "+ AP" and v._fit(2) == ""
    text = v.text()  # 후보는 진행 중일 때만, 모델 설명은 모델 숫자가 있을 때만 붙는다
    assert ("내가 자주 하는 챔피언 (원딜)" in text) == live and ("내 전적 5승 5패 (50%)" in text) == live
    assert ("승률 모델이 높게 보는 챔피언" in text) == (live and model)
    assert v.draft.mine and MINE in v.draft.acting


def test_splash_and_bar_show_the_same_champion(qapp, tmp_path, monkeypatch):
    """상대가 고르는 중이어도 내가 띄운 챔피언이 있으면 그림도 띠도 내 챔피언."""
    v = DraftView(ChampionCatalog(tmp_path), _advisor(_games(1, 5, 5), True))
    v.resize(1340, 760)
    drawn = []
    monkeypatch.setattr(v, "_draw_cover", lambda p, r, kind, champ, top=0.5: drawn.append((kind, champ)) or True)
    d = _draft(1, enemies=[90])
    d.me.active, d.theirs[0].active, d.theirs[0].locked = "", "pick", False
    v.set_draft(d, True)
    v.grab()
    assert v.focus()[1].champion == 90 and {c for k, c in drawn if k == "splash"} == {1}


@pytest.mark.parametrize("size", [(480, 300), (760, 430), (1000, 600), (1900, 800), (700, 1000)])
def test_view_fits_any_window(qapp, tmp_path, size):
    cat = ChampionCatalog(tmp_path)
    cat._traits = {c: {"damage": "physical", "durability": 1, "control": 1} for c in (80, 81, 82, 90)}
    v = DraftView(cat, _advisor(_games(1, 5, 5) + _games(2, 5, 5, start=100), True))
    v.resize(*size)
    v.set_draft(_draft(1, enemies=[90], allies=[80, 81, 82]), True)
    assert not v.grab().isNull()


def test_ico_contains_every_size(qapp, tmp_path):
    from lolrec.ui.icon import SIZES, make_icon, write_ico

    write_ico(tmp_path / "a.ico")
    data = (tmp_path / "a.ico").read_bytes()
    assert struct.unpack("<HHH", data[:6]) == (0, 1, len(SIZES))
    for i in range(len(SIZES)):
        size, offset = struct.unpack("<II", data[6 + 16 * i + 8:6 + 16 * i + 16])
        assert data[offset:offset + 4] == b"\x89PNG" and offset + size <= len(data)
    assert not make_icon(True).isNull()
