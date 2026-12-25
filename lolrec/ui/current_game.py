"""현재 게임 탭: 밴픽 -> 게임 중 -> 데스 리플레이 -> 게임 끝을 한자리에서 보여준다.

  밴픽    : 밴픽 화면만 (draft_view)
  게임 중 : 양 팀 조합 + 옆 칸(BuildPanel: 추천 룬/아이템, 내가 산 것)
  죽었을 때: 조합 자리에서 리플레이. 옆 칸은 그대로
  게임 끝 : 조합과 내가 산 아이템 순서. 다음 밴픽이 시작될 때까지 남는다
"""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QStackedWidget, QWidget

from ..activity import ActivityLog, DraftLog
from ..advisor import Advisor
from ..draft import ChampionCatalog, Draft
from ..items import ItemCatalog
from ..live_game import LiveGame
from .build_cards import BuildPanel
from .draft_view import DraftView
from .overlay import InlineReplay


class CurrentGame(QWidget):
    def __init__(self, catalog: ChampionCatalog, items: ItemCatalog, advisor: Advisor, replay: InlineReplay,
                 activity: ActivityLog, parent=None):
        super().__init__(parent)
        self.advisor, self.activity, self.replay = advisor, activity, replay
        self.draft_view = DraftView(catalog, advisor, items)
        self.draft_view.empty_text = "밴픽이나 게임이 시작되면 여기에 보입니다"
        self.panel = BuildPanel(catalog, items)
        self.panel.hide()
        self.in_game = False
        self._draft_log = DraftLog(activity)
        self.stage = QStackedWidget()
        self.stage.addWidget(self.draft_view)
        self.stage.addWidget(replay)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.stage, 10)
        layout.addWidget(self.panel, 3)
        replay.closed.connect(lambda: self.stage.setCurrentWidget(self.draft_view))

    # ------------------------------------------------------------------ 밴픽
    def set_draft(self, draft: Draft) -> bool:
        """진행 중인 밴픽. 새로 시작된 밴픽이면 True."""
        view = self.draft_view
        new = not view.live
        if new:
            self.activity.begin()
            self._draft_log.reset()
            model = self.advisor.model
            self.activity.add("draft_start", model={"tier": model.tier, "patches": model.patches, "games": model.games}
                              if model else None)
            self.in_game = False
            self.panel.hide()
        view.set_draft(draft, live=True)
        self._draft_log.update(draft, view.advice, view.build)
        return new

    def end_draft(self, started: bool) -> None:
        self.activity.add("draft_end", started=started)
        if started:
            self.draft_view.set_live(False)
            if not self.in_game:  # 게임 정보가 먼저 왔으면 이미 들어와 있다
                self._enter_game()
        else:
            self.activity.end()
            self.draft_view.set_draft(None, empty_text="밴픽이 취소되었습니다. 다시 시작되면 여기에 보입니다")

    # ------------------------------------------------------------------ 게임
    def _enter_game(self) -> None:
        """추천은 이때 정하고 게임이 끝날 때까지 바꾸지 않는다."""
        self.in_game = True
        build = self.draft_view.build
        self.panel.reset(build)
        self.panel.show()
        self.activity.add("build", build=build.as_dict() if build and build.has_data else None)

    def set_game(self, game: LiveGame) -> None:
        view = self.draft_view
        first = not self.in_game or self.panel.game is None
        if first:
            if not self.activity.session:
                self.activity.begin()
            if not game.matches(view.draft):
                # 밴픽을 못 봤거나 (게임 도중 앱을 켬, 연습 모드) 마지막에 챔피언을 바꿨으면 실제 게임을 따른다
                view.set_draft(game.draft(view.draft if self.in_game or view.live else None))
                self._enter_game()
            elif not self.in_game:
                view.set_live(False)
                self._enter_game()
            self.activity.add("game", champion=game.champion, position=game.position, runes=game.runes,
                              time=round(game.time, 1), mine=[[s.champion, s.position] for s in game.mine],
                              theirs=[[s.champion, s.position] for s in game.theirs])
        self.panel.set_game(game)

    def end_game(self) -> None:
        if self.draft_view.live:
            return  # 끝난 것을 알아채기 전에 다음 밴픽이 시작됨
        if self.in_game:
            self.in_game = False
            self.activity.add("game_end")
            self.panel.set_ended()
        self.activity.end()

    # ------------------------------------------------------------------ 리플레이
    def play_replay(self, path: str, seek: float, length: float) -> None:
        self.stage.setCurrentWidget(self.replay)
        self.replay.play_clip(path, seek, length)
        self.activity.add("replay", length=round(length, 1))

    def reload_assets(self) -> None:
        self.draft_view.reload_assets()
        self.panel.reload_assets()
