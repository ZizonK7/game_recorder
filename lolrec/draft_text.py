"""밴픽 상황을 글로 옮긴다 (LLM 이나 메신저에 붙여 넣는 용도). 화면에 보이는 정보만 쓰고 소환사 이름은 넣지 않는다."""

from __future__ import annotations

from .advisor import Advice, Suggestion, team_shape
from .draft import MINE, NO_BAN, TEAM_SIZE, THEIRS, ChampionCatalog, Draft, Slot
from .draft_model import DraftModel

POSITIONS = {"top": "탑", "jungle": "정글", "middle": "미드", "bottom": "원딜", "utility": "서폿"}
TEAMS = {MINE: "우리 팀", THEIRS: "상대 팀"}
ACTIONS = {"ban": "밴", "pick": "픽"}


def draft_text(d: Draft, catalog: ChampionCatalog, advice: Advice | None = None, model: DraftModel | None = None,
               live: bool = False, time_left: float = 0.0, title: str = "") -> str:
    def name(champ: int) -> str:
        ko, en = catalog.name(champ), catalog.english(champ)
        return ko if ko == en else f"{ko}({en})"

    def slot_line(s: Slot) -> str:
        if s.champion <= 0:
            state = f"{ACTIONS[s.active]} 고르는 중" if live and s.active else "아직 안 고름" if live else "기록 없음"
        elif s.locked or not live:
            state = f"{name(s.champion)}" + (f" ({s.order}번째 픽)" if s.order else "")
        else:
            state = f"{name(s.champion)} ({'고르는 중' if s.active == 'pick' else '예정'}, 확정 아님)"
        if live and s.turn and not s.locked:
            state += f", {s.turn}번째 픽 차례"
        who = " · ".join(x for x in (POSITIONS.get(s.position, ""), "나" if s.is_me else "") if x)
        return f"- {who}: {state}" if who else f"- {state}"

    def record(s: Suggestion) -> str:
        t = s.record
        return f"내 전적 {t.wins}승 {t.games - t.wins}패 ({t.rate:.0%})" if t.games else "내 전적 없음"

    def suggestion(s: Suggestion) -> str:
        return ", ".join([record(s)] + ([f"모델 예상 승률 {s.model:.1%}"] if s.model is not None else []))

    out = ["[리그 오브 레전드 밴픽 상황]"]
    if live:
        now = [f"{ACTIONS[d.acting_type]} 단계"] if d.acting_type else []
        if d.acting:
            now.append("지금 차례: " + ", ".join(TEAMS[t] for t in (MINE, THEIRS) if t in d.acting)
                       + (" (나 포함)" if d.me and d.me.active else ""))
        if d.time_total:
            now.append(f"남은 시간 {int(time_left + 0.99)}초")
        out.append("진행 중" + "".join(f" · {x}" for x in now))
    else:
        out.append("끝난 밴픽" + (f" · {title}" if title else ""))

    for team, slots, bans in ((MINE, d.mine, d.my_bans), (THEIRS, d.theirs, d.their_bans)):
        out += ["", f"## {TEAMS[team]}"]
        shown = [s for s in slots if team == MINE or s.champion > 0]
        out += [slot_line(s) for s in shown]
        hidden = max(len(slots), TEAM_SIZE if d.my_bans or d.their_bans else 0) - len(shown)
        if hidden > 0:
            out.append(f"- 나머지 {hidden}명: " + ("아직 안 고름" if live else "기록 없음"))
        if d.my_bans or d.their_bans:
            done = [name(b) if b > 0 else "노밴" for b in bans if b > 0 or b == NO_BAN]
            left = sum(1 for b in bans if b == 0)
            if left:
                done.append(f"아직 공개 안 됨 {left}개")
            out.append("- 밴: " + (", ".join(done) or "아직 없음"))
        shape = team_shape([s.champion for s in slots if s.locked], catalog.traits)
        if shape.known:
            total = shape.physical + shape.magic
            out.append(f"- 확정된 조합: 물리 {shape.physical / total:.0%} / 마법 {shape.magic / total:.0%}, "
                       f"앞라인 {shape.tanks}명, 강한 군중 제어 {shape.control}명")

    if advice:
        me = POSITIONS.get(d.me.position, "") if d.me else ""
        if advice.current:
            out += ["", "## 내 챔피언", f"- {name(advice.current.champion)}: {suggestion(advice.current)}"]
        if live:
            for head, cards in (("내가 자주 하는 챔피언", advice.favorites), ("승률 모델이 높게 보는 챔피언", advice.model_picks)):
                if cards:
                    out += ["", f"## {head}" + (f" ({me})" if me else "")]
                    out += [f"- {name(s.champion)}: {suggestion(s)}" for s in cards]
        if model and any(s.model is not None for s in (advice.current, *advice.favorites, *advice.model_picks) if s):
            out += ["", f"※ 모델 예상 승률은 우리 팀이 이길 확률이다. {model.tier} {model.games:,}판({model.patches}) 기준이고 "
                        "예측력이 약해서 후보끼리 비교하는 데만 쓴다."]
    return "\n".join(out) + "\n"
