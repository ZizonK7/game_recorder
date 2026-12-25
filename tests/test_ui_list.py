"""녹화 목록 갱신 / 삭제 / 원본 데이터 위치 회귀 테스트 (offscreen Qt)."""

import pytest
from PySide6.QtWidgets import QMessageBox

from lolrec.config import Settings
from lolrec.draft import DraftWatcher
from lolrec.activity import ActivityLog
from lolrec.fetcher import MatchFetcher
from lolrec.live_game import LiveGame, LiveGameWatcher, Purchase
from lolrec.storage import Storage
from lolrec.ui import main_window as mw
from lolrec.watcher import GameWatcher

from .fakes import make_match, make_timeline


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(GameWatcher, "start", lambda self: None)
    monkeypatch.setattr(MatchFetcher, "start", lambda self: None)
    monkeypatch.setattr(DraftWatcher, "start", lambda self: None)  # 실제 롤 클라이언트에 접속하지 않게
    monkeypatch.setattr(LiveGameWatcher, "start", lambda self: None)
    monkeypatch.setattr(ActivityLog, "start", lambda self: None)
    monkeypatch.setattr(mw, "app_data_dir", lambda: tmp_path / "appdata")
    monkeypatch.setattr(mw, "save_settings", lambda s: None)
    monkeypatch.setattr(mw, "set_autostart", lambda enabled: None)  # 실제 레지스트리를 건드리지 않게
    st = Storage(tmp_path / "db.sqlite", tmp_path / "rec" / "data")
    s = Settings(recordings_dir=str(tmp_path / "rec"))
    w = mw.MainWindow(s, st, (1920, 1080))
    calls = {"load": 0, "reload": 0}
    orig_load, orig_reload = w.player.load, w.player.reload_events

    def load(*a):
        calls["load"] += 1
        orig_load(*a)

    def reload(*a):
        calls["reload"] += 1
        orig_reload(*a)

    monkeypatch.setattr(w.player, "load", load)
    monkeypatch.setattr(w.player, "reload_events", reload)
    w.calls = calls
    yield w
    w._quitting = True
    w.tray.hide()
    w.close()
    st.close()


def _add(st, mid, started):
    return st.create_game(match_id=mid, started_at=started, status="none", api_status="pending")


def test_refresh_keeps_multi_selection_without_reloading(window):
    st = window.storage
    a, b = _add(st, "KR_1", "2026-10-01"), _add(st, "KR_2", "2026-10-02")
    _add(st, "KR_3", "2026-10-03")
    window.refresh_list()
    window.table.selectRow(1)
    assert window.calls["load"] == 1
    window.table.selectAll()
    loads = window.calls["load"]
    window.refresh_list()
    assert len(window._selected_ids()) == 3
    assert window.calls["load"] == loads

    # 하나만 선택된 상태에서 데이터가 갱신되면 영상은 다시 열지 않고 이벤트만 다시 읽는다
    window.table.clearSelection()
    window.table.selectRow(0)  # 최신 경기 (KR_3)
    loads = window.calls["load"]
    gid = window._selected_ids()[0]
    st.update_game(gid, kills=1, deaths=2, assists=3)
    window._on_game_updated(gid)
    assert window.calls["load"] == loads and window.calls["reload"] == 1
    assert window._selected_ids() == [gid]
    # 다른 경기가 갱신되면 아무것도 다시 읽지 않는다
    window._on_game_updated(a)
    window._on_game_updated(b)
    assert window.calls["load"] == loads and window.calls["reload"] == 1


def test_full_delete_removes_raw_json(window, monkeypatch):
    st = window.storage
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    gid = _add(st, "KR_1", "2026-10-01")
    st.save_raw("KR_1", make_match("KR_1"), make_timeline(minutes=2))
    # 같은 경기를 이어서 녹화한 행이 남아 있으면 원본은 지우지 않는다
    gid2 = st.create_game(match_id="KR_1", session=2, status="none")
    window._delete([st.get_game(gid)], keep_data=False)
    assert st.match_json_path("KR_1").exists()
    window._delete([st.get_game(gid2)], keep_data=False)
    assert not st.match_json_path("KR_1").exists()
    assert not st.timeline_json_path("KR_1").exists()
    assert st.list_games() == []


def test_relocate_and_import_raw_data(tmp_path):
    old, new = tmp_path / "old" / "data", tmp_path / "new" / "data"
    st = Storage(tmp_path / "db.sqlite", old)
    st.save_raw("KR_1", make_match("KR_1"), make_timeline(minutes=2))
    r = st.relocate_data(new)
    assert r.moved == 2 and r.failed == [] and st.fallback_dirs == []
    assert st.load_match("KR_1") is not None
    assert not (old / "matches" / "KR_1.json").exists()

    # 예전 버전처럼 경로만 바뀐 채 재시작한 경우: 남은 파일을 가져온다
    st2 = Storage(tmp_path / "db2.sqlite", tmp_path / "newer" / "data")
    assert st2.load_match("KR_1") is None
    assert st2.import_data_from(new).moved == 2
    assert st2.load_match("KR_1") is not None and st2.load_timeline("KR_1") is not None
    assert st2.import_data_from(st2.data_dir).moved == 0


def test_partial_relocation_keeps_reading_old_location(tmp_path, monkeypatch):
    import shutil

    from lolrec import storage as storage_mod

    old, new = tmp_path / "old" / "data", tmp_path / "new" / "data"
    st = Storage(tmp_path / "db.sqlite", old)
    st.save_raw("KR_1", make_match("KR_1"), make_timeline(minutes=2))
    st.save_raw("KR_2", make_match("KR_2"), None)
    real_copy = shutil.copy2

    def locked(src, dst):
        if "KR_1" in str(src):
            raise PermissionError("다른 프로그램이 사용 중")
        return real_copy(src, dst)

    monkeypatch.setattr(storage_mod.shutil, "copy2", locked)
    r = st.relocate_data(new)
    assert r.moved == 1 and len(r.failed) == 2  # KR_2 match 이동, KR_1 match/timeline 실패
    assert st.data_dir == new and st.fallback_dirs == [old]
    # 옮기지 못한 경기도 계속 읽히고, 옮긴 경기는 새 위치에서 읽힌다
    assert st.load_match("KR_1") is not None and st.load_timeline("KR_1") is not None
    assert st.match_json_path("KR_2").parent.parent == new
    # 새로 받는 데이터는 새 위치에 저장
    st.save_raw("KR_3", make_match("KR_3"), None)
    assert (new / "matches" / "KR_3.json").exists()

    # 다음 실행(잠금 해제 후): 예전 위치를 다시 시도해 모두 옮기면 fallback 에서 빠진다
    monkeypatch.setattr(storage_mod.shutil, "copy2", real_copy)
    st2 = Storage(tmp_path / "db.sqlite", new)
    assert st2.import_data_from(old).moved == 2
    assert st2.fallback_dirs == [] and st2.load_match("KR_1") is not None
    st.delete_raw("KR_1")
    assert st2.load_match("KR_1") is None


def test_move_raw_data_reports_failure_and_remembers_old_dir(window, monkeypatch, tmp_path):
    import shutil

    from lolrec import storage as storage_mod

    st = window.storage
    old = st.data_dir
    st.save_raw("KR_1", make_match("KR_1"), None)
    monkeypatch.setattr(storage_mod.shutil, "copy2", lambda s, d: (_ for _ in ()).throw(PermissionError("잠김")))
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a[2]))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: pytest.fail("성공으로 표시하면 안 됨"))
    window.settings.recordings_dir = str(tmp_path / "moved")
    window._move_raw_data()
    assert warnings and "옮기지 못했습니다" in warnings[0]
    assert window.settings.raw_data_fallbacks == [str(old)]
    assert window.settings.raw_data_dir == str(tmp_path / "moved" / "data")
    assert st.load_match("KR_1") is not None


def test_quit_does_not_block_ui_while_finalizing(window, monkeypatch, qapp):
    import threading
    import time

    from PySide6.QtWidgets import QApplication

    release = threading.Event()
    monkeypatch.setattr(type(window.watcher), "busy", property(lambda self: True))
    monkeypatch.setattr(window.watcher, "stop", lambda: release.wait(5))
    monkeypatch.setattr(window.fetcher, "stop", lambda: None)
    quits = []
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: quits.append(1)))

    started = time.monotonic()
    window.quit()
    assert time.monotonic() - started < 1  # 정리를 기다리느라 UI 스레드가 멈추지 않는다
    assert window._quit_dialog is not None and quits == []

    release.set()
    end = time.monotonic() + 3
    while not quits and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.02)
    assert quits == [1] and window._quit_dialog is None



def _videos(st, tmp_path, n):
    ids = []
    for day in range(1, n + 1):
        f = tmp_path / f"g{day}"
        f.mkdir()
        (f / "video.mp4").write_bytes(b"v" * 1024)
        ids.append(st.create_game(folder=str(f), status="ready", video_path=str(f / "video.mp4"),
                                  started_at=f"2026-10-0{day}T20:00:00"))
    return ids


class _FakeDialog:
    """설정 창 대신: 받은 설정(사본)을 바꾸고 저장 버튼을 누른 것처럼 동작."""
    changes: dict = {}

    def __init__(self, settings, parent=None):
        self.settings = settings

    def exec(self):
        for k, v in self.changes.items():
            setattr(self.settings, k, v)
        return True


def test_declining_cleanup_never_exposes_new_value(window, monkeypatch, tmp_path):
    from lolrec.watcher import enforce_keep_recent

    st = window.storage
    _videos(st, tmp_path, 3)
    _FakeDialog.changes = {"keep_recent_videos": 1, "replay_volume": 0.5}
    monkeypatch.setattr(mw, "SettingsDialog", _FakeDialog)
    seen = []

    def question(*a, **k):
        # 확인 창이 떠 있는 동안 백그라운드 영상 정리가 실행되는 상황
        seen.append(window.settings.keep_recent_videos)
        enforce_keep_recent(st, window.settings.keep_recent_videos)
        return QMessageBox.No

    monkeypatch.setattr(QMessageBox, "question", question)
    window._open_settings()
    assert seen == [0]  # 확인 전에는 새 값이 공개되지 않는다
    assert sum(g.has_video for g in st.list_games()) == 3
    assert window.settings.keep_recent_videos == 0
    assert window.settings.replay_volume == 0.5  # 나머지 설정은 저장

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    window._open_settings()
    assert window.settings.keep_recent_videos == 1
    assert [g.has_video for g in st.list_games()] == [True, False, False]


def test_lowering_storage_limit_also_asks(window, monkeypatch, tmp_path):
    st = window.storage
    _videos(st, tmp_path, 3)
    _FakeDialog.changes = {"max_storage_gb": 2.5 * 1024 / 1024 ** 3}  # 영상 2.5개 분량
    monkeypatch.setattr(mw, "SettingsDialog", _FakeDialog)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.No)
    window._open_settings()
    assert window.settings.max_storage_gb == 100.0
    assert sum(g.has_video for g in st.list_games()) == 3


def test_settings_dialog_edits_copy_and_keeps_concurrent_changes(window, monkeypatch):
    _FakeDialog.changes = {"fps": 60}
    opened = []

    class Dialog(_FakeDialog):
        def exec(self):
            opened.append(self.settings is window.settings)
            window.settings.puuid = "found-meanwhile"  # 창이 열린 동안 다른 작업이 바꾼 값
            return super().exec()

    monkeypatch.setattr(mw, "SettingsDialog", Dialog)
    window._open_settings()
    assert opened == [False]
    assert window.settings.fps == 60 and window.settings.puuid == "found-meanwhile"


def test_window_fits_small_screens(window, qapp):
    window.resize(1280, 720)
    window.show()
    qapp.processEvents()
    assert window.minimumSizeHint().width() <= 1000  # 예전에는 1415px (1280px 화면을 넘음)
    assert window.size().width() == 1280

    window.player.btn_events.setChecked(False)  # 이벤트 패널 접기
    assert not window.player.event_panel.isVisibleTo(window)
    window.player.btn_events.setChecked(True)
    assert window.player.event_panel.isVisibleTo(window)

    window.tabs.setCurrentIndex(1)
    window.resize(900, 600)
    qapp.processEvents()
    assert window.dashboard._tile_cols == 5  # 지표 9칸을 5 + 4 두 줄로
    window.resize(1400, 800)
    qapp.processEvents()
    assert window.dashboard._tile_cols == 9



def test_truncated_copy_is_not_treated_as_moved(tmp_path, monkeypatch):
    """다른 드라이브로 복사하다 공간이 부족해 잘린 파일이 남는 경우."""
    import errno

    from lolrec import storage as storage_mod

    old, new = tmp_path / "old" / "data", tmp_path / "new" / "data"
    st = Storage(tmp_path / "db.sqlite", old)
    st.save_raw("KR_1", make_match("KR_1"), None)

    def disk_full(src, dst):
        data = open(src, "rb").read()
        open(dst, "wb").write(data[: len(data) // 2])  # 절반만 쓰고
        raise OSError(errno.ENOSPC, "디스크 공간 부족")

    monkeypatch.setattr(storage_mod.shutil, "copy2", disk_full)
    r = st.relocate_data(new)
    assert r.moved == 0 and len(r.failed) == 1
    assert st.fallback_dirs == [old]
    assert not (new / "matches" / "KR_1.json").exists()  # 잘린 파일을 최종 경로에 남기지 않음
    assert not list((new / "matches").glob("*.part"))
    assert (old / "matches" / "KR_1.json").exists()
    assert st.load_match("KR_1") is not None


def test_corrupt_target_is_repaired_from_old_location(tmp_path):
    old, new = tmp_path / "old" / "data", tmp_path / "new" / "data"
    st = Storage(tmp_path / "db.sqlite", old)
    st.save_raw("KR_1", make_match("KR_1"), None)
    (new / "matches").mkdir(parents=True)
    (new / "matches" / "KR_1.json").write_text('{"metadata": {"matchId": "KR', encoding="utf-8")  # 예전에 잘린 파일

    st2 = Storage(tmp_path / "db2.sqlite", new)
    assert st2.load_match("KR_1") is None  # 손상된 파일 때문에 오류를 내지 않는다
    st2.fallback_dirs = [old]
    assert st2.load_match("KR_1") is not None  # 예전 위치의 정상 파일을 읽는다
    r = st2.import_data_from(old)
    assert r.moved == 1 and r.failed == [] and st2.fallback_dirs == []
    assert st2.load_match("KR_1")["metadata"]["matchId"] == "KR_1"


def test_unreachable_old_location_is_remembered(tmp_path):
    """외장/네트워크 드라이브가 잠시 빠진 상태로 실행해도 예전 위치를 잊지 않는다."""
    old, new = tmp_path / "ext" / "data", tmp_path / "new" / "data"
    st = Storage(tmp_path / "db.sqlite", old)
    st.save_raw("KR_1", make_match("KR_1"), None)
    hidden = tmp_path / "ext_unplugged"
    (tmp_path / "ext").rename(hidden)  # 드라이브 분리

    st2 = Storage(tmp_path / "db2.sqlite", new)
    st2.fallback_dirs = [old]  # 설정에 기억된 위치
    r = st2.import_data_from(old)
    assert r.unreachable == [old] and r.moved == 0
    assert st2.fallback_dirs == [old]

    hidden.rename(tmp_path / "ext")  # 다시 연결
    assert st2.load_match("KR_1") is not None
    r = st2.import_data_from(old)
    assert r.moved == 1 and st2.fallback_dirs == []
    # 기억하지 않던(추론한) 위치가 없으면 그냥 무시
    assert st2.import_data_from(tmp_path / "nowhere" / "data").unreachable == []


def test_unreadable_source_is_retried_not_dropped(tmp_path, monkeypatch):
    """원본이 다른 프로그램에 잠겨 읽기도 안 되는 경우: 손상으로 보지 않고 예전 위치를 기억해 다시 시도."""
    from pathlib import Path

    old, new = tmp_path / "old" / "data", tmp_path / "new" / "data"
    st = Storage(tmp_path / "db.sqlite", old)
    st.save_raw("KR_1", make_match("KR_1"), None)
    real_read = Path.read_text
    locked = {"on": True}

    def read_text(self, *a, **k):
        if locked["on"] and self.parent.parent == old:
            raise PermissionError("다른 프로그램이 사용 중")
        return real_read(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", read_text)
    r = st.relocate_data(new)
    assert r.moved == 0 and len(r.failed) == 1  # 성공으로 처리하지 않는다
    assert st.fallback_dirs == [old]
    assert (old / "matches" / "KR_1.json").exists()

    locked["on"] = False  # 잠금 해제
    assert st.load_match("KR_1") is not None  # 예전 위치에서 다시 읽힌다
    r = st.import_data_from(old)  # 다음 실행 때의 재시도
    assert r.moved == 1 and r.failed == [] and st.fallback_dirs == []
    assert (new / "matches" / "KR_1.json").exists()


def test_corrupt_source_is_skipped(tmp_path):
    old, new = tmp_path / "old" / "data", tmp_path / "new" / "data"
    (old / "matches").mkdir(parents=True)
    (old / "matches" / "KR_9.json").write_text("{잘린", encoding="utf-8")
    st = Storage(tmp_path / "db.sqlite", old)
    r = st.relocate_data(new)
    assert r.moved == 0 and r.failed == []  # 되살릴 수 없는 파일 때문에 계속 재시도하지 않음
    assert not (new / "matches" / "KR_9.json").exists()


# --------------------------------------------------------------------------- 앱 안 데스 리플레이 / 밴픽 탭

@pytest.fixture
def replay_log(window, monkeypatch):
    log = []
    monkeypatch.setattr(window.replay, "play_clip", lambda *a: log.append(a))
    monkeypatch.setattr(window.overlay, "play_clip", lambda *a: log.append(("overlay", *a)))
    return log


def test_death_replay_plays_inside_app_and_stays_after_respawn(window, replay_log):
    window.show()
    window.tabs.setCurrentIndex(1)
    window.watcher.death_replay_ready.emit("a.mp4", 1.0, 10.0)
    assert replay_log == [("a.mp4", 1.0, 10.0)]
    stage = window.current.stage
    assert window.tabs.currentWidget() is window.current and stage.currentWidget() is window.replay
    window.watcher.respawned.emit()
    assert stage.currentWidget() is window.replay
    window.watcher.replay_expired.emit()  # 게임이 끝나면 파일을 놓고 조합 화면으로
    assert stage.currentWidget() is window.current.draft_view


def test_death_replay_waits_while_window_is_hidden(window, replay_log):
    window.hide()
    window.watcher.death_replay_ready.emit("a.mp4", 1.0, 10.0)
    window.watcher.death_replay_ready.emit("b.mp4", 1.0, 10.0)
    assert replay_log == [] and not window.isVisible()  # 창을 마음대로 띄우지 않는다
    window.show()
    assert replay_log == [("b.mp4", 1.0, 10.0)]  # 마지막 것만
    window.hide()
    window.watcher.death_replay_ready.emit("c.mp4", 1.0, 10.0)
    window.watcher.replay_expired.emit()
    window.show()
    assert len(replay_log) == 1  # 게임이 끝나 지워진 리플레이는 틀지 않는다


def test_death_replay_overlay_setting(window, replay_log):
    window.settings.replay_target = "overlay"
    window.watcher.death_replay_ready.emit("a.mp4", 1.0, 10.0)
    assert replay_log == [("overlay", "a.mp4", 1.0, 10.0)]


def _draft(me=2, game_id=6, locked=True):
    from lolrec.draft import Draft, Slot

    return Draft(game_id=game_id, mine=[Slot(champion=me, position="bottom", is_me=True, locked=locked)],
                 theirs=[Slot(champion=3, locked=True)], my_bans=[9], time_left=5, time_total=30)


def _live(me=2, purchases=()):
    from lolrec.draft import Slot

    return LiveGame(me, "bottom", 30.0, [x.item for x in purchases], list(purchases), [8008],
                    [Slot(champion=me, is_me=True, locked=True, position="bottom")], [Slot(champion=3, locked=True)])


def _activity(window):
    import json

    window.activity.flush()
    rows = window.storage._conn.execute("SELECT kind, match_id, session, data FROM activity ORDER BY id").fetchall()
    return [(r["kind"], r["match_id"], r["session"], json.loads(r["data"])) for r in rows]


def test_saved_draft_is_shown_next_to_the_video(window, tmp_path):
    from lolrec.draft import DRAFT_FILE, save_draft

    folder = tmp_path / "g"
    folder.mkdir()
    save_draft(folder / DRAFT_FILE, _draft(game_id=5))
    st = window.storage
    st.create_game(match_id="KR_1", started_at="2026-10-02", status="none", folder=str(folder))
    st.create_game(match_id="KR_2", started_at="2026-10-01", status="none")
    window.refresh_list()
    window.table.selectRow(0)
    assert window.saved_draft.draft.game_id == 5 and window.current.draft_view.draft is None
    assert window.player_stack.currentWidget() is window.player  # 영상이 먼저
    window.btn_draft.click()
    assert window.player_stack.currentWidget() is window.saved_draft and window.btn_draft.text() == "영상 보기"
    window.table.selectRow(1)  # 밴픽이 없는 경기
    assert window.player_stack.currentWidget() is window.player and not window.btn_draft.isEnabled()


def test_current_game_tab_follows_champ_select(window):
    view = window.current.draft_view
    window.drafts.updated.emit(_draft())
    assert window.tabs.currentWidget() is window.current and view.live and window.current.panel.isHidden()
    window.tabs.setCurrentIndex(0)
    window.drafts.updated.emit(_draft())
    assert window.tabs.currentIndex() == 0  # 밴픽 중에 직접 옮긴 탭은 되돌리지 않는다
    window.tabs.setCurrentWidget(window.current)
    window.drafts.ended.emit(False)  # 닷지
    assert window.tabs.currentIndex() == 0 and view.draft is None

    window.drafts.updated.emit(_draft())
    window.drafts.ended.emit(True)
    assert not view.live and not window.current.panel.isHidden()
    window.live_game.updated.emit(_live(purchases=[Purchase(1055, 12.0)]))
    assert view.draft.my_bans == [9] and window.current.panel.owned() == {1055}
    window.live_game.ended.emit()
    assert window.current.panel.ended and view.draft is not None  # 다음 밴픽까지 남는다


def test_current_game_follows_the_real_game(window):
    view, panel = window.current.draft_view, window.current.panel
    window.live_game.updated.emit(_live(me=7))  # 게임 도중에 앱을 켬
    assert view.draft.me.champion == 7 and not panel.isHidden()
    window.live_game.ended.emit()

    window.drafts.updated.emit(_draft())
    window.live_game.updated.emit(_live(purchases=[Purchase(1055, 1.0)]))  # 밴픽이 끝났다는 신호보다 먼저 옴
    window.drafts.ended.emit(True)
    assert not view.live and panel.owned() == {1055}
    window.live_game.ended.emit()

    window.drafts.updated.emit(_draft())
    session = window.activity.session
    window.live_game.ended.emit()  # 지난 게임이 끝난 것을 늦게 알아챔
    assert view.live and window.activity.session == session


def test_choices_are_logged_with_the_match(window):
    gid = window.storage.create_game(match_id="KR_6", started_at="2026-10-01", status="recording")
    window.drafts.updated.emit(_draft(locked=False))
    window.drafts.updated.emit(_draft(locked=False))  # 달라진 것이 없으면 남기지 않는다
    window.drafts.updated.emit(_draft())
    window.current.draft_view.copy_btn.click()
    window.drafts.ended.emit(True)
    window.watcher.recording_started.emit(gid)
    window.live_game.updated.emit(_live())
    window.live_game.items_changed.emit({"time": 12.0, "added": [1055], "removed": [], "items": [1055]})
    window.live_game.ended.emit()
    window.drafts.updated.emit(_draft())  # 다음 판
    rows = _activity(window)
    first = [r for r in rows if r[2] == rows[0][2]]
    kinds = [r[0] for r in first]
    assert kinds.count("draft") == 2 and kinds.count("hover") == kinds.count("pick") == 1
    assert {"draft_start", "click", "draft_end", "build", "game", "items", "game_end"} <= set(kinds)
    assert {r[1] for r in first} == {"KR_6"}  # 녹화가 시작되기 전의 밴픽 기록에도 경기 번호가 붙는다
    assert next(r for r in first if r[0] == "click")[3]["button"] == "COPY TEXT"
    assert {r[1] for r in rows if r[2] != rows[0][2]} == {None}

    window.storage.delete_match_logs("KR_6")
    assert not [r for r in _activity(window) if r[1] == "KR_6"]
