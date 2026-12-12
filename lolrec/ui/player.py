"""녹화 재생 화면: 영상 + 이벤트 재생바 + 이벤트 목록."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
    QSlider, QSplitter, QVBoxLayout, QWidget,
)

from ..events import DEFAULT_VISIBLE, EVENT_TYPES, GameEvent, load_events
from ..paths import ffmpeg_path
from ..recorder.ffmpeg import probe_stream_durations
from .timeline import TimelineBar, fmt_time

FILTER_COLUMNS = 4  # 이벤트 종류 필터 한 줄에 몇 개
# 영상 트랙이 소리보다 이만큼(초) 넘게 짧으면 화면 캡처가 끊긴 녹화로 본다
VIDEO_CUT_SECONDS = 3.0


def _dot_icon(color: str) -> QIcon:
    pm = QPixmap(12, 12)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(color))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(1, 1, 10, 10, 3, 3)
    p.end()
    return QIcon(pm)


class PlayerView(QWidget):
    status = Signal(str)
    _video_end_found = Signal(str, float)  # 영상 파일, 화면이 끝나는 위치(초)

    def __init__(self, seek_lead: float = 5.0, parent=None):
        super().__init__(parent)
        self.seek_lead = seek_lead
        self.events: list[GameEvent] = []
        self.visible: set[str] = set(DEFAULT_VISIBLE)
        # 마지막으로 옮긴 위치(초)와 시각. 옮긴 직후 영상이 잠깐 보내는 이전 위치로 재생바가 되돌아가지 않게
        self._seek_target: tuple[float, float] | None = None

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.8)
        self.player.setAudioOutput(self.audio)
        self.video = QVideoWidget(self)
        self.video.setMinimumSize(320, 180)
        self.video.setStyleSheet("background: black;")
        self.player.setVideoOutput(self.video)

        self.title = QLabel("녹화를 선택하세요")
        self.title.setStyleSheet("font-size: 15px; font-weight: 600;")
        # 예전 버전에서 화면 캡처가 끊겨 소리만 녹화된 영상: 그 구간에서는 화면이 멈춰 있는 이유를 알린다
        self._source = ""
        self._video_end: float | None = None
        self._video_end_found.connect(self._on_video_end_found)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet("color: #f0b429;")
        self.notice.hide()

        self.timeline = TimelineBar(self)
        self.timeline.seek_requested.connect(self.seek)
        self.timeline.event_clicked.connect(self.jump_to_event)

        # 컨트롤
        self.btn_play = QPushButton("▶")
        self.btn_play.setFixedWidth(44)
        self.btn_play.clicked.connect(self.toggle_play)
        self.btn_prev = QPushButton("◀ 이전")
        self.btn_prev.setToolTip("이전 이벤트로 이동 (,)")
        self.btn_prev.clicked.connect(lambda: self.step_event(-1))
        self.btn_next = QPushButton("다음 ▶")
        self.btn_next.setToolTip("다음 이벤트로 이동 (.)")
        self.btn_next.clicked.connect(lambda: self.step_event(1))
        self.btn_back = QPushButton("-5초")
        self.btn_back.clicked.connect(lambda: self.seek(self.current() - 5))
        self.btn_fwd = QPushButton("+5초")
        self.btn_fwd.clicked.connect(lambda: self.seek(self.current() + 5))
        self.speed = QComboBox()
        for s in ("0.25x", "0.5x", "1x", "1.5x", "2x", "4x"):
            self.speed.addItem(s)
        self.speed.setCurrentText("1x")
        self.speed.currentTextChanged.connect(lambda t: self.player.setPlaybackRate(float(t[:-1])))
        self.volume = QSlider(Qt.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(80)
        self.volume.setFixedWidth(90)
        self.volume.setToolTip("볼륨")
        self.volume.valueChanged.connect(lambda v: self.audio.setVolume(v / 100))
        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setObjectName("muted")
        self.btn_events = QPushButton("이벤트 ▸")
        self.btn_events.setCheckable(True)
        self.btn_events.setChecked(True)
        self.btn_events.setToolTip("오른쪽 이벤트 목록 보이기/숨기기 (작은 화면에서는 숨기면 영상이 커집니다)")
        self.btn_events.toggled.connect(self.set_event_panel_visible)

        # 컨트롤은 두 줄: 재생/탐색/볼륨 + 이벤트 이동/속도/이벤트 패널 (작은 화면에서도 창 폭을 넓히지 않게)
        row1 = QHBoxLayout()
        for w in (self.btn_play, self.btn_back, self.btn_fwd):
            row1.addWidget(w)
        row1.addWidget(self.time_label)
        row1.addStretch()
        row1.addWidget(QLabel("🔊"))
        row1.addWidget(self.volume)
        row2 = QHBoxLayout()
        row2.addWidget(self.btn_prev)
        row2.addWidget(self.btn_next)
        row2.addSpacing(8)
        row2.addWidget(QLabel("속도"))
        row2.addWidget(self.speed)
        row2.addStretch()
        row2.addWidget(self.btn_events)
        controls = QVBoxLayout()
        controls.setSpacing(4)
        controls.addLayout(row1)
        controls.addLayout(row2)

        # 이벤트 종류 필터
        filters = QGridLayout()
        filters.setHorizontalSpacing(14)
        self.checks: dict[str, QCheckBox] = {}
        for i, (etype, (name, color)) in enumerate(EVENT_TYPES.items()):
            cb = QCheckBox(name)
            cb.setChecked(etype in self.visible)
            cb.setStyleSheet(f"QCheckBox::indicator {{ border: 1px solid {color}; border-radius: 3px; }}"
                             f"QCheckBox::indicator:checked {{ background: {color}; }}")
            cb.toggled.connect(self._filters_changed)
            self.checks[etype] = cb
            filters.addWidget(cb, i // FILTER_COLUMNS, i % FILTER_COLUMNS)

        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(self.title)
        lv.addWidget(self.notice)
        lv.addWidget(self.video, 1)
        lv.addWidget(self.timeline)
        lv.addLayout(controls)
        lv.addLayout(filters)

        self.event_list = QListWidget()
        self.event_list.setMinimumWidth(200)
        self.event_list.itemActivated.connect(lambda it: self.jump_to_event(it.data(Qt.UserRole)))
        self.event_list.itemClicked.connect(lambda it: self.jump_to_event(it.data(Qt.UserRole)))
        right = QWidget()
        self.event_panel = right
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(QLabel("이벤트"))
        rv.addWidget(self.event_list)

        split = QSplitter(Qt.Horizontal)
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(0, 4)
        split.setStretchFactor(1, 1)
        split.setCollapsible(0, False)
        split.setSizes([900, 280])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(split)

        self.player.positionChanged.connect(self._on_position)
        self.player.durationChanged.connect(self._on_duration)
        self.player.playbackStateChanged.connect(self._on_state)

        # 단축키: 스페이스 재생/정지, 좌우 5초, 쉼표/마침표 이벤트 이동
        for key, fn in (("Space", self.toggle_play), ("Left", lambda: self.seek(self.current() - 5)),
                        ("Right", lambda: self.seek(self.current() + 5)), (",", lambda: self.step_event(-1)),
                        (".", lambda: self.step_event(1))):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)

    def set_event_panel_visible(self, visible: bool) -> None:
        self.event_panel.setVisible(visible)
        self.btn_events.setText("이벤트 ▸" if visible else "◂ 이벤트")
        if self.btn_events.isChecked() != visible:
            self.btn_events.setChecked(visible)

    # ------------------------------------------------------------------ loading
    def load(self, video: Path | None, events_file: Path | None, title: str) -> None:
        self.player.stop()
        self.title.setText(title)
        self.events = []
        if events_file and events_file.exists():
            self.events, _, _ = load_events(events_file)
        self.events = sorted((e for e in self.events if e.video_time is not None), key=lambda e: e.video_time)
        self.timeline.set_events(self.events, self.visible)
        self._fill_list()
        self._source, self._video_end = str(video) if video else "", None
        self.notice.hide()
        if video and video.exists():
            self.player.setSource(QUrl.fromLocalFile(str(video)))
            self.player.pause()  # 첫 프레임 표시
            self._probe_video_end(video)
        else:
            self.player.setSource(QUrl())
            self.timeline.set_duration(0)

    def _probe_video_end(self, video: Path) -> None:
        ffmpeg = ffmpeg_path()
        if ffmpeg is None:
            return

        def work():
            d = probe_stream_durations(ffmpeg, video)
            v, a = d.get("video"), d.get("audio")
            if v is not None and a is not None and a - v > VIDEO_CUT_SECONDS:
                self._video_end_found.emit(str(video), v)

        threading.Thread(target=work, daemon=True, name="probe-video").start()

    def _on_video_end_found(self, source: str, end: float) -> None:
        if source == self._source:
            self._video_end = end
            self._update_notice(self.current())

    def _update_notice(self, sec: float) -> None:
        cut = self._video_end is not None and sec >= self._video_end - 0.5
        if cut:
            self.notice.setText(f"⚠ 이 녹화는 {fmt_time(self._video_end)} 이후 화면이 녹화되지 않았습니다 "
                                "(녹화 중 화면 캡처가 끊김). 소리만 재생됩니다.")
        self.notice.setVisible(cut)

    def reload_events(self, events_file: Path | None, title: str) -> None:
        """재생 위치/상태는 그대로 두고 제목과 이벤트만 다시 읽는다 (타임라인 이벤트 추가 등)."""
        self.title.setText(title)
        events = load_events(events_file)[0] if events_file and events_file.exists() else []
        self.events = sorted((e for e in events if e.video_time is not None), key=lambda e: e.video_time)
        self.timeline.set_events(self.events, self.visible)
        self._fill_list()

    def unload(self) -> None:
        self.player.stop()
        self.player.setSource(QUrl())
        self._source, self._video_end = "", None
        self.notice.hide()

    def _fill_list(self) -> None:
        self.event_list.clear()
        for e in self.events:
            if e.type not in self.visible:
                continue
            color = EVENT_TYPES.get(e.type, ("", "#888"))[1]
            item = QListWidgetItem(f"{fmt_time(e.video_time or 0)}   {e.label}")
            item.setData(Qt.UserRole, e)
            item.setForeground(QColor("#ffffff"))
            item.setIcon(_dot_icon(color))
            self.event_list.addItem(item)

    def _filters_changed(self) -> None:
        self.visible = {t for t, cb in self.checks.items() if cb.isChecked()}
        self.timeline.set_visible_types(self.visible)
        self._fill_list()

    # ------------------------------------------------------------------ playback
    def current(self) -> float:
        return self.player.position() / 1000.0

    def seek(self, sec: float) -> None:
        dur = self.player.duration() / 1000.0
        sec = max(0.0, min(sec, dur if dur > 0 else sec))
        self._seek_target = (sec, time.monotonic())
        self.timeline.set_position(sec)
        if self._video_end is not None:
            self._update_notice(sec)
        self.player.setPosition(int(sec * 1000))

    def jump_to_event(self, e: GameEvent | None) -> None:
        if e is None or e.video_time is None:
            return
        self.seek(e.video_time - self.seek_lead)
        self.player.play()

    def step_event(self, direction: int) -> None:
        shown = sorted((e for e in self.events if e.type in self.visible), key=lambda e: e.video_time or 0)
        if not shown:
            return
        # 이벤트로 점프하면 lead 만큼 앞에서 재생되므로 기준 위치를 보정
        now = self.current() + self.seek_lead
        if direction > 0:
            nxt = next((e for e in shown if (e.video_time or 0) > now + 0.5), None)
        else:
            nxt = next((e for e in reversed(shown) if (e.video_time or 0) < now - 1.0), None)
        if nxt:
            self.jump_to_event(nxt)

    def toggle_play(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _on_position(self, ms: int) -> None:
        if self._seek_target is not None:
            target, at = self._seek_target
            if abs(ms / 1000.0 - target) <= 1.5 or time.monotonic() - at > 1.0:
                self._seek_target = None
            else:
                return  # 아직 옮기기 전 위치
        self.timeline.set_position(ms / 1000.0)
        if self._video_end is not None:
            self._update_notice(ms / 1000.0)
        self.time_label.setText(f"{fmt_time(ms / 1000)} / {fmt_time(self.player.duration() / 1000)}")

    def _on_duration(self, ms: int) -> None:
        self.timeline.set_duration(ms / 1000.0)

    def _on_state(self, state) -> None:
        self.btn_play.setText("❚❚" if state == QMediaPlayer.PlayingState else "▶")
