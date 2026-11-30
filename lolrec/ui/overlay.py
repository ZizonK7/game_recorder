"""죽었을 때 게임 위에 뜨는 즉시 리플레이 창.

  * 죽으면 자동으로 떠서 재생한다. 창은 끌어서 옮기고 오른쪽 아래 모서리로 크기를 바꿀 수 있으며,
    옮긴 위치/크기는 기억한다 (상점 등 게임 UI 를 가리면 치워 둘 수 있게).
  * 재생바로 리플레이 구간 안에서 원하는 시점으로 옮기고, 일시정지/다시 재생할 수 있다.
  * 항상 위, 테두리 없음, 포커스를 가져가지 않음(WS_EX_NOACTIVATE) -> 창을 눌러도 키보드 입력은 게임으로 간다
  * 화면 캡처에서 제외(WDA_EXCLUDEFROMCAPTURE) -> 리플레이 창이 녹화 영상에 찍히지 않음
  * 테두리 없는 창 모드에서 보인다. 전체 화면(독점) 모드에서는 게임이 화면을 독점해서 보이지 않는다.
"""

from __future__ import annotations

import ctypes
import logging
import os

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, QUrl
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

MIN_W, MIN_H = 240, 170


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
        self.setCursor(Qt.SizeAllCursor)
        self.setToolTip("끌어서 옮기기")

    def mousePressEvent(self, e: QMouseEvent):
        if e.button() == Qt.LeftButton:
            self._grab = e.globalPosition().toPoint() - self.overlay.frameGeometry().topLeft()

    def mouseMoveEvent(self, e: QMouseEvent):
        if self._grab is not None:
            self.overlay.move(e.globalPosition().toPoint() - self._grab)

    def mouseReleaseEvent(self, e: QMouseEvent):
        if self._grab is not None:
            self._grab = None
            self.overlay.remember_geometry()


class ReplayOverlay(QWidget):
    def __init__(self, settings: Settings):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus)
        self.settings = settings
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
        self.btn_close = QPushButton("✕")
        self.btn_close.setToolTip("닫기")
        self.btn_close.clicked.connect(self.finish)
        header = QWidget()
        header.setStyleSheet("background: #b03a3a;")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(0)
        hl.addWidget(self.label, 1)
        hl.addWidget(self.btn_close)

        self.video = QVideoWidget(self)
        self.video.setStyleSheet("border: 0;")

        # 컨트롤: 재생/정지 + 재생바 + 시간 + 크기 조절 손잡이
        self.btn_play = QPushButton("❚❚")
        self.btn_play.setFixedWidth(34)
        self.btn_play.clicked.connect(self.toggle_play)
        self.slider = SeekSlider(Qt.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.sliderMoved.connect(self._on_slider_moved)
        self.slider.sliderReleased.connect(lambda: self._on_slider_moved(self.slider.value()))
        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setStyleSheet("color: #ddd; padding: 0 4px;")
        grip = QSizeGrip(self)
        grip.setToolTip("끌어서 크기 조절")
        controls = QWidget()
        controls.setStyleSheet("background: #1b1b1b;")
        cl = QHBoxLayout(controls)
        cl.setContentsMargins(2, 2, 0, 2)
        cl.setSpacing(4)
        cl.addWidget(self.btn_play)
        cl.addWidget(self.slider, 1)
        cl.addWidget(self.time_label)
        cl.addWidget(grip, 0, Qt.AlignBottom | Qt.AlignRight)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(0)
        layout.addWidget(header)
        layout.addWidget(self.video, 1)
        layout.addWidget(controls)
        self._chrome_h = header.sizeHint().height() + controls.sizeHint().height() + 4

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
        self._placing = False
        self._win_styled = False
        # 모서리로 크기를 바꾸는 동안 매번 저장하지 않도록 잠깐 모았다가 저장
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self.remember_geometry)

    # ------------------------------------------------------------------ public
    def play_clip(self, path: str, seek: float, length: float) -> None:
        self._start = max(0.0, seek)
        self._end = self._start + max(0.0, length)
        self.slider.setRange(0, int((self._end - self._start) * 1000))
        self.slider.setValue(0)
        self._update_time(0.0)
        if not self.isVisible():
            self._place()
        self.audio.setVolume(self.settings.replay_volume)
        self._pending_seek = self._start
        self.player.setSource(QUrl.fromLocalFile(path))
        self.show()
        self._apply_win_styles()
        self.player.play()

    def finish(self) -> None:
        self._save_timer.stop()
        self.player.stop()
        self.player.setSource(QUrl())
        self._pending_seek = None
        self.hide()

    def toggle_play(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            return
        if self.player.position() / 1000.0 >= self._end - 0.05:
            self._seek(0.0)  # 끝까지 봤으면 처음부터
        self.player.play()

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
