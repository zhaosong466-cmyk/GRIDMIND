"""Bundled fixed GP voice pack: catalog, PCM/WAV assembly and clip selection.

Used by dialogue style ``gp_audio_replay``. Audio files live in
``pitwall/assets/gp_voice`` (bundled with the application, only ~0.6 MB total).
Clip IDs are validated against catalog.json so no path traversal is possible.
"""
from __future__ import annotations

import functools
import io
import json
import math
import re
import wave
from pathlib import Path
from typing import Any

import av
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
VOICE_DIR = ROOT / "pitwall" / "assets" / "gp_voice"
CATALOG_PATH = VOICE_DIR / "catalog.json"
TARGET_SR = 22050


@functools.lru_cache(maxsize=1)
def load_pack() -> dict[str, Any]:
    if not CATALOG_PATH.exists():
        return {"clips": [], "by_id": {}, "total_count": 0}
    try:
        data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"clips": [], "by_id": {}, "total_count": 0}
    clips = data.get("clips") if isinstance(data, dict) else None
    if not isinstance(clips, list):
        clips = []
    # Verify each clip's MP3 exists; drop missing ones cleanly.
    valid: list[dict[str, Any]] = []
    for c in clips:
        if not isinstance(c, dict) or not c.get("id") or not c.get("file"):
            continue
        p = VOICE_DIR / str(c["file"])
        if p.parent.resolve() == VOICE_DIR.resolve() and p.exists():
            valid.append(c)
    return {"clips": valid, "by_id": {str(c["id"]): c for c in valid}, "total_count": len(valid)}


def catalog_summary() -> list[dict[str, Any]]:
    pack = load_pack()
    return [
        {
            "id": c["id"],
            "duration_s": c.get("duration_s"),
            "text_en": c.get("text_en", ""),
            "zh_summary": c.get("zh_summary", ""),
            "tags": list(c.get("tags", [])),
        }
        for c in pack["clips"]
    ]


def clip_mp3_path(clip_id: str) -> Path | None:
    pack = load_pack()
    c = pack["by_id"].get(str(clip_id or ""))
    if not c:
        return None
    p = (VOICE_DIR / str(c["file"])).resolve()
    if p.parent != VOICE_DIR.resolve() or not p.exists():
        return None
    return p


def public_clip_brief(clip_id: str) -> dict[str, str] | None:
    c = load_pack()["by_id"].get(str(clip_id or ""))
    if not c:
        return None
    return {
        "id": str(c["id"]),
        "text_en": str(c.get("text_en", "")),
        "zh_summary": str(c.get("zh_summary", "")),
    }


@functools.lru_cache(maxsize=64)
def _decode_clip_pcm(clip_id: str) -> tuple[Any, int]:
    p = clip_mp3_path(clip_id)
    if p is None:
        return np.zeros(0, dtype=np.float32), TARGET_SR
    container = av.open(str(p))
    resampler = av.AudioResampler(format="s16", layout="mono", rate=TARGET_SR)
    chunks: list[np.ndarray] = []
    for frame in container.decode(audio=0):
        for rf in resampler.resample(frame):
            chunks.append(rf.to_ndarray().astype(np.float32).reshape(-1) / 32768.0)
    for rf in resampler.resample(None):
        chunks.append(rf.to_ndarray().astype(np.float32).reshape(-1) / 32768.0)
    container.close()
    if not chunks:
        return np.zeros(0, dtype=np.float32), TARGET_SR
    return np.concatenate(chunks).astype(np.float32), TARGET_SR


def _fade_edges(pcm: np.ndarray, sr: int, ms: float = 12.0) -> np.ndarray:
    n = min(int(sr * ms / 1000), pcm.size // 2)
    if n <= 0:
        return pcm
    out = pcm.copy()
    ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
    out[:n] *= ramp
    out[-n:] *= ramp[::-1]
    return out


def build_combined_wav(clip_ids: list[str], max_clips: int = 3, gap_ms: int = 240) -> tuple[bytes, float, list[str]]:
    """Decode up to max_clips valid clips into one mono 16-bit WAV byte string."""
    pack = load_pack()
    valid_ids: list[str] = []
    seen: set[str] = set()
    for cid in clip_ids or []:
        cid_s = str(cid)
        if cid_s in pack["by_id"] and cid_s not in seen:
            seen.add(cid_s)
            valid_ids.append(cid_s)
        if len(valid_ids) >= max_clips:
            break
    if not valid_ids:
        raise ValueError("没有可播放的有效 GP 原声片段")

    gap_samples = int(TARGET_SR * gap_ms / 1000)
    gap = np.zeros(gap_samples, dtype=np.float32)
    parts: list[np.ndarray] = []
    for i, cid in enumerate(valid_ids):
        pcm, _sr = _decode_clip_pcm(cid)
        if pcm.size == 0:
            continue
        if i > 0:
            parts.append(gap)
        parts.append(_fade_edges(pcm, TARGET_SR))
    if not parts:
        raise ValueError("原声片段解码为空")
    joined = np.concatenate(parts)
    dur = len(joined) / TARGET_SR
    pcm_s16 = np.clip(joined * 32767.0, -32768, 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(TARGET_SR)
        wf.writeframes(pcm_s16)
    return buf.getvalue(), round(dur, 2), valid_ids


# Local deterministic fallback selection (mock / no API / LLM error)
_FALLBACK_GROUPS: list[tuple[tuple[str, ...], list[str]]] = [
    (("红旗", "red flag"), ["box_red_flag"]),
    (("vsc", "虚拟安全车", "vsc结束", "vsc 结束"), ["vsc_ending_dash"]),
    (("安全车", "safety car", "sc窗口"), ["sc_window_go"]),
    (("杆位", "pole", "杆位拿下", "排位第一"), ["praise_pole"]),
    (("夺冠", "赢了", "冠军", "胜利", "赢啦", "第一冲线", "世界冠军"), ["praise_brilliant_drive"]),
    (("无敌", "统治", "没人能追", "碰不到"), ["praise_pure_class"]),
    (("mega", "好圈", "飞得好", "这圈快", "飞驰圈成功", "单圈漂亮"), ["praise_mega_lap"]),
    (("大师级", "完美发挥", "精彩绝伦"), ["praise_pure_class"]),
    (("遗憾", "没赢", "尽力了", "安慰", "输给", "没拿到"), ["comfort_head_high"]),
    (("不放弃", "拼到底", "战斗到最后", "坚持最后"), ["fight_to_end"]),
    (("心理战", "挑衅", "别理他", "对手犯规", "挤我", "撞我", "推我"), ["gamesmanship_ignore"]),
    (("难开", "太难了", "没抓地", "难跑", "绝望", "怎么办"), ["tough_work_ahead"]),
    (("轮胎", "胎耗", "磨损", "退化", "deg", "胎温", "保胎", "抓地"), ["tyre_plan_mgmt"]),
    (("电量", "ers", "回收", "放电", "能量", "电机"), ["energy_gap_mgmt"]),
    (("天气", "下雨", "雨点", "变天", "干胎雨胎"), ["weather_changing"]),
    (("undercut", "进站", "换胎", "box", "进pit", "维修区"), ["box_understood"]),
    (("留在外面", "不进站", "跑长", "延长 stint", "延长stint", "多跑两圈", "拉 stint"), ["tyre_plan_mgmt"]),
    (("defend", "防守", "守位置", "内线", "挡住后车"), ["fight_to_end"]),
    (("稳住位置", "保持位置", "hold position"), ["tough_work_ahead"]),
    (("全力推", "push", "推进", "放开", "可以推吗", "加速"), ["push_free_now"]),
    (("stint", "跑完这段", "坚持跑完"), ["tyre_plan_mgmt"]),
    (("pace", "节奏不错", "跑得不错", "追近"), ["praise_mega_lap"]),
]


def local_select(query_text: str, trigger: dict[str, Any] | None = None, snapshot: dict[str, Any] | None = None, max_clips: int = 2) -> list[str]:
    trig_s = f"{(trigger or {}).get('label', '')} {(trigger or {}).get('detail', '')}" if trigger else ""
    q = f"{query_text or ''} {trig_s}".strip()
    low = q.lower()
    pack = load_pack()
    by_id = pack["by_id"]
    chosen: list[str] = []

    def add(cid: str) -> None:
        if cid in by_id and cid not in chosen and len(chosen) < max_clips:
            chosen.append(cid)

    for kws, ids in _FALLBACK_GROUPS:
        if any(k in low for k in kws):
            for cid in ids:
                add(cid)
            break

    # Scenario-based defaults from session type when nothing matched
    if not chosen and snapshot:
        sess_type = str((snapshot.get("session") or {}).get("type") or "")
        if sess_type == "排位赛":
            phase = str((snapshot.get("player") or {}).get("lap_phase_label") or "")
            if phase == "出场圈":
                add("tyre_plan_mgmt")
            else:
                add("push_free_now")

    if not chosen:
        add("ack_copy_understood")

    # On direct pit/undercut questions or explicit asks to act, pair an action with push if room
    if max_clips >= 2 and len(chosen) == 1:
        if chosen[0] in {"box_understood", "box_nice_job"} and any(k in low for k in ("undercut", "能不能", "现在", "怎么安排", "出站")):
            add("push_free_now")
        elif chosen[0].startswith("push_") and not chosen[0].startswith("push_happy") and any(k in low for k in ("收到", "明白", "确认")):
            chosen.insert(0, "ack_copy_understood") if len(chosen) < max_clips else None
    # Keep max_clips respected after any insert
    return chosen[:max_clips]


def build_selection_messages(context_str: str, user_text: str | None, trigger: dict[str, Any] | None, history: list[dict[str, str]]) -> list[dict[str, str]]:
    pack = load_pack()
    lines = []
    for c in pack["clips"]:
        tags = "/".join(str(t) for t in c.get("tags", []))
        scenes = "/".join(str(s) for s in c.get("scenes", []))
        lines.append(f"{c['id']} | 场景:{scenes} | 标签:{tags} | 含义:{c.get('zh_summary', '')} | 原话:{c.get('text_en', '')}")
    catalog_block = "\n".join(lines)
    sys_p = (
        "你是 F1 车队无线电调度员。这个模式下工程师不新写长句，而是把场上需求归纳后，从固定 GP 原声语音库中选出 1 到 3 段真实录音播给车手。\n"
        "选段原则：\n"
        "1. 先理解车手的话、当前会话类型（排位/正赛/冲刺/练习）和赛况触发，判断此刻最需要传达的意图（确认、进站、推进、守位、轮胎管理、VSC/安全车、罚时/红旗、安抚或庆祝）。\n"
        "2. 只从下面给定的候选 ID 中选择，必须选 1 到 3 个互不相同的 ID；优先组合“不同类型的片段”（例如“短确认 ack + 进站/推进/防守等动作类”，或“动作类 + 安抚/庆祝类”），避免同时选两个都只是纯确认（tag 只有 ack）的片段，也不要硬凑两句语义重复的夸赞。宁可选 1 段极贴切的，不要凑无关的第 2 段。\n"
        "3. 会话模式必须匹配：排位赛飞驰圈避免选长段解释（最多 1 段很短的指令或确认，除非车手直接提问）；出场圈不要喊 box；正赛策略不要误选杆位庆祝，除非真的刚拿杆位/冠军。\n"
        "4. 只输出严格 JSON，不要 Markdown 代码块，不要多余说明：{\"clip_ids\": [\"id1\", \"id2\"], \"intent_zh\": \"不超过40字的中文判断摘要（说清楚你认为车手/场上现在需要什么）\"}。"
    )
    user_p = (
        "【当前赛况摘要】\n" + context_str[:4500] + "\n\n"
        + (f"【系统触发背景】{trigger.get('label', '')}：{trigger.get('detail', '')}\n" if trigger else "")
        + (f"【车手刚说的话】{user_text}\n" if user_text else "")
        + "\n【可选固定 GP 原声目录（ID | 场景 | 标签 | 含义 | 英文原话）】\n" + catalog_block
        + "\n\n请给出 1 到 3 个最贴切的原声 ID 与你的中文需求判断 JSON。"
    )
    msgs = [{"role": "system", "content": sys_p}]
    for item in (history or [])[-4:]:
        if item.get("role") in {"user", "assistant"} and item.get("content"):
            msgs.append({"role": item["role"], "content": str(item["content"])[:400]})
    msgs.append({"role": "user", "content": user_p})
    return msgs


def parse_ai_clip_selection(raw: str, max_clips: int = 3) -> tuple[list[str], str]:
    pack = load_pack()
    by_id = pack["by_id"]
    text = str(raw or "").strip()
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        raise ValueError("模型选段未返回 JSON 对象")
    data = json.loads(m.group(0))
    if not isinstance(data, dict):
        raise ValueError("选段 JSON 不是对象")
    ids_raw = data.get("clip_ids") or data.get("clips") or []
    if isinstance(ids_raw, str):
        ids_raw = [ids_raw]
    valid: list[str] = []
    for item in ids_raw:
        cid = str(item).strip()
        if cid in by_id and cid not in valid:
            valid.append(cid)
        if len(valid) >= max_clips:
            break
    if not valid:
        raise ValueError("模型未选出任何有效原声 ID")
    intent = " ".join(str(data.get("intent_zh") or "").split()).strip()[:120]
    return valid, intent
