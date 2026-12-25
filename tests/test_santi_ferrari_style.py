from __future__ import annotations

import re
from pathlib import Path

import pytest

import pitwall.styles as styles_mod
from pitwall import radio_voice
from pitwall.ai.context import build_messages
from pitwall.ai.rules import RULES_KNOWLEDGE_2025, sanitize_response
from pitwall.audio.engine import AudioEngine
from pitwall.config import Config
from pitwall.driver_names import (
    is_name_restricted_style,
    mentions_original_driver_name,
    neutral_address,
    redact_original_driver_names,
    style_family,
)
from pitwall.ferrari_circus import FERRARI_CIRCUS_IDS, FerrariCircus, is_ferrari_circus_style
from pitwall.styles import STYLE_REGISTRY, build_style_block, get_style, mock_style_reply, normalize_style_id
from pitwall.telemetry.state import RaceState

CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
SCENES = {"qualifying", "sc_vsc", "mistake_contact", "pit_strategy", "tyre_management", "wet_weather", "penalty", "triumph", "race_pace"}
ALL_REAL_NAMES = re.compile(
    r"(?<![A-Za-z])(?:Max|Verstappen|George|Russell|Kimi|Antonelli|Andrea|Lewis|Hamilton|Charles|Leclerc|Norris|Piastri|Sainz|Albon)(?![A-Za-z])",
    re.I,
)
SANTI_IDS = ("santi_ferrari", "santi_ferrari_en", "santi_audio_replay")
EXPECTED_CLIPS = [
    "santi_push_more_gap", "santi_gamble_stay_out", "santi_plan_b_close", "santi_negative_crossover",
    "santi_box_box", "santi_copy", "santi_copy_then_plan_b", "santi_understood", "santi_checking",
    "santi_staying_out", "santi_agree_wait", "santi_penalty_to_serve", "santi_six_laps_short_plan_c",
]


def _runtime_texts(st):
    texts = [("prompt", st.prompt_overlay), ("tts", st.tts_preview_text)]
    for i, p in enumerate(st.preview_lines):
        texts.append((f"preview{i}", p))
    for i, d in enumerate(st.sample_dialogues):
        for k in ("context", "driver", "engineer", "source_en"):
            texts.append((f"sample{i}.{k}", str(d.get(k, ""))))
    for i, e in enumerate(st.exemplars):
        for k in ("context", "driver", "engineer", "source_en"):
            texts.append((f"ex{i}.{k}", str(e.get(k, ""))))
        texts.append((f"ex{i}.keywords", " ".join(map(str, e.get("keywords", [])))))
    return texts


def test_santi_three_editions_are_registered_and_owned() -> None:
    assert len(STYLE_REGISTRY) == 20 and all(sid in STYLE_REGISTRY for sid in SANTI_IDS)
    zh, en, replay = get_style("santi_ferrari"), get_style("santi_ferrari_en"), get_style("santi_audio_replay")
    assert zh.kind == "tts_prompt" and en.kind == "english_original" and replay.kind == "gp_audio_replay"
    assert "卡洛·桑蒂" in zh.name and "Carlo Santi" in zh.description and "Carlo Santi" in en.description
    assert "2026" in en.tagline or "2026" in en.description
    assert "巴塞罗那站之后" in zh.description and "after the 2026 barcelona-catalunya round" in en.description.lower()
    assert "after the Barcelona round" in en.prompt_overlay
    assert replay.voice_pack_id == "santi" and "2026 巴塞罗那站之后" in replay.tagline
    assert len({zh.name, en.name, replay.name}) == 3 and len({zh.short_label, en.short_label, replay.short_label}) == 3
    assert zh.circus_notice == "" and en.circus_notice == "" and replay.circus_notice == ""
    # Adding the calm Santi persona must not silently extend the separately announced Ferrari circus show.
    assert FERRARI_CIRCUS_IDS == frozenset({"adami_ferrari", "bozzi_ferrari", "adami_ferrari_en", "bozzi_ferrari_en"})
    assert all(not is_ferrari_circus_style(sid) for sid in SANTI_IDS)
    plan = FerrariCircus().begin_turn(style_id="santi_ferrari_en", kind="reply", source="text", ack=False, user_text="继续跑")
    assert plan.ferrari is False
    assert normalize_style_id("santi_ferrari_en") == "santi_ferrari_en"
    assert normalize_style_id("santi_unknown") == "default"


def test_santi_config_and_voice_profile_follow_auto(tmp_path: Path) -> None:
    for sid in SANTI_IDS:
        cfg = Config(tmp_path / f"{sid}.json")
        cfg.update({"dialogue_style": sid})
        assert Config(tmp_path / f"{sid}.json").get("dialogue_style") == sid
    cfg = Config(tmp_path / "voice.json")
    cfg.update({"tts_voice_profile": "santi_steady"})
    assert cfg.get("tts_voice_profile") == "santi_steady"
    engine = AudioEngine.__new__(AudioEngine)
    engine.config = cfg
    for sid, expected in (("santi_ferrari", "santi_steady"), ("santi_ferrari_en", "male_clear"), ("santi_audio_replay", "male_clear")):
        engine.config._data["tts_voice_profile"] = "auto"
        engine.config._data["dialogue_style"] = sid
        assert engine._desired_voice_profile() == expected


@pytest.mark.parametrize("sid", ["santi_ferrari", "santi_ferrari_en"])
def test_santi_texts_cover_nine_scenes_and_are_guard_and_name_clean(sid: str) -> None:
    st = get_style(sid)
    assert 28 <= len(st.exemplars) <= 35
    assert {e["scene"] for e in st.exemplars} == SCENES
    assert 2 <= len(st.preview_lines) <= 4 and st.tts_preview_text
    for label, text in _runtime_texts(st):
        assert text and text.strip(), (sid, label)
        assert not ALL_REAL_NAMES.search(text), (sid, label, ALL_REAL_NAMES.search(text).group(0))
        _, issues = sanitize_response(text)
        assert not issues, (sid, label, text[:140], issues)
    for label, text in _runtime_texts(st):
        if label == "prompt" or label.startswith("ex") or label.startswith("sample") or label.startswith("preview") or label == "tts":
            if label.endswith(".driver") or label.endswith(".keywords"):
                continue
            safe, issues = sanitize_response(text)
            assert safe == text and not issues, (sid, label, text[:160], issues)
    # Every runtime/model-visible text of the native English edition is pure English, including its prompt.
    if sid == "santi_ferrari_en":
        for label, text in _runtime_texts(st):
            assert not CJK.search(text), (label, text[:120])
        assert not CJK.search(st.name + st.short_label + st.tagline + st.description + st.english)
    else:
        assert CJK.search(st.prompt_overlay) and "plan B" in st.prompt_overlay and "crossover" in st.prompt_overlay
        for text in [*st.preview_lines, st.tts_preview_text, *(d["engineer"] for d in st.sample_dialogues), *(e["engineer"] for e in st.exemplars)]:
            assert CJK.search(text), text
            for bad in ("作为AI", "作为 AI", "根据规则", "根据2025", "补油", "加油", "仅供参考", "```"):
                assert bad not in text, (bad, text)


def test_santi_prompt_keeps_verified_evidence_separate_from_adaptations() -> None:
    en = get_style("santi_ferrari_en")
    zh = get_style("santi_ferrari")
    joined = "\n".join(e["engineer"] + "\n" + e["source_en"] for e in en.exemplars)
    for quote in (
        "We can push a bit more to close the gap.",
        "If you are happy to stay out, we can gamble.",
        "Copy, then we move to plan B.",
        "We are on plan B, we are getting close.",
        "Negative, negative, we are not in the crossover yet.",
        "We have the penalty to serve.",
    ):
        assert quote in joined, quote
    # Unsupported scenes must be openly labelled as adaptations, never fabricated historical quotations.
    adaptation_sources = [e["source_en"] for e in en.exemplars if e["scene"] in {"triumph"}]
    assert len(adaptation_sources) == 3 and all(any(w in s.lower() for w in ("adaptation", "not a verbatim", "not a quotation", "not one of the verified")) for s in adaptation_sources)
    for e in en.exemplars:
        if e["scene"] == "triumph":
            assert "风格" not in e["source_en"]
    assert "只采纳" not in zh.description or "19" in zh.description
    assert "only 19 units were adopted" in en.stats["Final audited evidence"] or "only 19" in en.stats["Final audited evidence"]
    assert "44" in zh.stats["自动精筛的 Santi 候选集"] and "19" in zh.stats["逐条核读后的最终采纳"]
    assert "3.26" in zh.stats["语速特征（实测）"] and "8.5" in zh.stats["句长分布（实测）"] and "0.41" in zh.stats["接话延迟与音高（实测）"]
    assert "3.26" in en.stats["Measured pace"] and "8.5" in en.stats["Turn length"] and "0.41" in en.stats["Reply lag & pitch"]
    assert "36.5" in joined and "historical example" in joined.lower()


def test_santi_block_injection_keeps_rules_and_refuses_replay_prompt() -> None:
    for sid in ("santi_ferrari", "santi_ferrari_en"):
        st = get_style(sid)
        block = build_style_block(sid, user_text="Should we box now for the undercut?" if sid.endswith("_en") else "现在进站抢 undercut 吗？", gear="standard")
        assert block and st.prompt_overlay.strip() in block
        assert ("Driver:" in block and "You:" in block) if sid.endswith("_en") else ("车手：" in block and "你：" in block)
        msgs = build_messages(
            system_prompt="BASE", snapshot=RaceState().snapshot(), gear="standard",
            history=[], user_text="现在进站吗", style_block=block,
        )
        sys_texts = [m["content"] for m in msgs if m["role"] == "system"]
        assert any(RULES_KNOWLEDGE_2025 in t for t in sys_texts)
        assert any(st.prompt_overlay.strip() in t for t in sys_texts)
        rules_i = next(i for i, t in enumerate(sys_texts) if RULES_KNOWLEDGE_2025 in t)
        style_i = next(i for i, t in enumerate(sys_texts) if st.prompt_overlay.strip() in t and RULES_KNOWLEDGE_2025 not in t)
        assert rules_i < style_i
    assert build_style_block("santi_audio_replay", user_text="进站") == ""


def test_santi_mock_replies_are_labelled_in_style_and_guarded(monkeypatch: pytest.MonkeyPatch) -> None:
    zh_cases = [
        ("现在进站吗？", ("进站", "plan B", "box")),
        ("这套胎没抓地，怎么保胎？", ("管", "轮胎", "tyres")),
        ("安全车刚出来，我该怎么做？", ("delta", "稳住")),
        ("我锁死了，sorry。", ("重新", "下一个弯", "过去了")),
        ("我们赢了！", ("享受", "做到了", "漂亮")),
        ("现在可以再 push 吗？", ("push", "gap")),
        ("我们被罚时了，太不公平。", ("罚时", "不会变")),
        ("下雨了怎么办？", ("把车留在路上", "动作放顺")),
        ("hello", ("收到", "节奏")),
    ]
    for q, needles in zh_cases:
        m = mock_style_reply("santi_ferrari", kind="reply", user_text=q, snap={"live": True})
        assert m and m.startswith("演示（Santi 风格）：")
        assert any(n in m for n in needles), (q, m)
        safe, issues = sanitize_response(m)
        assert not issues and safe == m and not ALL_REAL_NAMES.search(m)
    assert "遥测" in mock_style_reply("santi_ferrari", user_text="", snap={"live": False})

    en_cases = [
        ("Should we box now? Any undercut chance?", ("plan B", "stay out", "gamble")),
        ("These tyres have no grip at all.", ("Negative, negative", "crossover")),
        ("Safety car is out, what now?", ("delta", "calm")),
        ("I made a mistake, sorry.", ("It's done", "Reset")),
        ("We won! P1!", ("We got there", "Enjoy it")),
        ("Can we push a bit more for pace?", ("push a bit more", "gap")),
        ("We have a penalty.", ("penalty", "Nothing changes")),
        ("Hello there.", ("Copy", "rhythm")),
    ]
    for q, needles in en_cases:
        m = mock_style_reply("santi_ferrari_en", kind="reply", user_text=q, snap={"live": True})
        assert m and m.startswith("Demo (Santi English TTS): ") and not CJK.search(m), (q, m)
        assert any(n in m for n in needles), (q, m)
        safe, issues = sanitize_response(m)
        assert not issues and safe == m and not ALL_REAL_NAMES.search(m)
    m = mock_style_reply("santi_ferrari_en", kind="proactive", trigger={"label": "轮胎温度偏高"}, snap={"live": True})
    assert m and m.startswith("Demo (Santi English TTS): ") and not CJK.search(m)
    assert "Telemetry is not connected" in mock_style_reply("santi_ferrari_en", snap={"live": False})
    # The deterministic mock boundary also redacts a leaked original-driver name.
    monkeypatch.setattr(styles_mod, "_mock_style_reply_unfiltered", lambda *a, **k: "Lewis, box box. Hamilton is pushing.")
    assert mock_style_reply("santi_ferrari_en", user_text="box") == "mate, box box. mate is pushing."
    assert mock_style_reply("santi_ferrari", user_text="box") == "伙计, box box. 伙计 is pushing."


def test_santi_driver_name_redaction_covers_chinese_english_replay() -> None:
    for sid in SANTI_IDS:
        assert style_family(sid) == "santi" and is_name_restricted_style(sid)
        assert neutral_address(sid) == ("伙计" if sid == "santi_ferrari" else "mate")
    assert redact_original_driver_names("Lewis，稳住。Hamilton 在后面。", "santi_ferrari") == "伙计，稳住。伙计 在后面。"
    assert redact_original_driver_names("刘易斯，加油。汉密尔顿，注意。", "santi_ferrari") == "伙计，加油。伙计，注意。"
    assert redact_original_driver_names("Stay out, Lewis. Hamilton is pushing.", "santi_ferrari_en") == "Stay out, mate. mate is pushing."
    assert redact_original_driver_names("Box, box, Lewis.", "santi_audio_replay") == "Box, box, mate."
    # Ordinary words containing these letters are not touched.
    assert redact_original_driver_names("Maximum pace, leeway on the straight.", "santi_ferrari_en") == "Maximum pace, leeway on the straight."
    for text in ("Lewis said it.", "Hamilton is faster."):
        assert mentions_original_driver_name(text, "santi_ferrari_en")
    st = get_style("santi_ferrari_en")
    for label, text in _runtime_texts(st):
        assert not mentions_original_driver_name(text, "santi_ferrari_en"), (label, text[:100])


def test_santi_original_voice_pack_is_small_nameless_and_real_audio() -> None:
    assert radio_voice.pack_id_for_style("santi_audio_replay") == "santi"
    assert radio_voice.pack_id_for_style("adami_audio_replay") == "adami" and radio_voice.pack_id_for_style("santi_ferrari_en") is None
    pack = radio_voice.load_pack("santi")
    assert pack["engineer_label"] == "Santi" and pack["total_count"] == 13
    clips = pack["clips"]
    assert [c["id"] for c in clips] == EXPECTED_CLIPS and len(set(EXPECTED_CLIPS)) == 13
    mp3_total = 0
    for c in clips:
        assert c["text_en"] and c["zh_summary"] and c["keywords"] and c["scenes"] and c["tags"]
        assert not ALL_REAL_NAMES.search(c["text_en"]), (c["id"], c["text_en"])
        assert not ALL_REAL_NAMES.search(c["zh_summary"]) and not mentions_original_driver_name(c["text_en"], "santi_audio_replay")
        # No catalogue line may contain specific lap/sector-time numbers or a penalty duration that could be mistaken for today's telemetry.
        assert not re.search(r"\d\.\d|\bsix laps\b", c["text_en"].lower().replace("six laps short", "")), c["id"]
        p = radio_voice.clip_mp3_path("santi", c["id"])
        assert p is not None and p.exists() and p.parent == radio_voice.pack_dir("santi")
        assert p.stat().st_size > 3000
        mp3_total += p.stat().st_size
    assert mp3_total == pack["total_bytes"] and 200_000 < mp3_total < 250_000
    assert radio_voice.clip_mp3_path("santi", "adami_copy_that") is None
    assert radio_voice.clip_mp3_path("santi", "../../config") is None
    assert radio_voice.public_clip_brief("santi", "santi_negative_crossover")["text_en"] == "Negative, negative, we are not in the crossover yet."
    wav, dur, valid = radio_voice.build_combined_wav("santi", ["santi_push_more_gap", "santi_gamble_stay_out", "not_a_clip"], max_clips=3)
    assert wav[:4] == b"RIFF" and dur > 4.5 and valid == ["santi_push_more_gap", "santi_gamble_stay_out"]
    # Local fallback selection must only ever return packaged IDs and match the main intents.
    assert "santi_box_box" in radio_voice.local_select("santi", "现在进站吗？", None, {"session": {"type": "排位赛"}}, max_clips=2)
    assert "santi_penalty_to_serve" in radio_voice.local_select("santi", "这个罚时要服多久？", None, {"session": {"type": "正赛"}}, max_clips=2)
    assert any(x in {"santi_negative_crossover", "santi_gamble_stay_out"} for x in radio_voice.local_select("santi", "轮胎没抓地，湿地要不要换胎？", None, {"session": {"type": "正赛"}}, max_clips=2))
    chosen = radio_voice.local_select("santi", "随便聊聊", None, {"session": {"type": "正赛"}}, max_clips=2)
    assert chosen and all(cid in EXPECTED_CLIPS for cid in chosen)
    # Every packaged clip decodes through the same WAV builder the app uses.
    for cid in EXPECTED_CLIPS:
        pcm, sr = radio_voice._decode_clip_pcm("santi", cid)
        assert sr == radio_voice.TARGET_SR and pcm.size > sr * 0.4
