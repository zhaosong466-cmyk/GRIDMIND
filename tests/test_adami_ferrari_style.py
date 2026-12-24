from __future__ import annotations

import re
from pathlib import Path

from pitwall.ai.context import build_messages
from pitwall.ai.rules import RULES_KNOWLEDGE_2025, sanitize_response
from pitwall.config import Config
from pitwall.styles import STYLE_REGISTRY, build_style_block, get_style, mock_style_reply, normalize_style_id
from pitwall.telemetry.state import RaceState

STYLE_ID = "adami_ferrari"
SCENES = {
    "qualifying", "sc_vsc", "mistake_contact", "pit_strategy", "tyre_management",
    "wet_weather", "penalty", "triumph", "race_pace",
}


def test_registry_config_and_guard_clean(tmp_path: Path) -> None:
    assert STYLE_ID in STYLE_REGISTRY
    assert normalize_style_id("bad-id") == "default"
    cfg = Config(tmp_path / "c.json")
    cfg.update({"dialogue_style": STYLE_ID})
    assert Config(tmp_path / "c.json").get("dialogue_style") == STYLE_ID

    st = get_style(STYLE_ID)
    assert st.kind == "tts_prompt" and st.short_label == "Adami 风格 🤡"
    assert st.name.endswith("🤡") and "有概率出现马戏团表演" in st.circus_notice
    assert "5%" in st.circus_notice and "1%" in st.circus_notice and "10%" in st.circus_notice
    # Honest provenance: the 2025 public subset is sparse/noisy, so keep the limits visible.
    assert "不是声称真实原话" in st.provenance["note"] and "不克隆" in st.provenance["note"]
    texts = [st.prompt_overlay, *st.preview_lines, st.tts_preview_text]
    texts += [d["engineer"] for d in st.sample_dialogues]
    texts += [str(e.get("engineer", "")) for e in st.exemplars]
    for text in texts:
        if not text:
            continue
        safe, issues = sanitize_response(text)
        assert not issues and safe == text, (text, issues)
    for ex in st.exemplars:
        assert ex["scene"] in SCENES and ex.get("keywords") and ex.get("source_en")
    assert {ex["scene"] for ex in st.exemplars} == SCENES
    assert 28 <= len(st.exemplars) <= 35
    assert 4 <= sum(1 for ex in st.exemplars if ex.get("featured")) <= 6
    for line in (*st.preview_lines, st.tts_preview_text):
        cjk = len(re.findall(r"[\u4e00-\u9fff]", line))
        latin = len(re.findall(r"[A-Za-z]", line))
        assert cjk >= 10 and cjk > latin, line


def test_block_and_messages_include_rules() -> None:
    block = build_style_block(STYLE_ID, user_text="现在进站抢 undercut 怎么样？")
    st = get_style(STYLE_ID)
    assert block and st.prompt_overlay.strip() in block
    assert "只模仿说话方式" in block
    msgs = build_messages(
        system_prompt="BASE", snapshot=RaceState().snapshot(), gear="standard",
        history=[], user_text="现在进站吗", style_block=block,
    )
    sys_texts = [m["content"] for m in msgs if m["role"] == "system"]
    rules_at = max(i for i, t in enumerate(sys_texts) if RULES_KNOWLEDGE_2025 in t)
    style_at = max(i for i, t in enumerate(sys_texts) if st.prompt_overlay.strip() in t)
    assert rules_at <= style_at
    pit = build_style_block(STYLE_ID, user_text="现在进站抢 undercut 吗？")
    tyre = build_style_block(STYLE_ID, user_text="这套轮胎的 deg 太大了怎么办？")
    assert pit != tyre


def test_mock_stream_labelled_and_guard_clean() -> None:
    samples = [
        "现在进站抢 undercut 怎么样？", "这套胎抓地不行，怎么办？", "安全车出来了，现在进吗？",
        "排位 Q3 能拿杆位吗？", "我锁死了，真的很难受。", "我们被罚时了，不公平！",
    ]
    for text in samples:
        m = mock_style_reply(STYLE_ID, kind="reply", user_text=text, snap={"live": True})
        assert m and m.startswith("演示（Adami 风格）"), (text, m)
        safe, issues = sanitize_response(m)
        assert not issues and safe == m, (text, m, issues)
    for snap in ({"live": False}, {"live": True, "session": {"type": "排位赛"}}):
        m = mock_style_reply(STYLE_ID, kind="proactive", trigger={"label": "遥测上线"}, snap=snap)
        assert m and "演示" in m
        safe, issues = sanitize_response(m)
        assert not issues and safe == m
