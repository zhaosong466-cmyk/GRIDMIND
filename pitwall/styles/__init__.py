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
from .gp_audio_replay import GP_AUDIO_REPLAY_STYLE
from .gp_lambiase import GP_LAMBIASE_STYLE
from .gp_lambiase_en import GP_LAMBIASE_EN_STYLE
from .original_english import ORIGINAL_ENGLISH_STYLE

DEFAULT_STYLE_ID = "default"

STYLE_REGISTRY: dict[str, DialogueStyle] = {
    s.id: s for s in (DEFAULT_STYLE, GP_LAMBIASE_STYLE, GP_LAMBIASE_EN_STYLE, ORIGINAL_ENGLISH_STYLE, GP_AUDIO_REPLAY_STYLE)
}


def normalize_style_id(value: Any) -> str:
    key = str(value or "").strip()
    return key if key in STYLE_REGISTRY else DEFAULT_STYLE_ID


def get_style(style_id: Any) -> DialogueStyle:
    return STYLE_REGISTRY[normalize_style_id(style_id)]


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
