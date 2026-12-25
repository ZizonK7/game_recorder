"""밴픽 상황을 글로 옮긴다 (LLM 이나 메신저에 붙여 넣는 용도). 화면에 보이는 정보만 쓰고 소환사 이름은 넣지 않는다."""

from __future__ import annotations

from .advisor import Advice, Reason, Suggestion, team_shape
from .builds import ABOVE, Build, Choice, Option
from .draft import MINE, NO_BAN, TEAM_SIZE, THEIRS, ChampionCatalog, Draft, Slot
from .draft_model import DraftModel

POSITIONS = {"top": "탑", "jungle": "정글", "middle": "미드", "bottom": "원딜", "utility": "서폿"}
TEAMS = {MINE: "우리 팀", THEIRS: "상대 팀"}
ACTIONS = {"ban": "밴", "pick": "픽"}
REASONS = {"base": "챔피언 자체", "shape": "조합 규칙", "lane": "맞상대", "cross": "상대", "ally": "아군"}
SLOTS = {"rune": "핵심 룬", "start": "시작 아이템", "boots": "신발", "first": "첫 아이템", "second": "둘째 아이템"}
CONTEXTS = {"vs_frontline": "상대에 근접 챔피언이 많을 때", "vs_ranged": "상대가 원거리 위주일 때",
            "vs_laner_melee": "맞상대가 근접일 때", "vs_laner_ranged": "맞상대가 원거리일 때",
            "vs_ad": "상대 피해가 물리 위주일 때", "vs_ap_cc": "상대에 마법 피해나 군중 제어가 많을 때",
            "vs_tanks": "상대에 탱커가 둘 이상일 때"}


def draft_text(d: Draft, catalog: ChampionCatalog, advice: Advice | None = None, model: DraftModel | None = None,
               live: bool = False, time_left: float = 0.0, title: str = "", build: Build | None = None,
               item_name=None) -> str:
    """item_name(kind, id) 은 룬/아이템 이름을 주는 함수 (없으면 번호로 적는다)."""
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

    def reason(r: Reason) -> str:
        who = f" {name(r.champion)}" if r.champion else ""
        return f"{REASONS.get(r.kind, r.kind)}{who} {r.points:+.1f}%p"

    def suggestion(s: Suggestion) -> str:
        parts = [record(s)] + ([f"모델 예상 승률 {s.model:.1%}"] if s.model is not None else [])
        if s.why:
            parts.append("근거: " + " / ".join(reason(r) for r in s.why))
        if 0 < s.games < 100:
            parts.append(f"기준 티어 표본 {s.games}판으로 적음")
        return ", ".join(parts)

    def thing(c: Choice, id_: int) -> str:
        return item_name("perk" if c.slot == "rune" else "item", id_) if item_name else f"#{id_}"

    def option(c: Choice, o: Option) -> str:
        if o.tag == "ref":
            return f"{thing(c, o.id)} [정석, {o.share:.0%}가 고름, {o.games:,}판]"
        verdict = "높은 쪽" if o.tag in ABOVE else "낮은 쪽" if o.tag == "worse" else "비슷"
        gain, lo, hi = (f"{round(x, 1) + 0.0:+.1f}" for x in (o.gain, o.lo, o.hi))  # -0.0 은 +0.0 으로
        return f"{thing(c, o.id)} [{verdict} {gain}%p, 80% 구간 {lo}~{hi}, {o.games:,}판]"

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
            auc = getattr(model, "auc", 0.0)
            out += ["", f"※ 모델 예상 승률은 우리 팀이 이길 확률이다. {model.tier} {model.games:,}판({model.patches}) 기준이고 "
                        + (f"검증 AUC {auc:.3f}로 " if auc else "") + "예측력이 약해서 후보끼리 비교하는 데만 쓴다."]
            if any(s.why for s in (advice.current, *advice.favorites, *advice.model_picks) if s):
                out.append("※ 근거의 %p는 그 항이 예상 승률을 움직인 어림값이다 (챔피언 자체는 그 포지션 평균과 견준 것).")
    if build and build.choices:
        out += ["", f"## 룬 · 아이템: 정석과 견준 승률 ({build.choice_source})"]
        for c in build.shown_choices():
            head = SLOTS[c.slot] + (f" ({thing(c, c.after)} 다음)" if c.after else "")
            head += f" · {CONTEXTS.get(c.context, c.context)}" if c.context else ""
            out.append(f"- {head}: " + " / ".join(option(c, o) for o in c.options))
        out.append("※ 정석은 가장 많이 고르는 것이다. %p는 골드 차이나 상대 조합 같은 조건을 맞춘 뒤 정석과의 승률 차이를 "
                   "추정한 값이고, 표본이 적을수록 0 쪽으로 당겨 두었다. 구간이 0을 걸치면 차이가 있다고 말하기 어렵다.")
    return "\n".join(out) + "\n"
