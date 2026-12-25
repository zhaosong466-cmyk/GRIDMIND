"""GP fixed original-voice playback mode (AI understands, picks fixed clips)."""
from __future__ import annotations

from .base import DialogueStyle

GP_AUDIO_REPLAY_STYLE = DialogueStyle(
    id="gp_audio_replay",
    name="GP 原声选段 · AI 理解后播固定语音",
    short_label="GP 原声选段",
    english="GP ORIGINAL VOICE REPLAY · AI CLIP SELECTOR",
    tagline="AI 结合遥测和你的问题理解场上需求，归纳后从固定 GP 原声库里选 1–3 段真实录音播给你听。",
    description=(
        "这个模式不用 AI 合成新句子：系统内置了一批从 GP 真实电台录音中切出、去除了所有真实车手姓名与误导性圈数的干净通用原声片段。"
        "每次对话或策略触发时，AI 先理解当前赛况与你的问题，归纳出此刻最需要传达的意思，再映射到最合适的 1–3 条固定 GP 原声连续播放。"
        "屏幕上同步显示 AI 的需求判断、播出了哪几句原话及中文意思，并支持一键重播。"
        "支持按键/新提问立即打断；未配置 API、演示模式或模型异常时自动用本地场景规则选段，照样能听。精确排位计时播报保留原清晰念数方式。"
    ),
    tags=("真实 GP 原声播放", "AI 理解需求选段", "1–3 段归纳组合", "可一键重播", "立即打断", "离线兜底选段"),
    kind="gp_audio_replay",
    prompt_overlay="",
    preview_lines=(),
    sample_dialogues=(
        {
            "context": "正赛 · 车手问要不要进站（AI 映射为“确认+进站指令+推进”原声组合）",
            "driver": "现在进站窗口怎么样，能进吗？",
            "engineer": "AI 归纳：进站窗口干净，直接下进站并推进指令 → 选播原声：“Understood. Box.” + “OK, so free to push now.”",
            "source_en": "页面下方「固定 GP 原声库一览」可逐条试听所有真实原声片段",
            "clip_id": "box_understood",
        },
        {
            "context": "排位赛 · 车手冲线跑出好成绩",
            "driver": "这一圈飞得怎么样？",
            "engineer": "AI 归纳：单圈表现极好，直接肯定 → 选播原声：“Mega, mega lap.” 或 “Pure class, mate. Pure class.”",
            "source_en": "AI 根据场上情景从固定原声目录选择最贴切的一段或两段",
            "clip_id": "praise_mega_lap",
        },
    ),
    exemplars=(),
    stats={
        "回答方式": "AI 选段 → 播放真实 GP 原声 MP3（不做 TTS 语音合成，也不做声纹克隆）",
        "原声片段数": "21 条人工核读的干净通用 GP 原声（已剔除全部含真实车手姓名的片段及具体圈数误导）",
        "原声包大小": "约 0.35 MB（本地随软件打包，播放走声卡直出）",
        "单次选段数": "1–3 段（段间留约 0.24 秒自然间隔）",
        "打断与兜底": "按 PTT 或新提问立即停声；无 API/演示/异常时自动本地规则选段",
    },
    provenance={
            "note": "原声取自本地切自 2025 年梅赛德斯 63 号车通道公开电台中 GP 发言的短句（版权归原权利人所有，仅作风格与交互研究用固定语音片段）。生成或显示时绝不出现原服务车手姓名；已剔除全部含真实车手姓名的片段，其余片段也避免特定圈数或秒差误导。语音的文字稿来自本地 ASR 并经人工核读。",
        "terms_note": "此模式直接播放英语 GP 原声，不经中文或英文 TTS 朗读屏幕解释文字（屏幕文字仅供查看，不会念出来盖过原声）。",
    },
    tts_preview_text="",
    voice_pack_id="gp",
)
