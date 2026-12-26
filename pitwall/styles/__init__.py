"""Dialogue style registry for GRIDMIND.

Each style changes *how* the engineer speaks (cadence, structure, tone and
terminology), never *what* is true or allowed. Rule baselines, telemetry fact
boundaries, the direct-question guarantee and deterministic output guardrails
remain in force regardless of which style the user selects.

Adding a new style later only requires registering one DialogueStyle instance
in STYLE_REGISTRY; the /styles page renders dynamically from it.
"""
from __future__ import annotations

from typing import Any

from .base import DialogueStyle
from .default import DEFAULT_STYLE
from .adami_ferrari import ADAMI_FERRARI_STYLE
from .adami_ferrari_en import ADAMI_FERRARI_EN_STYLE
from .bono_mercedes import BONO_MERCEDES_STYLE
from .bono_mercedes_en import BONO_MERCEDES_EN_STYLE
from .bozzi_ferrari import BOZZI_FERRARI_STYLE
from .bozzi_ferrari_en import BOZZI_FERRARI_EN_STYLE
from ..driver_names import redact_original_driver_names
from .gp_audio_replay import GP_AUDIO_REPLAY_STYLE
from .gp_lambiase import GP_LAMBIASE_STYLE
from .gp_lambiase_en import GP_LAMBIASE_EN_STYLE
from .marcus_mercedes import MARCUS_MERCEDES_STYLE
from .marcus_mercedes_en import MARCUS_MERCEDES_EN_STYLE
from .original_english import ORIGINAL_ENGLISH_STYLE
from .santi_ferrari import SANTI_FERRARI_STYLE
from .santi_ferrari_en import SANTI_FERRARI_EN_STYLE
from .will_joseph import WILL_JOSEPH_STYLE
from .will_joseph_en import WILL_JOSEPH_EN_STYLE
from .tom_stallard import TOM_STALLARD_STYLE
from .tom_stallard_en import TOM_STALLARD_EN_STYLE
from .radio_replays import (
    ADAMI_AUDIO_REPLAY_STYLE,
    BONO_AUDIO_REPLAY_STYLE,
    BOZZI_AUDIO_REPLAY_STYLE,
    MARCUS_AUDIO_REPLAY_STYLE,
    SANTI_AUDIO_REPLAY_STYLE,
)

DEFAULT_STYLE_ID = "default"

STYLE_REGISTRY: dict[str, DialogueStyle] = {
    s.id: s for s in (
        DEFAULT_STYLE,
        GP_LAMBIASE_STYLE,
        GP_LAMBIASE_EN_STYLE,
        GP_AUDIO_REPLAY_STYLE,
        MARCUS_MERCEDES_STYLE,
        MARCUS_MERCEDES_EN_STYLE,
        MARCUS_AUDIO_REPLAY_STYLE,
        BONO_MERCEDES_STYLE,
        BONO_MERCEDES_EN_STYLE,
        BONO_AUDIO_REPLAY_STYLE,
        ADAMI_FERRARI_STYLE,
        ADAMI_FERRARI_EN_STYLE,
        ADAMI_AUDIO_REPLAY_STYLE,
        BOZZI_FERRARI_STYLE,
        BOZZI_FERRARI_EN_STYLE,
        BOZZI_AUDIO_REPLAY_STYLE,
        SANTI_FERRARI_STYLE,
        SANTI_FERRARI_EN_STYLE,
        SANTI_AUDIO_REPLAY_STYLE,
        WILL_JOSEPH_STYLE,
        WILL_JOSEPH_EN_STYLE,
        TOM_STALLARD_STYLE,
        TOM_STALLARD_EN_STYLE,
        ORIGINAL_ENGLISH_STYLE,
    )
}


def normalize_style_id(value: Any) -> str:
    key = str(value or "").strip()
    return key if key in STYLE_REGISTRY else DEFAULT_STYLE_ID


def get_style(style_id: Any) -> DialogueStyle:
    return STYLE_REGISTRY[normalize_style_id(style_id)]


def style_output_language(style_id: Any) -> str:
    """Language of everything the selected engineer says: ``"en"`` or ``"zh"``.

    Every native-English TTS style (``kind="english_original"`` / ``*_en``) and
    every original-voice replay pack (``kind="gp_audio_replay"``) is English.
    Chinese-voice styles keep Chinese. Local rule announcements and rule-guard
    fallbacks must follow this same answer so one radio turn never mixes languages.
    """
    st = get_style(style_id)
    if st.kind in {"english_original", "gp_audio_replay"} or st.id.endswith("_en"):
        return "en"
    return "zh"


def is_english_style(style_id: Any) -> bool:
    return style_output_language(style_id) == "en"


def list_styles_public() -> list[dict[str, Any]]:
    return [s.to_public_dict() for s in STYLE_REGISTRY.values()]


def style_short_label(style_id: Any) -> str:
    st = get_style(style_id)
    return st.short_label or st.name


def _score_exemplar(ex: dict[str, Any], query: str, scene: str) -> float:
    kws = [str(k).lower() for k in ex.get("keywords", ())]
    q = query.lower()
    score = sum(2.0 if len(k) >= 2 else 1.0 for k in kws if k in q)
    ex_scene = str(ex.get("scene", "")).lower()
    if scene and ex_scene == scene.lower():
        score += 4.0
    # Slight boost for signature high-value scenes when query is generic
    if not query.strip() and ex.get("featured"):
        score += 3.0
    return score


def _detect_scene(query: str, snapshot: dict[str, Any] | None = None) -> str:
    low = query.lower()
    if any(k in low for k in ("排位", "q3", "q2", "q1", "飞驰圈", "出场圈", "qualifying", "out lap", "flying lap", "pole lap")):
        return "qualifying"
    if any(k in low for k in ("安全车", "vsc", "红旗", "safety car", "red flag", "virtual safety")):
        return "sc_vsc"
    if any(k in low for k in ("碰撞", "撞了", "失误", "锁死", "冲出", "打滑", "spin", "撞车", "crash", "contact", "lock-up", "forced me off", "went wide")):
        return "mistake_contact"
    if any(k in low for k in ("进站", "box", "undercut", "overcut", "换胎", "窗口", "pit window", "pit stop", "pit now", "box this")):
        return "pit_strategy"
    if any(k in low for k in ("轮胎", "衰减", "磨损", "抓地", "温度", "tyre", "tire", "deg", "graining")):
        return "tyre_management"
    if any(k in low for k in ("雨", "湿地", "全雨", "半雨", "rain", "drops", "wet track")):
        return "wet_weather"
    if any(k in low for k in ("罚", "赛道限制", "处罚", "penalty", "track limits", "track limit")):
        return "penalty"
    if any(k in low for k in ("夺冠", "第一", "胜利", "杆位", "pole", "赢了", "victory", "won the race", "we won")):
        return "triumph"
    if snapshot:
        sess = snapshot.get("session") or {}
        if str(sess.get("type") or "") == "排位赛":
            return "qualifying"
    return "race_pace"


def build_style_block(
    style_id: Any,
    *,
    user_text: str | None = None,
    trigger: dict[str, Any] | None = None,
    gear: str = "standard",
    snapshot: dict[str, Any] | None = None,
    max_exemplars: int = 3,
) -> str:
    """Compose the style overlay appended for a non-default dialogue style."""
    st = get_style(style_id)
    if st.id == DEFAULT_STYLE_ID or st.kind == "gp_audio_replay":
        return ""
    trig_text = f"{(trigger or {}).get('label', '')} {(trigger or {}).get('detail', '')}" if trigger else ""
    query = f"{user_text or ''} {trig_text}".strip()
    scene = _detect_scene(query, snapshot)
    scored = sorted(
        st.exemplars,
        key=lambda ex: _score_exemplar(ex, query, scene),
        reverse=True,
    )
    chosen: list[dict[str, Any]] = []
    used_scenes: set[str] = set()
    for ex in scored:
        if _score_exemplar(ex, query, scene) <= 0:
            break
        sc = str(ex.get("scene", ""))
        if sc in used_scenes and len(chosen) >= 2:
            continue
        chosen.append(ex)
        used_scenes.add(sc)
        if len(chosen) >= max_exemplars:
            break
    if not chosen:
        chosen = [ex for ex in st.exemplars if ex.get("featured")][:max_exemplars]
    if not chosen and st.exemplars:
        chosen = st.exemplars[:max_exemplars]

    parts = [
        f"【对话风格覆盖：{st.name}】（用户在界面选定的当前对话风格，优先级高于默认提示词中的口吻、句长与详略习惯；但不改变事实边界、2025规则底线、只建议不代操与直接提问必答）",
        st.prompt_overlay.strip(),
    ]
    if chosen:
        if st.kind == "english_original":
            ex_lines = ["【Style reference examples — imitate phrasing/rhythm ONLY, never reuse example numbers or facts as current telemetry】"]
            for ex in chosen:
                ctx = str(ex.get("context") or "").strip()
                head = f"Reference scene ({ex.get('scene', '')}): {ctx}" if ctx else f"Reference scene ({ex.get('scene', '')})"
                ex_lines.append(f"{head}\nDriver: {ex.get('driver', '')}\nYou: {ex.get('engineer', '')}")
        else:
            ex_lines = ["【本轮精选风格参考示例】（只模仿说话方式、句长、语气与节奏；示例中的数字、车手或策略绝不可当作当前赛况，不要照抄无关内容）"]
            for ex in chosen:
                ctx = str(ex.get("context") or "").strip()
                head = f"场景参考（{ex.get('scene', '')}）：{ctx}" if ctx else f"场景参考（{ex.get('scene', '')}）"
                ex_lines.append(f"{head}\n车手：{ex.get('driver', '')}\n你：{ex.get('engineer', '')}")
        parts.append("\n\n".join(ex_lines))
    return "\n\n".join(parts)


def mock_style_reply(
    style_id: Any,
    *,
    kind: str = "reply",
    trigger: dict[str, Any] | None = None,
    user_text: str | None = None,
    snap: dict[str, Any] | None = None,
) -> str | None:
    """Deterministic, clearly-labelled demo reply for a non-default style."""
    st = get_style(style_id)
    if st.id == DEFAULT_STYLE_ID:
        return None
    if st.id in {"will_joseph", "will_joseph_en", "tom_stallard", "tom_stallard_en"}:
        return _mock_mclaren_2026_reply(st, kind=kind, trigger=trigger, user_text=user_text, snap=snap)
    if st.id == "gp_lambiase":
        label = str((trigger or {}).get("label", ""))
        detail = str((trigger or {}).get("detail", ""))
        q = f"{user_text or ''} {label} {detail}".strip()
        low = q.lower()
        sess_type = str(((snap or {}).get("session") or {}).get("type") or "")
        phase = str(((snap or {}).get("player") or {}).get("lap_phase_label") or "")
        is_qual = any(k in q for k in ("排位", "q3", "q2", "q1", "飞驰圈")) or (not q and sess_type == "排位赛")
        if not (snap or {}).get("live"):
            return "演示模式：遥测还没进来，风格开关倒是已经切到 GP 了。接上 UDP 或开演示流，我们再说话。"
        if is_qual:
            if "出场圈" in q or phase == "出场圈":
                return "演示（GP风格）：收到。出场圈先别推，把胎温、胎压弄到位。前面留点空，别贴着慢车跑。"
            if "刷新" in q or "最快" in q or "领先" in q:
                return "演示（GP风格）：好圈。先冷静，喘口气，把下一圈再干净地做一遍。杆位这事，先别管。"
            return "演示（GP风格）：明白。这圈按节奏推，分段损失我盯着，你不用管后面。"
        if any(k in low for k in ("undercut", "进站", "窗口", "策略", "该不该", "box")):
            return "演示（GP风格）：收到。现在进大概率落在干净窗口，这圈 box box，出去就 push。要是窗口变差我会喊停。"
        if any(k in low for k in ("轮胎", "胎", "磨损", "抓地", "温度")):
            return "演示（GP风格）：知道了，胎的情况我清楚。少滑一点，出弯别猛给油，我们还能撑住这一段。"
        if any(k in low for k in ("安全车", "vsc", "红旗")):
            return "演示（GP风格）：安全车出来了。听我口令，先压住 delta，进站还是不动等我下一步确认。"
        if any(k in low for k in ("燃油", "省油", "油耗")):
            return "演示（GP风格）：油量偏紧，收到。稀混合、多拉点滑行，别猛地收油，节奏稳住。"
        if any(k in low for k in ("撞", "失误", "锁死", "倒霉", "垃圾", "坏了", "出不去", "动不了")):
            return "演示（GP风格）：行了，我知道了，先别骂了。车能开就先开回来，把下个弯跑好，剩下交给我们。"
        if kind == "proactive":
            return f"演示（GP风格）：看了一眼赛况，暂时不用变。{label or '当前节奏'}保持住，有窗口我会直接叫你。"
        return "演示（GP风格）：收到，听到了。先按现在的节奏跑，别分心，数字和窗口我帮你盯着。"

    if st.id == "santi_ferrari_en":
        # Carlo Santi, native English demo voice: calm veteran, collaborative "we", zero Chinese.
        label = str((trigger or {}).get("label", ""))
        detail = str((trigger or {}).get("detail", ""))
        q = f"{user_text or ''} {label} {detail}".strip()
        low = q.lower()
        live = bool((snap or {}).get("live"))
        if not live:
            return "Demo (Santi English TTS): Telemetry is not connected yet. I will wait for the data before we talk."
        if any(k in low for k in ("undercut", "box", "pit", "进站", "窗口", "strategy", "plan b", "stay out")):
            return "Demo (Santi English TTS): We are on plan B, we are getting close. If you are happy to stay out, we can gamble."
        if any(k in low for k in ("tyre", "tyres", "grip", "deg", "graining", "crossover", "轮胎", "抓地", "胎")):
            return "Demo (Santi English TTS): Negative, negative, we are not in the crossover yet. We agree, we need to wait a bit."
        if any(k in low for k in ("safety", "vsc", "red flag", "安全车", "红旗")):
            return "Demo (Santi English TTS): Understood. Stay with the delta, keep the car calm. We will tell you when it is time to go."
        if any(k in low for k in ("mistake", "sorry", "lock", "撞", "失误", "锁死")):
            return "Demo (Santi English TTS): It's done. Reset and go again. One clean lap at a time."
        if any(k in low for k in ("win", "won", "pole", "p1", "podium", "杆位", "赢了", "领奖台")):
            return "Demo (Santi English TTS): We got there. Enjoy it. Well deserved."
        if any(k in low for k in ("penalty", "罚时", "罚")):
            return "Demo (Santi English TTS): We have the penalty to serve. Nothing changes in how we drive this car. Reset, and let's get on with our race."
        if any(k in low for k in ("push", "faster", "pace", "节奏", "推进")):
            return "Demo (Santi English TTS): We can push a bit more to close the gap."
        if kind == "proactive":
            return "Demo (Santi English TTS): Nothing to change right now. We stay with the plan and keep the rhythm."
        return "Demo (Santi English TTS): Copy. Keep the rhythm, and tell me how the car feels. We are checking it together."

    if st.id in {"marcus_mercedes_en", "bono_mercedes_en", "adami_ferrari_en", "bozzi_ferrari_en"}:
        label = str((trigger or {}).get("label", ""))
        detail = str((trigger or {}).get("detail", ""))
        q = f"{user_text or ''} {label} {detail}".strip()
        low = q.lower()
        live = bool((snap or {}).get("live"))
        if not live:
            return "Demo (English TTS): Telemetry is not connected yet, so I'm waiting for data before we talk."
        if any(k in low for k in ("undercut", "box", "pit", "进站", "窗口", "strategy")):
            return {
                "marcus_mercedes_en": "Demo (Marcus English TTS): Yes, box box this lap. Window is clean, mate. Fresh tyres, then push on the exit.",
                "bono_mercedes_en": "Demo (Bono English TTS): Yes, mate, box box this lap. The window is here, fresh tyres, then go again.",
                "adami_ferrari_en": "Demo (Adami English TTS): Yes, box this lap. We have the window. Normal procedure, then push.",
                "bozzi_ferrari_en": "Demo (Bozzi English TTS): Yes, box this lap. Medium tyre, normal procedure, then full push, full push, please.",
            }[st.id]
        if any(k in low for k in ("tyre", "tyres", "grip", "deg", "graining", "轮胎", "抓地", "胎")):
            return {
                "marcus_mercedes_en": "Demo (Marcus English TTS): Understood, mate, we'll look. Keep cool, you're good. Tell me how it feels on entry.",
                "bono_mercedes_en": "Demo (Bono English TTS): Okay, copy, mate. Let me have a look through that. Is it entry or exit? We'll find it together.",
                "adami_ferrari_en": "Demo (Adami English TTS): Understood, I'm taking a look. Tell me what you feel and we'll work through it.",
                "bozzi_ferrari_en": "Demo (Bozzi English TTS): We are seeing higher deg than expected on the medium, with graining. Ease the sliding, mate.",
            }[st.id]
        if any(k in low for k in ("safety", "vsc", "red flag", "安全车", "红旗")):
            return {
                "marcus_mercedes_en": "Demo (Marcus English TTS): Safety Car, Safety Car. Hold your delta and listen for my call. Stay calm, mate.",
                "bono_mercedes_en": "Demo (Bono English TTS): Red flag, red flag, mate. Bring the speed down and follow race control. I'm here.",
                "adami_ferrari_en": "Demo (Adami English TTS): Safety Car. Easy now, hold your delta and listen to race control. We stay calm.",
                "bozzi_ferrari_en": "Demo (Bozzi English TTS): Safety Car. Hold the delta and keep the car stable. We'll tell you the plan.",
            }[st.id]
        if any(k in low for k in ("mistake", "sorry", "lock", "mistake", "撞", "失误", "锁死")):
            return {
                "marcus_mercedes_en": "Demo (Marcus English TTS): Keep cool, mate, you're good. It's gone. Reset, next lap is clean.",
                "bono_mercedes_en": "Demo (Bono English TTS): Hey, mate, you're okay. No worries, that's no problem. We'll try again next lap.",
                "adami_ferrari_en": "Demo (Adami English TTS): Okay, don't stay there. It's gone. Next lap we go again, mate.",
                "bozzi_ferrari_en": "Demo (Bozzi English TTS): It's done. Don't think about it. We'll try again next lap and keep pushing.",
            }[st.id]
        if any(k in low for k in ("win", "won", "pole", "p1", "podium", "杆位", "赢了", "领奖台")):
            return {
                "marcus_mercedes_en": "Demo (Marcus English TTS): Get in there! Yes, brilliant drive, brilliant job, mate. Enjoy it.",
                "bono_mercedes_en": "Demo (Bono English TTS): Yes, boy! P1, mate! Well done, lad! Oh my goodness indeed!",
                "adami_ferrari_en": "Demo (Adami English TTS): P1, baby! That was master class. Beautiful lap, mate.",
                "bozzi_ferrari_en": "Demo (Bozzi English TTS): Yes, P1, mate. Well done, nice drive. That's it, we keep pushing.",
            }[st.id]
        if kind == "proactive":
            return f"Demo ({st.short_label}): {label or 'Current pace is stable'}. Nothing to change right now, mate. I'll tell you the moment that changes."
        return {
            "marcus_mercedes_en": "Demo (Marcus English TTS): Copy that, mate. Keep it clean and stay with me. We're doing fine.",
            "bono_mercedes_en": "Demo (Bono English TTS): Okay, copy, mate. I'm right here. Tell me how the car feels.",
            "adami_ferrari_en": "Demo (Adami English TTS): Understood. I'm taking a look. Nothing yet, let's focus on our race.",
            "bozzi_ferrari_en": "Demo (Bozzi English TTS): Received. Keep the rhythm clean and give me your feedback, lap by lap.",
        }[st.id]

    if st.id == "santi_ferrari":
        # Carlo Santi, Chinese-primary demo voice: steady, collaborative, measured push.
        label = str((trigger or {}).get("label", ""))
        detail = str((trigger or {}).get("detail", ""))
        q = f"{user_text or ''} {label} {detail}".strip()
        low = q.lower()
        sess_type = str(((snap or {}).get("session") or {}).get("type") or "")
        phase = str(((snap or {}).get("player") or {}).get("lap_phase_label") or "")
        is_qual = any(k in q for k in ("排位", "q3", "q2", "q1", "飞驰圈", "杆位", "pole", "qualifying")) or (not q and sess_type == "排位赛")
        live = bool((snap or {}).get("live"))
        if not live:
            return "演示（Santi 风格）：遥测还没接进来。先不急，等数据到了，我们一起看。"
        if is_qual:
            if any(k in low for k in ("杆位", "pole", "p1", "够不够")):
                return "演示（Santi 风格）：是 P1。这一圈很漂亮，做得干净。先记住这个感觉，明天我们再来。"
            if "出场圈" in q or phase == "出场圈" or any(k in low for k in ("暖胎", "准备", "怎么做")):
                return "演示（Santi 风格）：先不急。把 tyres 慢慢带到位，节奏放顺。到该 push 的时候我会叫你。"
            return "演示（Santi 风格）：知道了，这一圈按你的节奏来。分段我帮你盯着，有情况告诉你。"
        if any(k in low for k in ("undercut", "进站", "窗口", "策略", "该不该", "box", "pit")):
            return "演示（Santi 风格）：收到，那我们转到 plan B。进站窗口到了就进来，换好胎出来我们再 push 一点。"
        if any(k in low for k in ("轮胎", "胎", "抓地", "磨损", "温度", "tyre", "tire", "deg", "crossover")):
            return "演示（Santi 风格）：明白，我们正在看。Tyres 要再多管一点，performance 也要顾住。节奏放平，出弯别急。"
        if any(k in low for k in ("安全车", "vsc", "红旗", "safety car")):
            return "演示（Santi 风格）：明白。跟着 delta，把车稳住。该走的时候我会叫你。"
        if any(k in low for k in ("燃油", "省油", "油耗", "fuel")):
            return "演示（Santi 风格）：油量情况我们知道了。先按计划把节奏稳住，出弯少滑一点，其他交给我们。"
        if any(k in low for k in ("罚", "penalty", "处罚")):
            return "演示（Santi 风格）：我们是有罚时要服。这台车怎么开不会变。重新来，把注意力放回我们的比赛。"
        if any(k in low for k in ("雨", "rain", "wet", "radar", "天气")):
            return "演示（Santi 风格）：明白。把车留在路上，动作放顺。条件变了，我们就应对。"
        if any(k in low for k in ("撞", "失误", "锁死", "sorry", "冲出", "打滑")):
            return "演示（Santi 风格）：过去了。别把它带进下一个弯。重新来，再跑一圈。你没事。"
        if any(k in low for k in ("推", "push", "追", "pace", "再快")):
            return "演示（Santi 风格）：我们可以再 push 一点，把 gap 追回来。"
        if any(k in low for k in ("赢了", "夺冠", "胜利", "won", "win", "podium")):
            return "演示（Santi 风格）：我们做到了。享受它。这一场你开得完整，配得上。"
        if kind == "proactive":
            return f"演示（Santi 风格）：{label or '节奏稳定'}。目前按计划继续跑，有变化我告诉你。"
        return "演示（Santi 风格）：收到。节奏保持住，车子有什么感觉直接告诉我，我们一起看。"

    if st.id in {"marcus_mercedes", "bono_mercedes", "adami_ferrari", "bozzi_ferrari"}:
        label = str((trigger or {}).get("label", ""))
        detail = str((trigger or {}).get("detail", ""))
        q = f"{user_text or ''} {label} {detail}".strip()
        low = q.lower()
        sess_type = str(((snap or {}).get("session") or {}).get("type") or "")
        phase = str(((snap or {}).get("player") or {}).get("lap_phase_label") or "")
        is_qual = any(k in q for k in ("排位", "q3", "q2", "q1", "飞驰圈", "杆位", "pole", "qualifying")) or (not q and sess_type == "排位赛")
        live = bool((snap or {}).get("live"))
        if st.id == "marcus_mercedes":
            if not live:
                return "演示（Marcus 风格）：遥测还没接上，George。先别急，等数据进来，我再和你一起看。"
            if is_qual:
                if any(k in low for k in ("杆位", "pole", "拿到了吗")):
                    return "演示（Marcus 风格）：漂亮，George，杆位！干得好，mate，这一圈太稳了，super job。"
                if "出场圈" in q or phase == "出场圈" or any(k in low for k in ("暖胎", "胎带好", "飞驰圈准备")):
                    return "演示（Marcus 风格）：先不急着推，George。把节奏放稳，胎带到位，到该 push 的时候我会叫你。"
                return "演示（Marcus 风格）：知道了，George，别急。这一圈按你的节奏来，我在这边看着，有情况马上告诉你。"
            if any(k in low for k in ("undercut", "进站", "窗口", "策略", "该不该", "box", "pit")):
                return "演示（Marcus 风格）：可以，George，box box，this lap。窗口我们看好了，进去换好胎，出来放心 push。"
            if any(k in low for k in ("轮胎", "胎", "抓地", "磨损", "温度", "tyre", "tire", "deg")):
                return "演示（Marcus 风格）：知道了，George，先别急。告诉我是一进弯就滑，还是出弯给油才滑，我们一起看。"
            if any(k in low for k in ("安全车", "vsc", "红旗", "safety car")):
                return "演示（Marcus 风格）：Safety Car，Safety Car。George，先压住 delta，听我口令，进不进站等我们确认。"
            if any(k in low for k in ("燃油", "省油", "油耗", "fuel")):
                return "演示（Marcus 风格）：油量偏紧，知道了，George。先把节奏稳下来，出弯少滑一点，能省的地方我们一点点省。"
            if any(k in low for k in ("撞", "失误", "锁死", "倒霉", "垃圾", "坏了", "sorry", "冲出", "打滑")):
                return "演示（Marcus 风格）：没事，George，keep cool，mate，you're good。那一弯已经过去了，把注意力放回下一圈，你需要我就在。"
            if kind == "proactive":
                return f"演示（Marcus 风格）：George，{label or '赛况稳定'}。我这边看着没问题，保持这个节奏，有变化立刻告诉你。"
            return "演示（Marcus 风格）：收到了，George。稳住节奏，车子有什么感觉直接告诉我，我们一起处理。"
        if st.id == "bono_mercedes":
            if not live:
                return "演示（Bono 风格）：遥测还没接上，mate。别急，等数据进来，我陪着你一起看。"
            if is_qual:
                if any(k in low for k in ("杆位", "pole", "p1", "最快", "拿到了吗")):
                    return "演示（Bono 风格）：Yes，mate！P1，好样的！Well done，lad，这一圈太棒了。"
                if "出场圈" in q or phase == "出场圈" or any(k in low for k in ("暖胎", "准备", "飞驰圈")):
                    return "演示（Bono 风格）：先不急，mate。把节奏做顺，把胎慢慢带到位，到该 push 的时候我会叫你。"
                return "演示（Bono 风格）：Copy that，mate。别急，我们在一点点找到节奏，下一圈再来。"
            if any(k in low for k in ("undercut", "进站", "窗口", "策略", "该不该", "box", "pit")):
                return "演示（Bono 风格）：对，mate，这圈 box box。窗口到了，进来换好胎，出来放心 push。"
            if any(k in low for k in ("轮胎", "胎", "抓地", "磨损", "温度", "tyre", "tire", "deg")):
                return "演示（Bono 风格）：嘿，mate，我在看。先告诉我是一进弯就滑，还是给油那一刻才滑，我们把它找出来。"
            if any(k in low for k in ("安全车", "vsc", "红旗", "safety car")):
                return "演示（Bono 风格）：听着，mate，红旗，红旗。先收速度回 pit lane，按赛会指示走，别慌。"
            if any(k in low for k in ("燃油", "省油", "油耗", "fuel")):
                return "演示（Bono 风格）：收到，mate，油量偏紧。先把节奏稳下来，出弯少滑一点，能省的地方我们一点点省。"
            if any(k in low for k in ("撞", "失误", "锁死", "倒霉", "垃圾", "坏了", "sorry", "冲出", "打滑")):
                return "演示（Bono 风格）：嘿，mate，没关系，真没事。别一直想它，下一圈我们再来，你做得很好。"
            if kind == "proactive":
                return f"演示（Bono 风格）：{label or '赛况稳定'}，mate。我这边看着没问题，保持这个节奏，有变化马上告诉你。"
            return "演示（Bono 风格）：Okay，copy，mate。我在这边看着呢，有情况直接告诉我，我们一起处理。"
        if st.id == "adami_ferrari":
            if not live:
                return "演示（Adami 风格）：Lewis，遥测还没进来，我在等数据。接上之后我马上告诉你情况。"
            if is_qual:
                if any(k in low for k in ("杆位", "pole", "p1", "拿到了吗")):
                    return "演示（Adami 风格）：P1，baby！Lewis，杆位拿下来了，这一圈太完整了，干得好！"
                if "出场圈" in q or phase == "出场圈" or any(k in low for k in ("暖胎", "准备", "怎么做")):
                    return "演示（Adami 风格）：先不用急，Lewis。把胎慢慢带到位，按我们的节奏来，该 push 的时候我会叫你。"
                return "演示（Adami 风格）：知道了，Lewis，我在看。别急，先把这一圈做干净，我在这里。"
            if any(k in low for k in ("undercut", "进站", "窗口", "策略", "该不该", "box", "pit")):
                return "演示（Adami 风格）：是的，Lewis，box box，this lap。窗口和轮胎都到点，出来继续 push。"
            if any(k in low for k in ("轮胎", "胎", "抓地", "磨损", "温度", "tyre", "tire", "deg")):
                return "演示（Adami 风格）：明白，Lewis，我在看。先告诉我后部是滑还是温度太高，我们一起判断。"
            if any(k in low for k in ("安全车", "vsc", "红旗", "safety car")):
                return "演示（Adami 风格）：Safety Car，Lewis。先收速度，把 delta 守住，听赛会口令，别急。"
            if any(k in low for k in ("燃油", "省油", "油耗", "fuel")):
                return "演示（Adami 风格）：明白，Lewis，油量偏紧。先把出弯的滑动收一点，按计划管理节奏，我们盯着圈数。"
            if any(k in low for k in ("撞", "失误", "锁死", "倒霉", "垃圾", "坏了", "sorry", "冲出", "打滑", "罚")):
                return "演示（Adami 风格）：没关系，Lewis，不用一直怪自己。已经发生的先放下，下一圈把节奏找回来，我陪你一起调整。"
            if kind == "proactive":
                return f"演示（Adami 风格）：Lewis，{label or '当前节奏'}。目前没有需要改的，先保持专注，有窗口我告诉你。"
            return "演示（Adami 风格）：收到，Lewis，我明白。先按现在的节奏来，车子有什么感觉直接告诉我。"
        # Bryan Bozzi — measured, technical, courteous.
        if not live:
            return "演示（Bozzi 风格）：Charles，遥测还没接进来。先别急，等数据到了，我看一眼再告诉你。"
        if is_qual:
            if any(k in low for k in ("杆位", "pole", "p1", "够不够")):
                return "演示（Bozzi 风格）：是的，Charles，P1。很好，这一圈做得漂亮。先冷静，继续保持专注，还没有结束。"
            if "出场圈" in q or phase == "出场圈" or any(k in low for k in ("暖胎", "准备", "怎么做")):
                return "演示（Bozzi 风格）：收到，Charles。先把节奏做顺，把胎带到位。这一圈不用急，开始推的时候我会说清楚。"
            return "演示（Bozzi 风格）：收到，Charles。这一圈先跑干净，哪一段有损失我看到了会直接告诉你。"
        if any(k in low for k in ("undercut", "进站", "窗口", "策略", "该不该", "box", "pit")):
            return "演示（Bozzi 风格）：是的，Charles，box this lap，换 medium。按正常程序进来，出来继续 push。"
        if any(k in low for k in ("轮胎", "胎", "抓地", "磨损", "温度", "tyre", "tire", "deg")):
            return "演示（Bozzi 风格）：我们知道，Charles。遥测上看到 deg 比预期高，先把滑动收一点，出弯别急着给全油，我们看这两圈。"
        if any(k in low for k in ("安全车", "vsc", "红旗", "safety car")):
            return "演示（Bozzi 风格）：Safety Car，Charles。先按 delta 跑，把 gap 管住，进站窗口我们算清楚再叫你。"
        if any(k in low for k in ("燃油", "省油", "油耗", "fuel")):
            return "演示（Bozzi 风格）：收到，Charles，油量偏紧。出弯少滑一点，把能收的省回来，圈数我们盯着，有变化告诉你。"
        if any(k in low for k in ("刹车", "brakes", "不一致", "难开", "不能开")):
            return "演示（Bozzi 风格）：我们看到了，Charles。现在能做的有限，先把刹车保护好，把眼前这一段撑过去，等机会再处理。"
        if any(k in low for k in ("撞", "失误", "锁死", "倒霉", "垃圾", "坏了", "sorry", "冲出", "打滑")):
            return "演示（Bozzi 风格）：没关系，Charles，已经发生了。不用一直想它，下一圈把节奏找回来，我们下一圈再来。"
        if any(k in low for k in ("雨", "rain", "radar", "天气", "wet")):
            return "演示（Bozzi 风格）：收到，Charles。这就是雷达上看到的，但还得等它真的到。我们先看实际情况，雨量到了再决定。"
        if kind == "proactive":
            return f"演示（Bozzi 风格）：Charles，{label or '当前节奏'}。数据这边暂时没有异常，保持这个执行，有变化我直接说重点。"
        return "演示（Bozzi 风格）：收到，Charles。先按现在的计划跑，哪一段有损失、需要改什么，我会说具体，不绕弯。"


def _mock_mclaren_2026_reply(st, *, kind: str, trigger: dict[str, Any] | None, user_text: str | None, snap: dict[str, Any] | None) -> str:
    """Deterministic, clearly-labelled local demo replies for 2026 McLaren styles."""
    label = str((trigger or {}).get("label", ""))
    detail = str((trigger or {}).get("detail", ""))
    q = f"{user_text or ''} {label} {detail}".strip()
    low = q.lower()
    live = bool((snap or {}).get("live"))
    if st.id == "will_joseph":
        if not live:
            return "演示（Will 风格）：遥测还没进来。等数据到了，我再把局面讲给你听。"
        if any(k in low for k in ("undercut", "进站", "窗口", "box", "pit")):
            return "演示（Will 风格）：现在局面是窗口干净，最优是这圈 box。出去就是 clean air，真跑不通我们就撤回来。"
        if any(k in low for k in ("轮胎", "胎", "tyre", "deg")):
            return "演示（Will 风格）：胎现在感觉怎么样，pace 怎么样？你要是想换 soft 也可以，没问题。"
        if any(k in low for k in ("安全车", "vsc", "safety")):
            return "演示（Will 风格）：先 stay out 压住 delta。等窗口看清了，我直接喊你 box。"
        if any(k in low for k in ("锁死", "失误", "撞", "错", "sorry")):
            return "演示（Will 风格）：Sorry，mate，不理想。过去了，back to the rhythm。"
        if any(k in low for k in ("赢", "杆位", "pole", "p1", "冠军")):
            return "演示（Will 风格）：Well done，mate，非常漂亮！全队今天的努力都值了，好好享受。"
        if any(k in low for k in ("故障", "刹车", "传感器", "sensor", "坏")):
            return "演示（Will 风格）：我们看到一个潜在的 sensor issue。刹车稍微留神一点，我在盯着。"
        if kind == "proactive":
            return f"演示（Will 风格）：{label or '当前节奏稳定'}。局面没变就按现在的跑，有窗口变化我马上叫你。"
        return "演示（Will 风格）：收到。先按现在的节奏跑，把下一圈弄干净，剩下的我来盯。"
    if st.id == "will_joseph_en":
        if not live:
            return "Demo (Will English TTS): Telemetry is not connected yet. We will read the situation once the data is in."
        if any(k in low for k in ("undercut", "box", "pit", "window")):
            return "Demo (Will English TTS): So the situation is, our best chance is to box now. Clean air on exit, and a fallback if it fails."
        if any(k in low for k in ("tyre", "tire", "soft", "medium", "deg")):
            return "Demo (Will English TTS): How are the tyres and the pace? If you want a soft, that's fine, okay."
        if any(k in low for k in ("safety car", "vsc", "delta")):
            return "Demo (Will English TTS): We're going to stay out, you'll get clean air. Hold the delta and listen for my call."
        if any(k in low for k in ("mistake", "lock", "sorry", "crash")):
            return "Demo (Will English TTS): Sorry, mate. Not ideal. Back to the rhythm."
        if any(k in low for k in ("win", "pole", "p1", "won")):
            return "Demo (Will English TTS): Well done mate, very well done. You and the team gave your absolute best."
        return "Demo (Will English TTS): Keep the rhythm you're in. You drive, and I will call the window."
    if st.id == "tom_stallard":
        if not live:
            return "演示（Tom 风格）：遥测还没接上。先稳住节奏，数据到了我们再定计划。"
        if any(k in low for k in ("undercut", "进站", "box", "策略", "plan", "窗口")):
            return "演示（Tom 风格）：目前我们主要在想 Plan A；要是窗口对了，切换到 Plan B 也有可能。先看一圈数据。"
        if any(k in low for k in ("雨", "湿地", "wet", "rain")):
            return "演示（Tom 风格）：现在哪个弯最湿？还是刚才那个弯吗？给我报个准信我们再决定。"
        if any(k in low for k in ("轮胎", "胎", "tyre", "冷")):
            return "演示（Tom 风格）：这套胎你开着顺手吗？现在大家的胎都会很冷，入弯多留点余量。"
        if any(k in low for k in ("安全车", "vsc", "safety")):
            return "演示（Tom 风格）：Copy，先跟住 delta。干净地跑，别在重启前送掉位置。"
        if any(k in low for k in ("罚时", "赛道限制", "penalty")):
            return "演示（Tom 风格）：白线内侧留余量，干净地跑。处罚的事按赛会指示执行，别分心。"
        if any(k in low for k in ("失误", "撞", "错", "sorry")):
            return "演示（Tom 风格）：明白，那一页翻过去了。我们还是把目标放在稳稳拿分上。"
        if any(k in low for k in ("赢", "杆位", "pole", "积分", "赢了")):
            return "演示（Tom 风格）：再说一次，干得漂亮，mate。分数到手，最重要是我们整场没给自己找麻烦。"
        return "演示（Tom 风格）：Copy。保持现在的节奏，把每个弯跑干净，有情况我主动跟你说。"
    # tom_stallard_en
    if not live:
        return "Demo (Tom English TTS): Telemetry is offline. Keep a steady rhythm until we have the numbers."
    if any(k in low for k in ("undercut", "box", "pit", "plan", "strategy")):
        return "Demo (Tom English TTS): At the moment we are thinking Plan A. If the window opens up, this could be plan B."
    if any(k in low for k in ("rain", "wet", "water")):
        return "Demo (Tom English TTS): Which is the wettest corner now? Give me a specific read before we commit."
    if any(k in low for k in ("tyre", "tire", "grip", "deg")):
        return "Demo (Tom English TTS): Are you happy on these tyres? Cold tyres everywhere right now, so keep your margin."
    if any(k in low for k in ("safety car", "vsc")):
        return "Demo (Tom English TTS): Copy. Hold your delta and keep it clean out there."
    if any(k in low for k in ("penalty", "limits", "stewards")):
        return "Demo (Tom English TTS): Stay inside the lines and keep it clean. We will deal with the stewards' call calmly."
    if any(k in low for k in ("win", "won", "pole", "points")):
        return "Demo (Tom English TTS): Just to say again, good job, mate. Good points and we stayed out of trouble."
    return "Demo (Tom English TTS): Copy. Keep the rhythm and drive clean laps; I will come back to you."


# House rule: every engineer/style response is name-free, including deterministic
# demo replies.  Keep the readable mock bodies above unchanged and redact at the
# boundary so live, demo and test callers share one guarantee.
_mock_style_reply_unfiltered = mock_style_reply


def mock_style_reply(
    style_id: Any,
    *,
    kind: str = "reply",
    trigger: dict[str, Any] | None = None,
    user_text: str | None = None,
    snap: dict[str, Any] | None = None,
) -> str | None:
    text = _mock_style_reply_unfiltered(style_id, kind=kind, trigger=trigger, user_text=user_text, snap=snap)
    if text is None:
        return None
    return redact_original_driver_names(text, normalize_style_id(style_id))
