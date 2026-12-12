"""데스 리플레이 창(옮기기/재생바)과 녹화 재생바 이동 회귀 테스트 (offscreen Qt)."""

from PySide6.QtCore import QObject, QPoint, QPointF, Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import QApplication

from lolrec.config import Settings
from lolrec.events import DEFAULT_VISIBLE
from lolrec.ui import overlay as ov
from lolrec.ui.timeline import TimelineBar


def _mouse(kind, x, y=None, button=Qt.LeftButton):
    pos = QPointF(x, y if y is not None else 0)
    buttons = Qt.NoButton if kind == QMouseEvent.MouseButtonRelease else button
    return QMouseEvent(kind, pos, pos, pos, button, buttons, Qt.NoModifier)


def test_timeline_seek_while_playing_uses_released_position(qapp):
    bar = TimelineBar()
    bar.resize(1000, bar.minimumHeight())
    bar.set_duration(1000.0)
    seeks = []
    bar.seek_requested.connect(seeks.append)
    y = bar._track().center().y()
    x = bar._x_for(600.0)

    bar.mousePressEvent(_mouse(QMouseEvent.MouseButtonPress, x, y))
    bar.set_position(10.0)  # 재생 중이라 영상이 현재 위치를 계속 보내온다
    bar.set_position(10.2)
    bar.mouseReleaseEvent(_mouse(QMouseEvent.MouseButtonRelease, x, y))

    assert len(seeks) == 1
    assert abs(seeks[0] - 600.0) < 2.0
    assert abs(bar.position - 600.0) < 2.0


def test_timeline_drag_while_playing(qapp):
    bar = TimelineBar()
    bar.resize(1000, bar.minimumHeight())
    bar.set_duration(1000.0)
    seeks = []
    bar.seek_requested.connect(seeks.append)
    y = bar._track().center().y()

    bar.mousePressEvent(_mouse(QMouseEvent.MouseButtonPress, bar._x_for(100.0), y))
    bar.mouseMoveEvent(_mouse(QMouseEvent.MouseMove, bar._x_for(300.0), y))
    bar.set_position(5.0)
    bar.mouseMoveEvent(_mouse(QMouseEvent.MouseMove, bar._x_for(450.0), y))
    bar.set_position(5.1)
    bar.mouseReleaseEvent(_mouse(QMouseEvent.MouseButtonRelease, bar._x_for(450.0), y))

    assert len(seeks) == 1 and abs(seeks[0] - 450.0) < 2.0


def test_default_markers_are_only_my_kills_and_deaths():
    assert DEFAULT_VISIBLE == {"kill", "death"}


class FakePlayer(QObject):
    """QMediaPlayer 대역. 멀티미디어 백엔드가 없는 CI(리눅스 headless)에서 진짜 플레이어를 만들면
    프로세스가 죽을 수 있어서, 창 동작만 확인하는 이 테스트에서는 쓰지 않는다."""

    PlayingState = QMediaPlayer.PlayingState
    PausedState = QMediaPlayer.PausedState
    StoppedState = QMediaPlayer.StoppedState
    LoadedMedia = QMediaPlayer.LoadedMedia
    BufferedMedia = QMediaPlayer.BufferedMedia
    EndOfMedia = QMediaPlayer.EndOfMedia

    mediaStatusChanged = Signal(object)
    positionChanged = Signal(int)
    playbackStateChanged = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pos_ms = 0
        self.state = self.StoppedState
        self.seeks: list[int] = []

    def setAudioOutput(self, _): pass
    def setVideoOutput(self, _): pass
    def setSource(self, _): pass
    def play(self): self.state = self.PlayingState
    def pause(self): self.state = self.PausedState
    def stop(self): self.state = self.StoppedState
    def playbackState(self): return self.state
    def position(self): return self.pos_ms

    def setPosition(self, ms):
        self.pos_ms = ms
        self.seeks.append(ms)


class FakeAudio(QObject):
    def setVolume(self, _): pass


def _overlay(monkeypatch, **kw):
    saved = []
    monkeypatch.setattr(ov, "save_settings", lambda s: saved.append(list(s.replay_overlay_rect)))
    monkeypatch.setattr(ov, "QMediaPlayer", FakePlayer)
    monkeypatch.setattr(ov, "QAudioOutput", FakeAudio)
    s = Settings(**kw)
    o = ov.ReplayOverlay(s)
    return o, s, saved


def test_overlay_accepts_mouse_and_does_not_take_focus(qapp, monkeypatch):
    o, _, _ = _overlay(monkeypatch)
    flags = o.windowFlags()
    assert not flags & Qt.WindowTransparentForInput  # 끌어서 옮기고 재생바를 쓸 수 있어야 한다
    assert flags & Qt.WindowDoesNotAcceptFocus  # 키보드 입력은 게임에 남는다
    assert flags & Qt.WindowStaysOnTopHint


def test_overlay_slider_covers_replay_range_and_seeks(qapp, monkeypatch):
    o, _, _ = _overlay(monkeypatch)
    positions = o.player.seeks
    o.play_clip("clip.mp4", 1.5, 10.0)
    assert (o.slider.minimum(), o.slider.maximum()) == (0, 10000)  # 영상이 나오는 시점부터 구간 끝까지

    o._on_slider_moved(4000)
    assert positions[-1] == 5500  # 파일 안 위치 = 시작(1.5초) + 4초
    o._on_slider_moved(99999)
    assert positions[-1] == 11500  # 구간 밖으로는 못 나간다
    o.finish()


def test_overlay_drag_moves_and_remembers_position(qapp, monkeypatch):
    o, s, saved = _overlay(monkeypatch)
    o.play_clip("clip.mp4", 0.0, 10.0)
    start = o.pos()
    handle = o.label
    press = QPoint(5, 5)
    g0 = handle.mapToGlobal(press)
    handle.mousePressEvent(QMouseEvent(QMouseEvent.MouseButtonPress, QPointF(press), QPointF(press), QPointF(g0),
                                       Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    g1 = g0 + QPoint(-200, 150)
    handle.mouseMoveEvent(QMouseEvent(QMouseEvent.MouseMove, QPointF(press), QPointF(press), QPointF(g1),
                                      Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    handle.mouseReleaseEvent(QMouseEvent(QMouseEvent.MouseButtonRelease, QPointF(press), QPointF(press),
                                         QPointF(g1), Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    assert o.pos() == start + QPoint(-200, 150)
    assert s.replay_overlay_rect[:2] == [o.x(), o.y()]
    assert saved and saved[-1] == s.replay_overlay_rect
    o.finish()

    # 다음 리플레이는 옮겨 둔 곳에 뜬다
    o.play_clip("clip.mp4", 0.0, 10.0)
    assert [o.x(), o.y(), o.width(), o.height()] == s.replay_overlay_rect
    o.finish()


def test_overlay_ignores_offscreen_saved_position(qapp, monkeypatch):
    o, s, _ = _overlay(monkeypatch, replay_overlay_rect=[-100000, -100000, 600, 400])
    o.play_clip("clip.mp4", 0.0, 10.0)
    screen = QApplication.primaryScreen().geometry()
    assert screen.contains(QPoint(o.geometry().center().x(), o.y() + 10))
    o.finish()


def test_overlay_pauses_at_end_and_replays_from_start(qapp, monkeypatch):
    o, _, _ = _overlay(monkeypatch)
    o.play_clip("clip.mp4", 1.5, 10.0)
    o._on_media_status(FakePlayer.LoadedMedia)  # 시작 위치(1.5초)로 이동
    assert o.player.seeks[-1] == 1500
    o.player.positionChanged.emit(11600)  # 구간 끝(11.5초)을 넘음
    assert o.player.state == FakePlayer.PausedState
    assert o.isVisible()  # 끝나도 창은 남아 있다
    o.player.pos_ms = 11600
    o.toggle_play()
    assert o.player.seeks[-1] == 1500 and o.player.state == FakePlayer.PlayingState
    o.finish()
    assert not o.isVisible()


def test_map_rect_to_other_screen_keeps_relative_place_and_fits():
    from PySide6.QtCore import QRect
    left, right = QRect(0, 0, 1920, 1080), QRect(1920, 0, 1280, 720)
    r = ov.map_rect_to_screen(QRect(1500, 50, 600, 400), left, right)
    assert right.contains(r) and (r.width(), r.height()) == (600, 400)
    assert r.right() == right.right()  # 오른쪽 위에 있던 창은 다음 화면에서도 오른쪽 위
    big = ov.map_rect_to_screen(QRect(0, 0, 1900, 1000), left, right)
    assert right.contains(big)  # 더 작은 화면이면 줄여서 넣는다


def test_overlay_screen_button_hidden_with_one_monitor(qapp, monkeypatch):
    o, s, saved = _overlay(monkeypatch)
    o.play_clip("clip.mp4", 0.0, 10.0)
    assert o.btn_screen.isHidden() == (len(QApplication.screens()) < 2)
    before = o.geometry()
    o.move_to_next_screen()  # 모니터가 하나면 그대로
    if len(QApplication.screens()) < 2:
        assert o.geometry() == before
    o.finish()


def test_overlay_drag_restores_cursor_clip(qapp, monkeypatch):
    o, _, _ = _overlay(monkeypatch)
    calls = []
    monkeypatch.setattr(ov, "_release_cursor_clip", lambda: calls.append("release") or "clip")
    monkeypatch.setattr(ov, "_restore_cursor_clip", lambda r: calls.append(("restore", r)))
    o.play_clip("clip.mp4", 0.0, 10.0)
    h, p = o.label, QPointF(5, 5)
    h.mousePressEvent(QMouseEvent(QMouseEvent.MouseButtonPress, p, p, p, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    h.mouseMoveEvent(QMouseEvent(QMouseEvent.MouseMove, p, p, p + QPointF(3000, 0), Qt.NoButton, Qt.LeftButton,
                                 Qt.NoModifier))
    h.mouseReleaseEvent(QMouseEvent(QMouseEvent.MouseButtonRelease, p, p, p, Qt.LeftButton, Qt.NoButton,
                                    Qt.NoModifier))
    assert calls == ["release", "release", ("restore", "clip")]  # 끄는 동안만 풀고 놓으면 되돌린다
    o.finish()


def test_player_notice_when_video_track_ends_early(qapp, monkeypatch, tmp_path):
    """화면 캡처가 끊겨 소리만 남은 구간으로 옮기면 화면이 멈춘 이유를 알린다."""
    from lolrec.ui import player as pl

    class FakeMainPlayer(FakePlayer):
        durationChanged = Signal(int)
        def duration(self): return 600_000
        def setPlaybackRate(self, _): pass

    monkeypatch.setattr(pl, "QMediaPlayer", FakeMainPlayer)
    monkeypatch.setattr(pl, "QAudioOutput", FakeAudio)
    monkeypatch.setattr(pl, "ffmpeg_path", lambda: None)  # 실제 ffprobe 는 부르지 않는다
    v = pl.PlayerView()
    video = tmp_path / "video.mp4"
    video.write_bytes(b"x")
    v.load(video, None, "test")
    v._on_video_end_found(str(tmp_path / "other.mp4"), 100.0)  # 다른 영상의 결과는 무시
    assert v._video_end is None
    v._on_video_end_found(str(video), 100.0)
    v.seek(50)
    assert v.notice.isHidden()
    v.seek(200)
    assert not v.notice.isHidden() and "1:40" in v.notice.text()
    v.seek(10)
    assert v.notice.isHidden()
    v.load(video, None, "test")  # 다시 열면 초기화
    assert v._video_end is None and v.notice.isHidden()
