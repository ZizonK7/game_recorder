"""죽었을 때 바로 재생하는 데스 리플레이.

InlineReplay  : 앱 창 안(녹화 탭의 플레이어 자리)에서 재생. 두 번째 모니터에 앱을 띄워 두고 보는 용도 (기본)
ReplayOverlay : 게임 위에 뜨는 작은 창

작은 창의 동작:
  * 죽으면 자동으로 떠서 재생한다. 창은 끌어서 옮기고 오른쪽 아래 모서리로 크기를 바꿀 수 있으며,
    옮긴 위치/크기는 기억한다 (상점 등 게임 UI 를 가리면 치워 둘 수 있게).
  * 게임 화면 밖(다른 모니터)에도 둘 수 있다. 게임이 커서를 게임 화면 안에 가둬 두므로 끄는 동안만
    가둔 것을 풀고 놓으면 되돌린다. 제목 줄의 ⇆ 단추는 창을 다음 모니터로 바로 보낸다.
  * 재생바로 리플레이 구간 안에서 원하는 시점으로 옮기고, 일시정지/다시 재생할 수 있다.
  * 항상 위, 테두리 없음, 포커스를 가져가지 않음(WS_EX_NOACTIVATE) -> 창을 눌러도 키보드 입력은 게임으로 간다
  * 화면 캡처에서 제외(WDA_EXCLUDEFROMCAPTURE) -> 리플레이 창이 녹화 영상에 찍히지 않음
  * 테두리 없는 창 모드에서 보인다. 전체 화면(독점) 모드에서는 게임이 화면을 독점해서 보이지 않는다.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import os

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QGuiApplication, QMouseEvent
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QSizeGrip, QSlider, QStyle, QStyleOptionSlider, QVBoxLayout, QWidget,
)

from ..config import Settings, save_settings
from .timeline import fmt_time

log = logging.getLogger(__name__)

WDA_EXCLUDEFROMCAPTURE = 0x11
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080

SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79

MIN_W, MIN_H = 240, 170


def _release_cursor_clip() -> "ctypes.wintypes.RECT | None":
    """게임이 커서를 가둬 둔 영역(ClipCursor)이 있으면 풀고 그 영역을 돌려준다. 없으면 None."""
    if os.name != "nt":
        return None
    try:
        user32 = ctypes.windll.user32
        r = ctypes.wintypes.RECT()
        if not user32.GetClipCursor(ctypes.byref(r)):
            return None
        vx, vy, vw, vh = (user32.GetSystemMetrics(i) for i in (
            SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN))
        if r.left <= vx and r.top <= vy and r.right >= vx + vw and r.bottom >= vy + vh:
            return None  # 가둬 두지 않음 (온 화면)
        user32.ClipCursor(None)
        return r
    except Exception:
        log.debug("커서 영역 풀기 실패", exc_info=True)
        return None


def _restore_cursor_clip(r) -> None:
    if r is None or os.name != "nt":
        return
    try:
        ctypes.windll.user32.ClipCursor(ctypes.byref(r))
    except Exception:
        log.debug("커서 영역 되돌리기 실패", exc_info=True)


def map_rect_to_screen(rect: QRect, src: QRect, dst: QRect) -> QRect:
    """rect 를 src 화면에서의 상대 위치를 살려 dst 화면으로 옮긴다 (dst 안에 다 들어오게)."""
    w, h = min(rect.width(), dst.width()), min(rect.height(), dst.height())
    fx = min(max((rect.center().x() - src.left()) / max(1, src.width()), 0.0), 1.0)
    fy = min(max((rect.center().y() - src.top()) / max(1, src.height()), 0.0), 1.0)
    x = int(dst.left() + fx * dst.width() - w / 2)
    y = int(dst.top() + fy * dst.height() - h / 2)
    x = min(max(x, dst.left()), dst.left() + dst.width() - w)
    y = min(max(y, dst.top()), dst.top() + dst.height() - h)
    return QRect(x, y, w, h)


class SeekSlider(QSlider):
    """누른 곳으로 바로 이동하는 재생바 (기본 QSlider 는 한 칸씩만 움직인다)."""

    def mousePressEvent(self, e: QMouseEvent):
        if e.button() == Qt.LeftButton and self.maximum() > self.minimum():
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            handle = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
            if not handle.contains(e.position().toPoint()):
                span = max(1, self.width() - handle.width())
                v = QStyle.sliderValueFromPosition(self.minimum(), self.maximum(),
                                                   int(e.position().x()) - handle.width() // 2, span)
                self.setValue(v)
                self.sliderMoved.emit(v)
        super().mousePressEvent(e)


class _DragHandle(QLabel):
    """끌면 창 전체가 움직이는 제목 줄."""

    def __init__(self, text: str, overlay: "ReplayOverlay"):
        super().__init__(text)
        self.overlay = overlay
        self._grab: QPoint | None = None
        self._clip = None  # 끄는 동안 풀어 둔 게임의 커서 가둠 영역
        self.setCursor(Qt.SizeAllCursor)
        self.setToolTip("끌어서 옮기기")

    def mousePressEvent(self, e: QMouseEvent):
        if e.button() == Qt.LeftButton:
            self._grab = e.globalPosition().toPoint() - self.overlay.frameGeometry().topLeft()
            # 게임이 커서를 게임 화면 안에 가둬 두면 창도 그 밖으로 못 옮긴다 -> 끄는 동안만 푼다
            self._clip = _release_cursor_clip()

    def mouseMoveEvent(self, e: QMouseEvent):
        if self._grab is not None:
            if self._clip is not None:
                _release_cursor_clip()  # 끄는 도중 게임이 다시 가두면 또 푼다
            self.overlay.move(e.globalPosition().toPoint() - self._grab)

    def mouseReleaseEvent(self, e: QMouseEvent):
        if self._grab is not None:
            self._grab = None
            _restore_cursor_clip(self._clip)  # 게임 조작은 원래대로
            self._clip = None
            self.overlay.remember_geometry()


class _ReplayPlayer:
    """영상 + 재생/정지 + 재생바. 리플레이를 보여주는 두 위젯이 함께 쓴다."""

    def _build_player(self, settings: Settings) -> tuple[QWidget, QHBoxLayout]:
        self.settings = settings
        self.video = QVideoWidget(self)
        self.video.setStyleSheet("border: 0;")
        self.btn_play = QPushButton("❚❚")
        self.btn_play.setFixedWidth(34)
        self.btn_play.clicked.connect(self.toggle_play)
        self.slider = SeekSlider(Qt.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.sliderMoved.connect(self._on_slider_moved)
        self.slider.sliderReleased.connect(lambda: self._on_slider_moved(self.slider.value()))
        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setStyleSheet("color: #ddd; padding: 0 4px;")
        controls = QWidget()
        controls.setStyleSheet("background: #1b1b1b;")
        cl = QHBoxLayout(controls)
        cl.setContentsMargins(2, 2, 0, 2)
        cl.setSpacing(4)
        cl.addWidget(self.btn_play)
        cl.addWidget(self.slider, 1)
        cl.addWidget(self.time_label)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.player.mediaStatusChanged.connect(self._on_media_status)
        self.player.positionChanged.connect(self._on_position)
        self.player.playbackStateChanged.connect(self._on_state)

        # 리플레이 구간: 파일 안에서 [start, end) (초). 조각 경계 때문에 파일은 구간보다 조금 길 수 있다
        self._start = 0.0
        self._end = 0.0
        self._pending_seek: float | None = None
        return controls, cl

    def _load_clip(self, path: str, seek: float, length: float) -> None:
        self._start = max(0.0, seek)
        self._end = self._start + max(0.0, length)
        self.slider.setRange(0, int((self._end - self._start) * 1000))
        self.slider.setValue(0)
        self._update_time(0.0)
        self.audio.setVolume(self.settings.replay_volume)
        self._pending_seek = self._start
        self.player.setSource(QUrl.fromLocalFile(path))

    def _unload_clip(self) -> None:
        self.player.stop()
        self.player.setSource(QUrl())
        self._pending_seek = None

    def toggle_play(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            return
        if self.player.position() / 1000.0 >= self._end - 0.05:
            self._seek(0.0)  # 끝까지 봤으면 처음부터
        self.player.play()

    def _seek(self, rel: float) -> None:
        """리플레이 구간 시작 기준 rel 초로 이동."""
        rel = min(max(rel, 0.0), self._end - self._start)
        self.player.setPosition(int((self._start + rel) * 1000))

    def _on_slider_moved(self, value: int) -> None:
        self._seek(value / 1000.0)
        self._update_time(value / 1000.0)

    def _on_position(self, ms: int) -> None:
        if self._pending_seek is not None:
            return  # 처음 시작 위치로 옮기기 전의 위치는 보여주지 않는다
        sec = ms / 1000.0
        if sec >= self._end and self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()  # 구간 끝: 마지막 장면에서 멈춰 두고, 재생바로 다시 볼 수 있게
            sec = self._end
        rel = min(max(sec - self._start, 0.0), self._end - self._start)
        if not self.slider.isSliderDown():
            self.slider.setValue(int(rel * 1000))
            self._update_time(rel)

    def _update_time(self, rel: float) -> None:
        self.time_label.setText(f"{fmt_time(rel)} / {fmt_time(self._end - self._start)}")

    def _on_state(self, state) -> None:
        self.btn_play.setText("❚❚" if state == QMediaPlayer.PlayingState else "▶")

    def _on_media_status(self, status) -> None:
        if status in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia) and self._pending_seek is not None:
            self.player.setPosition(int(self._pending_seek * 1000))
            self._pending_seek = None
        elif status == QMediaPlayer.EndOfMedia:
            # 파일 끝: 창은 닫지 않고 마지막 장면에서 멈춘다 (부활하면 닫히고, ✕ 로 닫을 수 있다)
            self.player.pause()


class ReplayOverlay(_ReplayPlayer, QWidget):
    def __init__(self, settings: Settings):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setObjectName("replayOverlay")
        self.setStyleSheet("#replayOverlay { background: black; border: 2px solid #e66767; }"
                           "QPushButton { color: white; background: transparent; border: 0;"
                           " padding: 2px 8px; font-weight: 600; }"
                           "QPushButton:hover { background: rgba(255,255,255,0.15); }"
                           "QLabel { color: white; border: 0; }")
        self.setMinimumSize(MIN_W, MIN_H)

        # 제목 줄: 끌어서 옮기기 + 닫기
        self.label = _DragHandle("✥  데스 리플레이", self)
        self.label.setStyleSheet("padding: 3px 8px; font-weight: 600;")
        self.btn_screen = QPushButton("⇆")
        self.btn_screen.setToolTip("다음 모니터로 보내기")
        self.btn_screen.clicked.connect(self.move_to_next_screen)
        self.btn_close = QPushButton("✕")
        self.btn_close.setToolTip("닫기")
        self.btn_close.clicked.connect(self.finish)
        header = QWidget()
        header.setStyleSheet("background: #b03a3a;")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(0)
        hl.addWidget(self.label, 1)
        hl.addWidget(self.btn_screen)
        hl.addWidget(self.btn_close)

        controls, cl = self._build_player(settings)
        grip = QSizeGrip(self)
        grip.setToolTip("끌어서 크기 조절")
        cl.addWidget(grip, 0, Qt.AlignBottom | Qt.AlignRight)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(0)
        layout.addWidget(header)
        layout.addWidget(self.video, 1)
        layout.addWidget(controls)
        self._chrome_h = header.sizeHint().height() + controls.sizeHint().height() + 4

        self._placing = False
        self._win_styled = False
        # 모서리로 크기를 바꾸는 동안 매번 저장하지 않도록 잠깐 모았다가 저장
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self.remember_geometry)

    # ------------------------------------------------------------------ public
    def play_clip(self, path: str, seek: float, length: float) -> None:
        self._load_clip(path, seek, length)
        if not self.isVisible():
            self._place()
        self.btn_screen.setVisible(len(QGuiApplication.screens()) > 1)
        self.show()
        self._apply_win_styles()
        self.player.play()

    def finish(self) -> None:
        self._save_timer.stop()
        self._unload_clip()
        self.hide()

    def move_to_next_screen(self) -> None:
        """창을 다음 모니터의 같은 자리쯤으로 보낸다 (커서를 게임 밖으로 못 꺼낼 때도 옮길 수 있게)."""
        screens = QGuiApplication.screens()
        if len(screens) < 2:
            return
        cur = QGuiApplication.screenAt(self.geometry().center()) or self.screen()
        idx = screens.index(cur) if cur in screens else 0
        dst = screens[(idx + 1) % len(screens)]
        self._placing = True
        try:
            self.setGeometry(map_rect_to_screen(self.geometry(), cur.geometry(), dst.availableGeometry()))
        finally:
            self._placing = False
        self.remember_geometry()

    def remember_geometry(self) -> None:
        """사용자가 옮기거나 크기를 바꾼 창 위치를 다음 리플레이에도 쓰도록 저장."""
        g = self.geometry()
        rect = [g.x(), g.y(), g.width(), g.height()]
        if self.settings.replay_overlay_rect == rect:
            return
        self.settings.replay_overlay_rect = rect
        try:
            save_settings(self.settings)
        except OSError:
            log.warning("리플레이 창 위치 저장 실패", exc_info=True)

    # ------------------------------------------------------------------ internals
    def _default_rect(self, geo: QRect) -> QRect:
        w = int(geo.width() * self.settings.replay_overlay_scale)
        h = int(w * 9 / 16) + self._chrome_h
        margin = int(geo.height() * 0.06)
        pos = self.settings.replay_overlay_position
        x = {"left": geo.left() + margin, "right": geo.right() - w - margin}.get(
            pos.split("-")[-1], geo.left() + (geo.width() - w) // 2)
        y = geo.top() + margin if pos.startswith("top") else geo.bottom() - h - margin * 3
        return QRect(x, y, w, h)

    def _saved_rect(self) -> QRect | None:
        r = self.settings.replay_overlay_rect
        if not (isinstance(r, list) and len(r) == 4 and all(isinstance(v, int) for v in r)):
            return None
        rect = QRect(*r)
        if rect.width() < MIN_W or rect.height() < MIN_H:
            return None
        # 모니터 구성이 바뀌어 화면 밖이 됐으면 무시 (제목 줄이 보이는 화면이 있어야 다시 옮길 수 있다)
        title = QPoint(rect.center().x(), rect.top() + 10)
        if not any(s.geometry().contains(title) for s in QGuiApplication.screens()):
            return None
        return rect

    def _place(self) -> None:
        rect = self._saved_rect()
        if rect is None:
            screens = QGuiApplication.screens()
            idx = self.settings.monitor_index
            screen = screens[idx] if 0 <= idx < len(screens) else QGuiApplication.primaryScreen()
            rect = self._default_rect(screen.geometry())
        self._placing = True
        try:
            self.setGeometry(rect)
        finally:
            self._placing = False

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if not self._placing and self.isVisible():
            self._save_timer.start()

    def _apply_win_styles(self) -> None:
        if os.name != "nt" or self._win_styled:
            return
        try:
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
            self._win_styled = True
        except Exception:
            pass


class InlineReplay(_ReplayPlayer, QWidget):
    """앱 창 안에서 재생하는 데스 리플레이. 창을 앞으로 가져오거나 포커스를 바꾸지 않는다."""

    closed = Signal()

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        title = QLabel("데스 리플레이")
        title.setStyleSheet("background: transparent; color: white; padding: 6px 10px; font-size: 15px; font-weight: 600;")
        self.btn_close = QPushButton("닫기")
        self.btn_close.setToolTip("조합 화면으로 돌아가기")
        self.btn_close.clicked.connect(self.finish)
        header = QWidget()
        header.setObjectName("replayHeader")
        header.setStyleSheet("#replayHeader { background: #b03a3a; }")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(0, 0, 6, 0)
        hl.addWidget(title, 1)
        hl.addWidget(self.btn_close)
        controls, cl = self._build_player(settings)
        cl.setContentsMargins(4, 4, 4, 4)
        self.btn_play.setFixedWidth(44)  # 앱 단추는 여백이 넓어 좁으면 그림이 잘린다
        self.video.setMinimumSize(320, 180)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(header)
        layout.addWidget(self.video, 1)
        layout.addWidget(controls)

    def play_clip(self, path: str, seek: float, length: float) -> None:
        self._load_clip(path, seek, length)
        self.player.play()

    def finish(self) -> None:
        self._unload_clip()
        self.closed.emit()
