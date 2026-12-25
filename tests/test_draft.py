"""밴픽 읽기/저장/표시 테스트. 실제 롤 클라이언트에는 접속하지 않는다."""

import pytest

from lolrec import draft as dr
from lolrec.draft import MINE, NO_BAN, THEIRS, ChampionCatalog, DraftWatcher, load_draft, parse_session, save_draft
from lolrec.ui.draft_view import DraftView

POS = ["top", "jungle", "middle", "bottom", "utility"]


def make_session(ban_done=True, picks=(), hover=None, me=2, **timer) -> dict:
    """솔로랭크 모양의 응답. picks: 순서대로 (cell, champion). hover: 고르는 중인 (cell, champion)."""
    bans = [{"id": c, "actorCellId": c, "type": "ban", "championId": 100 + c, "completed": ban_done or c == 0,
             "isInProgress": not ban_done and c != 0, "isAllyAction": c < 5} for c in range(10)]
    acts = [{"id": 20 + c, "actorCellId": c, "type": "pick", "championId": ch, "completed": True,
             "isInProgress": False} for c, ch in picks]
    if hover:
        acts.append({"id": 40, "actorCellId": hover[0], "type": "pick", "championId": hover[1], "completed": False,
                     "isInProgress": True})
    champs = dict(picks) | ({hover[0]: hover[1]} if hover else {})

    def player(c):
        return {"cellId": c, "championId": champs.get(c, 0), "championPickIntent": 55 if c in (me, 7) else 0,
                "assignedPosition": POS[c % 5] if c < 5 else "", "gameName": "숨겨진이름", "summonerId": 1}

    return {"gameId": 77, "localPlayerCellId": me, "myTeam": [player(c) for c in range(5)],
            "theirTeam": [player(c) for c in range(5, 10)],
            "actions": [bans, [{"type": "ten_bans_reveal", "completed": True, "actorCellId": -1}],
                        *[[a] for a in acts]],
            "timer": {"phase": "BAN_PICK", "adjustedTimeLeftInPhase": 20000, "totalTimeInPhase": 30000,
                      "internalNowInEpochMs": 1_000_000, **timer}}


def test_enemy_simultaneous_bans_stay_hidden_until_revealed():
    d = parse_session(make_session(ban_done=False), 1_000_000)
    assert d.my_bans == [100, 0, 0, 0, 0]
    assert d.their_bans == [0] * 5  # 응답에 챔피언이 들어 있어도 공개 전에는 보여주지 않는다
    assert d.acting == {MINE, THEIRS} and d.acting_type == "ban"
    assert [s["champion"] for s in d.steps] == [100]

    d = parse_session(make_session(), 1_000_000)
    assert d.their_bans == [105, 106, 107, 108, 109] and len(d.steps) == 10


def test_picks_order_hover_and_intent():
    d = parse_session(make_session(picks=[(0, 11), (5, 21), (6, 22)], hover=(1, 12)), 1_000_000)
    assert [(s.champion, s.locked, s.order) for s in d.mine[:3]] == [(11, True, 1), (12, False, 0), (55, False, 0)]
    assert [(s.champion, s.order) for s in d.theirs[:2]] == [(21, 2), (22, 3)]
    assert d.theirs[2].champion == 0  # 상대가 고르려는 챔피언은 공개되지 않은 정보
    assert d.me.position == "middle" and d.mine[1].active == "pick" and d.acting == {MINE}

    d = parse_session(make_session(picks=[(0, 11)], hover=(5, 21)), 1_000_000)
    assert d.theirs[0].champion == 0 and d.theirs[0].active == "pick" and d.acting == {THEIRS}


def test_trade_keeps_pick_order_of_champion():
    s = make_session(picks=[(0, 11), (1, 12)])
    s["myTeam"][0]["championId"], s["myTeam"][1]["championId"] = 12, 11
    d = parse_session(s, 1_000_000)
    assert [(x.champion, x.order) for x in d.mine[:2]] == [(12, 2), (11, 1)]


def test_timer_accounts_for_time_since_response():
    assert parse_session(make_session(), 1_005_000).time_left == 15
    assert parse_session(make_session(), 9_000_000).time_left == 20  # 시계가 맞지 않으면 응답 값을 그대로
    assert parse_session(make_session(isInfinite=True), 1_000_000).time_total == 0


def test_skipped_ban_and_modes_without_bans():
    s = make_session()
    s["actions"][0][1]["championId"] = -1
    assert parse_session(s, 0).my_bans[1] == NO_BAN
    aram = make_session()
    aram["actions"] = []
    aram["myTeam"][0]["championId"] = 99
    d = parse_session(aram, 0)
    assert d.my_bans == [] and d.mine[0].locked and d.steps == []
    assert parse_session({}, 0).mine == []


def test_save_and_load_never_contains_names(tmp_path):
    p = tmp_path / dr.DRAFT_FILE
    d = parse_session(make_session(picks=[(0, 11)], hover=(1, 12)), 1_000_000)
    save_draft(p, d)
    assert "숨겨진이름" not in p.read_text(encoding="utf-8")
    loaded = load_draft(p)
    assert loaded.steps == d.steps and loaded.my_bans == d.my_bans and not loaded.acting
    p.write_text('{"mine": [', encoding="utf-8")
    assert load_draft(p) is None and load_draft(tmp_path / "none.json") is None


class FakeLcu:
    def __init__(self):
        self.phase, self.session, self.calls = "ChampSelect", make_session(picks=[(0, 11)]), []

    def gameflow_phase(self): return self.phase

    def get(self, path):
        self.calls.append(path)
        if path.endswith("/session"):
            return self.session
        if path == ChampionCatalog.SUMMARY:
            return [{"id": -1, "name": "없음"}, {"id": 11, "name": "마스터 이", "alias": "MasterYi"}]
        return {"skins": [{"loadScreenPath": "/load.jpg", "splashPath": None}]}

    def get_bytes(self, path):
        self.calls.append(path)
        return b"img"


def _watcher(tmp_path, monkeypatch):
    lcu = FakeLcu()
    monkeypatch.setattr(dr.LcuClient, "connect", classmethod(lambda cls: lcu))
    w = DraftWatcher(ChampionCatalog(tmp_path / "champions"))
    log = []
    w.updated.connect(lambda d: log.append("update"))
    w.ended.connect(lambda started: log.append(started))
    return w, lcu, log


def test_watcher_keeps_draft_for_the_game_and_drops_it_on_dodge(qapp, tmp_path, monkeypatch):
    w, lcu, log = _watcher(tmp_path, monkeypatch)
    w._tick()
    lcu.phase = "GameStart"
    w._tick()
    lcu.phase = "InProgress"
    w._tick()
    assert log == ["update", True]
    assert w.draft_for(77) is w.last and w.draft_for(None) is w.last
    assert w.draft_for(78) is None  # 다른 게임
    lcu.phase = "ChampSelect"
    w._tick()
    lcu.phase = "Lobby"
    w._tick()
    assert log == ["update", True, "update", False] and w.draft_for(77) is None


def test_catalog_downloads_once_and_works_offline(qapp, tmp_path, monkeypatch):
    w, lcu, _ = _watcher(tmp_path, monkeypatch)
    w._tick()
    lcu.calls.clear()
    w._tick()
    assert lcu.calls == ["/lol-champ-select/v1/session"]  # 이미 받은 것과 실패한 것은 다시 받지 않는다
    again = ChampionCatalog(tmp_path / "champions")
    assert again.english(11) == "Master Yi" and again.english(5) == "#5"
    assert again.name(11) == "마스터 이" and again.name(5) == "#5"
    assert again.path("portrait", 11).exists() and not again.path("splash", 11).exists()


@pytest.mark.parametrize("live", [True, False])
def test_view_paints_every_state_without_images(qapp, tmp_path, live):
    v = DraftView(ChampionCatalog(tmp_path))
    v.resize(900, 520)
    v.grab()
    for s in (make_session(ban_done=False), make_session(picks=[(0, 11)], hover=(2, 12)), {}):
        v.set_draft(parse_session(s, 1_000_000), live)
        assert not v.grab().isNull()
    v.set_draft(parse_session(make_session(picks=[(0, 11), (2, 13)], hover=(1, 12)), 1_000_000), live)
    assert v.focus()[1].champion == (12 if live else 13)  # 진행 중: 고르는 챔피언 / 저장된 것: 내 챔피언
    v.set_draft(None)
    assert not v._timer.isActive()


def test_recording_folder_gets_the_draft(tmp_path):
    from lolrec.config import Settings
    from lolrec.storage import Storage
    from lolrec.watcher import GameWatcher, PipelineCache

    s = Settings(recordings_dir=str(tmp_path / "rec"))
    w = GameWatcher(s, Storage(tmp_path / "db.sqlite", tmp_path / "data"), PipelineCache(s, (1920, 1080)))
    w._save_draft(tmp_path, 77)  # 밴픽이 없어도 문제없다
    assert load_draft(tmp_path / dr.DRAFT_FILE) is None
    w.draft_provider = lambda gid: parse_session(make_session(), 0) if gid == 77 else None
    w._save_draft(tmp_path, 77)
    assert load_draft(tmp_path / dr.DRAFT_FILE).game_id == 77

    def broken(_):
        raise RuntimeError
    w.draft_provider = broken
    w._save_draft(tmp_path, 77)  # 녹화를 막지 않는다


def _with_future_picks(order, me=2, position=None):
    """order: 앞으로 뽑을 cell 순서 (아직 아무도 안 뽑음)."""
    s = make_session(me=me)
    s["actions"] += [[{"id": 50 + i, "actorCellId": c, "type": "pick", "championId": 0, "completed": False,
                       "isInProgress": i == 0}] for i, c in enumerate(order)]
    if position:
        s["myTeam"][me]["assignedPosition"] = position
    return parse_session(s, 1_000_000)


def test_pick_order_swap_is_noticed(qapp, tmp_path):
    before = _with_future_picks([0, 5, 6, 1, 2, 7, 8, 3, 4, 9])
    after = _with_future_picks([0, 5, 6, 1, 4, 7, 8, 3, 2, 9])  # 5번째와 9번째가 순서를 바꿈
    assert (before.me.turn, after.me.turn) == (5, 9)
    v = DraftView(ChampionCatalog(tmp_path))
    v.resize(900, 520)
    v.set_draft(before, True)
    assert v.notice() == ""
    v.set_draft(after, True)
    assert v.notice() == "PICK ORDER 5 → 9" and not v.grab().isNull()
    v.set_draft(after, True)
    assert v.notice()  # 다음 갱신에서도 잠시 남아 있다


def test_ban_that_timed_out_is_no_ban_once_picks_start():
    """안 한 밴이 완료로 오지 않아도, 픽이 시작되면 노밴이고 다른 밴은 공개된다."""
    s = make_session()
    late = s["actions"][0][6]
    late["completed"] = False
    assert parse_session(s, 0).their_bans == [0] * 5  # 아직 밴 중: 상대 밴은 숨긴다
    s["actions"].append([{"id": 50, "actorCellId": 0, "type": "pick", "championId": 0, "completed": False,
                          "isInProgress": True}])
    d = parse_session(s, 0)
    assert d.their_bans == [105, NO_BAN, 107, 108, 109]


def test_no_ban_looks_different_from_a_ban_not_made_yet(qapp, tmp_path):
    for size in ((1340, 760), (1000, 600), (480, 300)):
        shots = []
        for value in (0, NO_BAN):
            v = DraftView(ChampionCatalog(tmp_path))
            v.resize(*size)
            d = parse_session(make_session(), 0)
            d.my_bans[1] = value
            v.set_draft(d, False)
            shots.append(v.grab().toImage())
        assert shots[0] != shots[1]


def test_situation_is_copied_as_text(qapp, tmp_path, monkeypatch):
    cat = ChampionCatalog(tmp_path)
    cat.names, cat.aliases = {11: "마스터 이", 12: "오공"}, {11: "MasterYi", 12: "MonkeyKing"}
    v = DraftView(cat)
    assert v.copy_btn.isHidden() and v.text() == ""
    s = make_session(picks=[(0, 11)], hover=(2, 12))
    s["actions"][0][1]["championId"] = 0
    v.set_draft(parse_session(s, 1_000_000), True)
    copied = []
    monkeypatch.setattr("lolrec.ui.draft_view.QApplication", type("A", (), {
        "clipboard": staticmethod(lambda: type("C", (), {"setText": staticmethod(copied.append)}))}))
    v.copy_btn.click()
    text = copied[0]
    assert v.copy_btn.text() == "COPIED" and not v.copy_btn.isHidden()
    assert "진행 중 · 픽 단계 · 지금 차례: 우리 팀 (나 포함) · 남은 시간 20초" in text
    assert "- 탑: 마스터 이(Master Yi) (1번째 픽)" in text
    assert "- 미드 · 나: 오공(Wukong) (고르는 중, 확정 아님), 2번째 픽 차례" in text
    assert "- 밴: #100, 노밴, #102" in text and "나머지 5명: 아직 안 고름" in text
    assert "숨겨진이름" not in text  # 소환사 이름은 넣지 않는다
    v.set_draft(v.draft, False, "12/25 20:10")
    assert "끝난 밴픽 · 12/25 20:10" in v.text() and "진행 중" not in v.text()


def test_text_does_not_reveal_hidden_enemy_bans(qapp, tmp_path):
    v = DraftView(ChampionCatalog(tmp_path))
    v.set_draft(parse_session(make_session(ban_done=False), 1_000_000), True)
    assert "#100" in v.text() and "#105" not in v.text() and "아직 공개 안 됨 5개" in v.text()


def test_headline_tells_what_i_do_now(qapp, tmp_path):
    v = DraftView(ChampionCatalog(tmp_path))
    order = [0, 5, 6, 1, 2]
    v.set_draft(_with_future_picks(order), True)
    assert v.headline() == "MY PICK #5" and not v.my_turn()
    v.draft.me.active = "ban"
    assert v.headline() == "YOUR BAN" and v.my_turn()
    v.draft.me.active = "pick"
    assert v.headline() == "YOUR PICK" and v.my_turn()
    v.draft.me.active, v.draft.me.locked = "", True
    assert v.headline() == "LOCKED IN"
    v.draft.me.active = "pick"
    v.set_live(False)
    assert v.headline() == "DRAFT COMPLETE" and not v.my_turn()


def test_swap_that_moves_me_to_another_cell_is_noticed(qapp, tmp_path):
    """클라이언트가 순서 대신 내 자리(cell)를 바꿔 알려 주는 경우."""
    order = [0, 5, 6, 1, 2, 7, 8, 3, 4, 9]
    v = DraftView(ChampionCatalog(tmp_path))
    v.set_draft(_with_future_picks(order, me=2), True)
    moved = _with_future_picks(order, me=4, position="middle")
    assert moved.me.turn == 9 and moved.me.cell == 4
    v.set_draft(moved, True)
    assert v.notice() == "PICK ORDER 5 → 9"


def test_position_and_champion_swaps_are_noticed(qapp, tmp_path):
    order = [0, 5, 6, 1, 2]
    v = DraftView(ChampionCatalog(tmp_path))
    v.set_draft(_with_future_picks(order), True)
    v.set_draft(_with_future_picks(order, position="top"), True)
    assert v.notice() == "ROLE MID → TOP"
    done = parse_session(make_session(picks=[(2, 11), (1, 12)]), 1_000_000)
    traded = make_session(picks=[(2, 11), (1, 12)])
    traded["myTeam"][2]["championId"], traded["myTeam"][1]["championId"] = 12, 11
    v.set_draft(None)
    v.set_draft(done, True)
    assert v.notice() == ""
    v.set_draft(parse_session(traded, 1_000_000), True)
    assert v.notice() == "TRADED → #12"


def test_pickable_champions_are_read_only_when_draft_moves(qapp, tmp_path, monkeypatch):
    w, lcu, _ = _watcher(tmp_path, monkeypatch)
    real = lcu.get
    monkeypatch.setattr(lcu, "get", lambda p: (lcu.calls.append(p), [11, 12, -1])[1]
                        if "pickable" in p else real(p))
    w._tick()
    w._tick()
    assert w.last.pickable == [11, 12]
    assert sum("pickable" in c for c in lcu.calls) == 1
    lcu.session = make_session(picks=[(0, 11), (5, 21)])
    w._tick()
    assert sum("pickable" in c for c in lcu.calls) == 2
    save_draft(tmp_path / "d.json", w.last)
    assert "pickable" not in (tmp_path / "d.json").read_text(encoding="utf-8")


def test_english_names():
    from lolrec.draft import english_name

    assert [english_name(a) for a in ("Caitlyn", "LeeSin", "MonkeyKing", "Kaisa", "JarvanIV", "KSante")] == \
        ["Caitlyn", "Lee Sin", "Wukong", "Kai'Sa", "Jarvan IV", "K'Sante"]
