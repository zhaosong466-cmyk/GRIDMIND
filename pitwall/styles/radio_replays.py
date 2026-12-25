"""Original-voice replay modes for Marcus, Bono, Adami and Bozzi (English real radio)."""
from __future__ import annotations

from .. import radio_voice
from .base import DialogueStyle


def _make(pack_id: str, *, style_id: str, name: str, short_label: str, english: str, tagline: str, description: str, tags: tuple[str, ...], corpus_label: str = "2025 赛季") -> DialogueStyle:
    pack = radio_voice.load_pack(pack_id)
    label = str(pack.get("engineer_label") or pack_id.title())
    count = int(pack.get("total_count") or 0)
    total_kb = float(pack.get("total_bytes") or 0) / 1024.0
    clips = pack["clips"]
    samples = []
    for c in clips[:2]:
        samples.append({
            "context": f"{label} 真实英文原声 · {c.get('zh_summary', '')}",
            "driver": "（示意：当前赛况下需要这位工程师的一句真实无线电）",
            "engineer": f"AI 选段：{c.get('zh_summary', '')} → 选播原声：“{c.get('text_en', '')}”",
            "source_en": "来自随软件打包的固定真实原声片段；屏幕文字不会送去 TTS，不覆盖原声。",
            "clip_id": c["id"],
        })
    return DialogueStyle(
        id=style_id, name=name, short_label=short_label, english=english, tagline=tagline, description=description,
        tags=tags, kind="gp_audio_replay", prompt_overlay="", preview_lines=(), sample_dialogues=tuple(samples),
        exemplars=(), stats={
            "回答方式": f"AI 理解需求 → 从 {count} 条真实 {label} 英文原声里挑 1–3 段连续播放；不合成文字、不克隆声音",
            "原声片段数": f"{count} 条人工核读的固定原声（已剔除含任何真实车手姓名的片段；只保留通用短句）",
            "原声包大小": f"约 {total_kb:.0f} KB（随软件本地打包；本次不额外下载）",
            "语言": "英国/意大利口音的真实英文原声；屏幕中文解释不送入 TTS，因此不会盖过原声",
            "打断与兜底": "PTT/新问题立即停声；未配置 API、mock 或模型异常时用本地关键词规则选段",
        }, provenance={
            "note": f"{corpus_label}公开 Team Radio 中 {label} 本人的短片段，版权归原权利人所有，仅作非官方角色研究与交互体验。只选入核读清晰、不含原车手或对手姓名、不依赖具体圈数/秒差的通用句；真实原声保持历史现场，不参与文字 TTS 的随机演出。原始完整音频与转写仅存本地 .cache/，包内只是少量短节选。",
            "terms_note": "这是真实英文原声播放模式，不是英文 TTS；屏幕中文仅作参考，不会送入语音合成。",
        }, tts_preview_text="", voice_pack_id=pack_id,
    )


MARCUS_AUDIO_REPLAY_STYLE = _make(
    "marcus", style_id="marcus_audio_replay", name="Marcus 原声选段 · 英文原声", short_label="Marcus 原声",
    english="MARCUS DUDLEY · ORIGINAL VOICE REPLAY",
    tagline="播放 Marcus 2025 梅奔 #63 无线电里的真实英文原声：AI 理解你要什么，再从固定片段里挑最贴切的 1–3 段。",
    description="Marcus Dudley 英文原声选段：只播放经人工核读、不含任何真实车手姓名的真实电台节选。AI 只做需求归纳与片段选择，不新写句子；屏幕显示中文摘要和英文原话，支持一键重播，未配置模型时本地规则照样选段。",
    tags=("真实 Marcus 英文原声", "AI 只选段不改写", "1–3 段连播", "可重播/打断", "无非本人姓名称呼"),
)
BONO_AUDIO_REPLAY_STYLE = _make(
    "bono", style_id="bono_audio_replay", name="Bono 原声选段 · 英文原声", short_label="Bono 原声",
    english="PETER BONNINGTON · ORIGINAL VOICE REPLAY",
    tagline="真实 Bono 英文原声：2025 梅奔 #12 车组公开无线电的短句节选，由 AI 理解场上需求后挑 1–3 段连续播出。",
    description="Peter Bonnington（Bono）英文原声选段：真实录音片段，不含任何真实车手姓名；AI 只负责理解与选段。原始公开样本较少，因此每条原声都珍贵且短小；支持重播与打断。此处播放原样真实录音，不叠加文字 TTS 的随机表演。",
    tags=("真实 Bono 英文原声", "2025 梅奔 #12 车组", "AI 只选段", "短小真诚", "可重播/打断"),
)
ADAMI_AUDIO_REPLAY_STYLE = _make(
    "adami", style_id="adami_audio_replay", name="Adami 原声选段 · 英文原声", short_label="Adami 原声",
    english="RICCARDO ADAMI · ORIGINAL VOICE REPLAY",
    tagline="真实 Adami 英文原声：从 2025 法拉利 #44 车组公开无线电中核读出的清晰短句，AI 选段后直接播放原音。",
    description="Riccardo Adami 英文原声选段：受公开样本与口音转写影响，只收录少数高度可靠、无真实车手姓名的真实短句。播放为原始真实录音，保留沉稳诚实气质；屏幕中文解释不会送入 TTS。",
    tags=("真实 Adami 英文原声", "2025 法拉利 #44 车组", "少而可靠的固定短句", "真实录音不换声", "可重播/打断"),
)
BOZZI_AUDIO_REPLAY_STYLE = _make(
    "bozzi", style_id="bozzi_audio_replay", name="Bozzi 原声选段 · 英文原声", short_label="Bozzi 原声",
    english="BRYAN BOZZI · ORIGINAL VOICE REPLAY",
    tagline="真实 Bozzi 英文原声：2025 法拉利 #16 车组里技术流、客气又果断的短口令，AI 归纳需求后播固定原声。",
    description="Bryan Bozzi 英文原声选段：从 2025 法拉利 #16 车组公开电台核读的清晰短句，不含任何真实车手姓名。只播放真实英文原声，不做 TTS 合成或声纹克隆，屏幕中文摘要不盖过原音。",
    tags=("真实 Bozzi 英文原声", "2025 法拉利 #16 车组", "full push / plan B 等真实短句", "AI 只选段", "可重播/打断"),
)
SANTI_AUDIO_REPLAY_STYLE = _make(
    "santi", style_id="santi_audio_replay", name="Santi 原声选段 · 英文原声", short_label="Santi 原声",
    english="CARLO SANTI · ORIGINAL VOICE REPLAY",
    tagline="真实 Santi 英文原声：从 2026 巴塞罗那站之后法拉利 #44 车组公开无线电里核读出的清晰短句，AI 选段后直接播放原音。",
    description="Carlo Santi（2026 法拉利比赛工程师）英文原声选段，语料窗口为巴塞罗那站之后（实际有片段 2026-06-27 至 2026-12-06）：只收录保守核读、不含任何真实车手姓名、不依赖误导性圈数/秒差的真实短句。AI 只负责理解与选段，播放原始真实录音，不合成、不克隆；屏幕中文解释不送入 TTS。",
    tags=("真实 Santi 英文原声", "2026 巴塞罗那站之后", "13 条清晰通用短句", "真实录音不换声", "可重播/打断"),
    corpus_label="2026 巴塞罗那站之后的",
)
RADIO_REPLAY_STYLES = (
    MARCUS_AUDIO_REPLAY_STYLE, BONO_AUDIO_REPLAY_STYLE, ADAMI_AUDIO_REPLAY_STYLE, BOZZI_AUDIO_REPLAY_STYLE, SANTI_AUDIO_REPLAY_STYLE,
)
