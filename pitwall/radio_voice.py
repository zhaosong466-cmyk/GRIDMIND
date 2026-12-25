"""Bundled original-voice packs for Marcus, Bono, Adami, Bozzi and Santi.

Each pack holds short, human-audited team-radio turns of that engineer (2025
season for the first four, 2026 post-Barcelona for Santi), chosen to avoid real
driver names and misleading race-specific numbers. Playback is real English
original voice, never TTS or a voice clone.
"""
from __future__ import annotations

import functools
import io
import json
import re
import wave
from pathlib import Path
from typing import Any

import av
import numpy as np

from .driver_names import redact_original_driver_names

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "pitwall" / "assets"
TARGET_SR = 22050
PACK_IDS = ("marcus", "bono", "adami", "bozzi", "santi")
STYLE_TO_PACK = {
    "marcus_audio_replay": "marcus",
    "bono_audio_replay": "bono",
    "adami_audio_replay": "adami",
    "bozzi_audio_replay": "bozzi",
    "santi_audio_replay": "santi",
}


def pack_id_for_style(style_id: Any) -> str | None:
    return STYLE_TO_PACK.get(str(style_id or ""))


def pack_dir(pack_id: str) -> Path:
    if pack_id not in PACK_IDS:
        raise ValueError("unknown original-voice pack")
    return ASSETS / f"{pack_id}_voice"


@functools.lru_cache(maxsize=8)
def load_pack(pack_id: str) -> dict[str, Any]:
    if pack_id not in PACK_IDS:
        return {"clips": [], "by_id": {}, "total_count": 0}
    directory = pack_dir(pack_id)
    path = directory / "catalog.json"
    if not path.exists():
        return {"clips": [], "by_id": {}, "total_count": 0}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"clips": [], "by_id": {}, "total_count": 0}
    raw = data.get("clips") if isinstance(data, dict) else None
    valid: list[dict[str, Any]] = []
    for c in raw if isinstance(raw, list) else []:
        if not isinstance(c, dict) or not c.get("id") or not c.get("file"):
            continue
        p = (directory / str(c["file"])).resolve()
        if p.parent != directory.resolve() or not p.exists():
            continue
        entry = dict(c)
        # Defence in depth: catalogue text can never mention real driver names.
        entry["text_en"] = redact_original_driver_names(str(c.get("text_en") or ""), f"{pack_id}_audio_replay")
        entry["zh_summary"] = redact_original_driver_names(str(c.get("zh_summary") or ""), f"{pack_id}_audio_replay")
        valid.append(entry)
    return {
        "clips": valid, "by_id": {str(c["id"]): c for c in valid}, "total_count": len(valid),
        "engineer_label": str(data.get("engineer_label") or pack_id.title()),
        "name": str(data.get("name") or ""), "total_bytes": int(data.get("total_bytes") or 0),
    }


def catalog_summary(pack_id: str) -> list[dict[str, Any]]:
    pack = load_pack(pack_id)
    return [
        {"id": c["id"], "duration_s": c.get("duration_s"), "text_en": c.get("text_en", ""),
         "zh_summary": c.get("zh_summary", ""), "tags": list(c.get("tags", []))}
        for c in pack["clips"]
    ]


def clip_mp3_path(pack_id: str, clip_id: str) -> Path | None:
    pack = load_pack(pack_id)
    c = pack["by_id"].get(str(clip_id or ""))
    if not c:
        return None
    directory = pack_dir(pack_id).resolve()
    p = (directory / str(c["file"])).resolve()
    return p if p.parent == directory and p.exists() else None


def public_clip_brief(pack_id: str, clip_id: str) -> dict[str, str] | None:
    c = load_pack(pack_id)["by_id"].get(str(clip_id or ""))
    if not c:
        return None
    return {"id": str(c["id"]), "text_en": str(c.get("text_en", "")), "zh_summary": str(c.get("zh_summary", ""))}


@functools.lru_cache(maxsize=128)
def _decode_clip_pcm(pack_id: str, clip_id: str) -> tuple[Any, int]:
    p = clip_mp3_path(pack_id, clip_id)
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


def build_combined_wav(pack_id: str, clip_ids: list[str], max_clips: int = 3, gap_ms: int = 240) -> tuple[bytes, float, list[str]]:
    pack = load_pack(pack_id)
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
        raise ValueError("没有可播放的有效原声片段")
    gap = np.zeros(int(TARGET_SR * gap_ms / 1000), dtype=np.float32)
    parts: list[np.ndarray] = []
    for i, cid in enumerate(valid_ids):
        pcm, _sr = _decode_clip_pcm(pack_id, cid)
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


def local_select(pack_id: str, query_text: str, trigger: dict[str, Any] | None = None, snapshot: dict[str, Any] | None = None, max_clips: int = 2) -> list[str]:
    pack = load_pack(pack_id)
    if not pack["clips"]:
        return []
    trig_s = f"{(trigger or {}).get('label', '')} {(trigger or {}).get('detail', '')}" if trigger else ""
    q = f"{query_text or ''} {trig_s}".strip().lower()
    scored: list[tuple[int, int, str]] = []
    for order, c in enumerate(pack["clips"]):
        score = 0
        for kw in c.get("keywords", []):
            k = str(kw).lower().strip()
            if k and k in q:
                score += max(2, len(k))
        for tag in c.get("tags", []):
            t = str(tag).lower()
            if t in {"ack", "praise", "push", "tyre", "penalty", "weather", "comfort", "encourage"} and any(w in q for w in {
                "ack": ("收到", "明白", "确认", "copy", "understood"),
                "praise": ("好圈", "漂亮", "干得好", "很棒", "good job", "well done", "great drive"),
                "push": ("推", "push", "进攻", "攻击"),
                "tyre": ("轮胎", "胎", "tyre", "deg", "graining"),
                "penalty": ("罚", "penalty", "调查", "红旗"),
                "weather": ("雨", "rain", "雷达", "radar", "天气"),
                "comfort": ("失误", "撞", "难过", "别急", "自责", "错", "sorry", "calm", "没关系", "别担心"),
                "encourage": ("加油", "鼓励", "再试", "继续", "come on", "keep going", "encourage"),
            }.get(t, ())):
                score += 3
        if score > 0:
            scored.append((score, -order, str(c["id"])))
    chosen = [cid for _s, _o, cid in sorted(scored, reverse=True)[:max(1, max_clips)]]
    if not chosen:
        # Sensible defaults per mode when no keyword matched.
        sess_type = str(((snapshot or {}).get("session") or {}).get("type") or "")
        preferred = "qualifying" if sess_type == "排位赛" else "race"
        for c in pack["clips"]:
            if preferred in c.get("scenes", []) and any(t in {"praise", "push", "ack", "comfort"} for t in c.get("tags", [])):
                chosen = [str(c["id"])]
                break
        if not chosen:
            for c in pack["clips"]:
                if "ack" in c.get("tags", []):
                    chosen = [str(c["id"])]
                    break
        if not chosen:
            chosen = [str(pack["clips"][0]["id"])]
    return chosen[:max_clips]


def build_selection_messages(pack_id: str, context_str: str, user_text: str | None, trigger: dict[str, Any] | None, history: list[dict[str, str]]) -> list[dict[str, str]]:
    pack = load_pack(pack_id)
    label = pack.get("engineer_label", pack_id.title())
    lines = []
    for c in pack["clips"]:
        tags = "/".join(str(t) for t in c.get("tags", []))
        scenes = "/".join(str(s) for s in c.get("scenes", []))
        lines.append(f"{c['id']} | 场景:{scenes} | 标签:{tags} | 含义:{c.get('zh_summary', '')} | 原话:{c.get('text_en', '')}")
    sys_p = (
        f"你是 F1 车队无线电调度员。这个模式下工程师不新写句子，而是理解场上需求，从固定的 {label} 英文原声语音库中选 1 到 {2 if len(pack['clips']) < 4 else 3} 段真实录音播给车手。\n"
        "选段原则：只按下面目录的真实语义选，不编造 ID，不选与原意冲突的片段；优先 1 段最贴切的，只有确实能补充另一层意思（例如“短确认 + 行动/安抚”）时才选第 2 段。宁缺毋滥。\n"
        f"目录里的原话全部是 {label} 的英语原声节选；只输出严格 JSON，不要 Markdown：{{\"clip_ids\": [\"id1\"], \"intent_zh\": \"不超过40字的中文需求判断摘要\"}}。"
    )
    user_p = (
        "【当前赛况摘要】\n" + context_str[:4500] + "\n\n"
        + (f"【系统触发背景】{trigger.get('label', '')}：{trigger.get('detail', '')}\n" if trigger else "")
        + (f"【车手刚说的话】{user_text}\n" if user_text else "")
        + f"\n【可选固定 {label} 原声目录（ID | 场景 | 标签 | 含义 | 英文原话）】\n" + "\n".join(lines)
        + "\n\n请给出最贴切的 1 到 3 个原声 ID 与中文需求判断 JSON。"
    )
    msgs = [{"role": "system", "content": sys_p}]
    for item in history[-4:]:
        if item.get("role") in {"user", "assistant"} and item.get("content"):
            msgs.append({"role": item["role"], "content": str(item["content"])[:400]})
    msgs.append({"role": "user", "content": user_p})
    return msgs


def parse_ai_clip_selection(pack_id: str, raw: str, max_clips: int = 3) -> tuple[list[str], str]:
    by_id = load_pack(pack_id)["by_id"]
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


class PackAdapter:
    """Module-like facade matching gp_voice's API for one named pack."""

    def __init__(self, pack_id: str) -> None:
        if pack_id not in PACK_IDS:
            raise ValueError("unknown original-voice pack")
        self.pack_id = pack_id
        self.VOICE_DIR = pack_dir(pack_id)

    def load_pack(self) -> dict[str, Any]:
        return load_pack(self.pack_id)

    def catalog_summary(self) -> list[dict[str, Any]]:
        return catalog_summary(self.pack_id)

    def clip_mp3_path(self, clip_id: str) -> Path | None:
        return clip_mp3_path(self.pack_id, clip_id)

    def public_clip_brief(self, clip_id: str) -> dict[str, str] | None:
        return public_clip_brief(self.pack_id, clip_id)

    def build_combined_wav(self, clip_ids: list[str], max_clips: int = 3, gap_ms: int = 240):
        return build_combined_wav(self.pack_id, clip_ids, max_clips=max_clips, gap_ms=gap_ms)

    def local_select(self, query_text: str, trigger: dict[str, Any] | None = None, snapshot: dict[str, Any] | None = None, max_clips: int = 2) -> list[str]:
        return local_select(self.pack_id, query_text, trigger, snapshot, max_clips=max_clips)

    def build_selection_messages(self, context_str: str, user_text: str | None, trigger: dict[str, Any] | None, history: list[dict[str, str]]):
        return build_selection_messages(self.pack_id, context_str, user_text, trigger, history)

    def parse_ai_clip_selection(self, raw: str, max_clips: int = 3):
        return parse_ai_clip_selection(self.pack_id, raw, max_clips=max_clips)
