from __future__ import annotations

import asyncio
import io
import re
import wave
from pathlib import Path
from typing import Any

import pytest

import pitwall.styles as styles_mod
from pitwall.ai.context import build_messages
from pitwall.ai.rules import RULES_KNOWLEDGE_2025, sanitize_response
from pitwall.audio.bilingual import VOICE_PROFILES, BilingualLocalTTS
from pitwall.audio.engine import AudioEngine
from pitwall.config import Config
from pitwall.driver_names import (
    is_name_restricted_style,
    mentions_original_driver_name,
    neutral_address,
    redact_original_driver_names,
    style_family,
)
from pitwall.ferrari_circus import FERRARI_CIRCUS_IDS, is_ferrari_circus_style
from pitwall.service import EngineerService
from pitwall.styles import STYLE_REGISTRY, build_style_block, get_style, mock_style_reply, normalize_style_id
from pitwall.telemetry.state import RaceState

CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
SCENES = {
    "qualifying", "sc_vsc", "mistake_contact", "pit_strategy", "tyre_management",
    "wet_weather", "penalty", "triumph", "race_pace",
}
ZH_IDS = ("will_joseph", "tom_stallard")
EN_IDS = ("will_joseph_en", "tom_stallard_en")
ALL_IDS = ZH_IDS + EN_IDS
ALL_REAL_NAMES = re.compile(
    r"(?<![A-Za-z])(?:Max|Verstappen|George|Russell|Kimi|Antonelli|Andrea|Lewis|Hamilton|Charles|Leclerc|Norris|Piastri|Sainz|Albon|Lando|Oscar)(?![A-Za-z])"
    r"|兰多|诺里斯|奥斯卡|皮亚斯特里",
    re.I,
)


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


def test_mclaren_styles_registered_and_owned():
    assert len(STYLE_REGISTRY) == 24
    zh_w, en_w = get_style("will_joseph"), get_style("will_joseph_en")
    zh_t, en_t = get_style("tom_stallard"), get_style("tom_stallard_en")
    assert zh_w.kind == "tts_prompt" and en_w.kind == "english_original"
    assert zh_t.kind == "tts_prompt" and en_t.kind == "english_original"
    assert "Will Joseph" in zh_w.description and "2026" in zh_w.description and "15.8 MB" in zh_w.description
    assert "Tom Stallard" in zh_t.description and "2026" in zh_t.description and "8.9 MB" in zh_t.description
    assert "23" in zh_w.stats["逐条核读后的最终采纳"]
    assert "25 distinct verified clean turns" in en_w.stats["Final audited evidence"]
    assert "12 个可回查的来源轮次" in zh_t.stats["逐条核读后的最终采纳"]
    assert "12 traceable source turns" in en_t.stats["Final audited evidence"]
    assert "will_joseph" not in str(zh_t.prompt_overlay) and "Will Joseph" not in zh_t.prompt_overlay
    assert "Tom Stallard" not in zh_w.prompt_overlay
    for sid in ALL_IDS:
        st = get_style(sid)
        assert st.circus_notice == "" and st.voice_pack_id == ""
        assert not is_ferrari_circus_style(sid)
        assert st.id in STYLE_REGISTRY
    assert FERRARI_CIRCUS_IDS == frozenset({"adami_ferrari", "bozzi_ferrari", "adami_ferrari_en", "bozzi_ferrari_en"})
    assert len({get_style(s).name for s in ALL_IDS}) == 4 and len({get_style(s).short_label for s in ALL_IDS}) == 4


@pytest.mark.parametrize("sid", ALL_IDS)
def test_config_and_voice_profile_mapping(sid: str, tmp_path: Path):
    cfg = Config(tmp_path / f"{sid}.json")
    cfg.update({"dialogue_style": sid})
    assert Config(tmp_path / f"{sid}.json").get("dialogue_style") == sid
    cfg.update({"dialogue_style": "bad-mclaren-id"})
    assert cfg.get("dialogue_style") == "default"
    engine = AudioEngine.__new__(AudioEngine)
    engine.config = cfg
    expected = {"will_joseph": "will_bright", "tom_stallard": "tom_calm"}.get(sid, "male_clear")
    cfg._data["tts_voice_profile"] = "auto"
    cfg._data["dialogue_style"] = sid
    assert engine._desired_voice_profile() == expected
    for pid in ("will_bright", "tom_calm"):
        cfg.update({"tts_voice_profile": pid})
        assert cfg.get("tts_voice_profile") == pid


@pytest.mark.parametrize("sid", ALL_IDS)
def test_texts_cover_nine_scenes_guard_clean_and_nameless(sid: str):
    st = get_style(sid)
    assert 28 <= len(st.exemplars) <= 35
    assert {e["scene"] for e in st.exemplars} == SCENES
    assert 4 <= sum(1 for e in st.exemplars if e.get("featured")) <= 6
    assert 2 <= len(st.preview_lines) <= 4 and st.tts_preview_text
    for label, text in _runtime_texts(st):
        assert text and text.strip(), (sid, label)
        assert not ALL_REAL_NAMES.search(text), (sid, label, text)
        assert not mentions_original_driver_name(text, sid), (sid, label, text)
        safe, issues = sanitize_response(text, language="en" if sid.endswith("_en") else "zh")
        assert not issues and safe == text, (sid, label, issues, text)
        if label.startswith("ex") and not label.endswith((".context", ".keywords")) or label in {"tts"} or label.startswith("preview"):
            for bad in ("作为AI", "作为 AI", "根据规则", "根据2025", "补油", "加油", "仅供参考", "```"):
                assert bad not in text, (sid, bad, text)
    if sid in EN_IDS:
        for label, text in _runtime_texts(st):
            assert not CJK.search(text), (sid, label, text[:120])
        assert not CJK.search(st.name + st.short_label + st.tagline + st.description + st.english)
        for line in [*st.preview_lines, st.tts_preview_text, *(e["engineer"] for e in st.exemplars)]:
            assert CJK is not None and not CJK.search(line)
    else:
        for text in [*st.preview_lines, st.tts_preview_text, *(e["engineer"] for e in st.exemplars)]:
            assert CJK.search(text), text
        assert "mate" in st.prompt_overlay or "Sorry" in st.prompt_overlay
    assert "adaptation" in "\n".join(e["source_en"] for e in st.exemplars).lower()


@pytest.mark.parametrize("sid", ALL_IDS)
def test_block_injection_keeps_rules_and_style(sid: str):
    st = get_style(sid)
    query = "Should we box now for the undercut?" if sid in EN_IDS else "现在进站抢 undercut 吗？"
    block = build_style_block(sid, user_text=query, gear="standard")
    assert block and st.prompt_overlay.strip() in block
    msgs = build_messages(system_prompt="BASE", snapshot=RaceState().snapshot(), gear="standard", history=[], user_text=query, style_block=block)
    sys_texts = [m["content"] for m in msgs if m["role"] == "system"]
    rules_i = next(i for i, t in enumerate(sys_texts) if RULES_KNOWLEDGE_2025 in t)
    style_i = next(i for i, t in enumerate(sys_texts) if st.prompt_overlay.strip() in t and RULES_KNOWLEDGE_2025 not in t)
    assert rules_i < style_i


def test_mock_replies_labelled_and_name_redacted(monkeypatch: pytest.MonkeyPatch):
    prompts = {
        "will_joseph": ["现在进站吗", "轮胎没抓地", "安全车出来", "我锁死了 sorry", "我们赢了 pole", "刹车传感器故障"],
        "tom_stallard": ["Plan A 还是进站", "雨大要不要换胎", "轮胎很冷", "赛道限制罚时", "我们赢了拿积分"],
        "will_joseph_en": ["Should we pit box now?", "tyres soft feel", "safety car delta", "I made a mistake sorry", "We won pole"],
        "tom_stallard_en": ["plan A or box?", "rain wet track", "tyres cold grip", "penalty track limits", "good points win"],
    }
    prefixes = {
        "will_joseph": "演示（Will 风格）：",
        "tom_stallard": "演示（Tom 风格）：",
        "will_joseph_en": "Demo (Will English TTS): ",
        "tom_stallard_en": "Demo (Tom English TTS): ",
    }
    for sid in ALL_IDS:
        for q in prompts[sid]:
            m = mock_style_reply(sid, kind="reply", user_text=q, snap={"live": True})
            assert m and m.startswith(prefixes[sid]), (sid, q, m)
            safe, issues = sanitize_response(m)
            assert not issues and safe == m
            assert not ALL_REAL_NAMES.search(m)
            if sid in EN_IDS:
                assert not CJK.search(m), (sid, m)
        off = mock_style_reply(sid, user_text="hi", snap={"live": False})
        assert off and off.startswith(prefixes[sid])
    monkeypatch.setattr(
        styles_mod, "_mock_style_reply_unfiltered",
        lambda *a, **k: "Lando, box. Norris is close. Oscar, 兰多·诺里斯, 皮亚斯特里！",
    )
    w_en = mock_style_reply("will_joseph_en", user_text="box")
    w_zh = mock_style_reply("will_joseph", user_text="box")
    t_en = mock_style_reply("tom_stallard_en", user_text="box")
    assert "Lando" not in w_en and "Norris" not in w_en and "mate" in w_en
    assert "兰多" not in w_zh and "诺里斯" not in w_zh and "伙计" in w_zh
    assert "Oscar" not in t_en and "皮亚斯特里" not in t_en and "mate" in t_en


def test_driver_name_redaction_family_scope():
    for sid in ("will_joseph", "will_joseph_en"):
        assert style_family(sid) == "will" and is_name_restricted_style(sid)
        assert neutral_address(sid) == ("伙计" if sid == "will_joseph" else "mate")
    for sid in ("tom_stallard", "tom_stallard_en"):
        assert style_family(sid) == "tom" and is_name_restricted_style(sid)
        assert neutral_address(sid) == ("伙计" if sid == "tom_stallard" else "mate")
    assert redact_original_driver_names("Stay out, Lando. Norris is close.", "will_joseph_en") == "Stay out, mate. mate is close."
    assert redact_original_driver_names("稳住，兰多·诺里斯。", "will_joseph") == "稳住，伙计。"
    assert redact_original_driver_names("Box, Oscar. Piastri 在后。", "tom_stallard") == "Box, 伙计. 伙计 在后。"
    # Oscar is case-sensitive so lowercase common non-name text is not mangled.
    assert redact_original_driver_names("Oscar-winning pace, Piastri ahead.", "tom_stallard_en").startswith("mate-winning pace")
    assert redact_original_driver_names("Lando Norris is fast.", "default") == "Lando Norris is fast."
    assert redact_original_driver_names("Oscar Piastri is fast.", "original_english") == "Oscar Piastri is fast."
    assert mentions_original_driver_name("Norris behind", "will_joseph_en")
    assert not mentions_original_driver_name("leeway and will power", "will_joseph_en")


class _RecordingAudio:
    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.previews: list[tuple[str, str | None]] = []

    def preview_tts(self, text: str, profile_id: str | None = None) -> dict[str, Any]:
        self.previews.append((text, profile_id))
        self.spoken.append(text)
        return {"ok": True, "message": "试听中"}

    def _enqueue_speech(self, text: str, *a, **k) -> None:
        self.spoken.append(text)

    def enqueue_speech(self, text: str, *a, **k) -> None:
        self.spoken.append(text)

    def speak(self, text: str, *a, **k) -> None:
        self.spoken.append(text)

    def play_clip_wav(self, *a, **k) -> None:
        return None

    def __getattr__(self, name: str):
        def _noop(*a, **k):
            return None
        return _noop


def test_preview_tts_uses_expected_profiles(tmp_path: Path):
    async def run():
        cfg = Config(tmp_path / "p.json")
        audio = _RecordingAudio()
        svc = EngineerService(cfg, RaceState(), audio=audio, mock=True)
        for sid, expected in (("will_joseph", "will_bright"), ("will_joseph_en", "male_clear"), ("tom_stallard", "tom_calm"), ("tom_stallard_en", "male_clear")):
            out = await svc.preview_style_tts(sid)
            assert out["ok"] and audio.previews[-1][1] == expected
    asyncio.run(run())


def test_trial_and_stream_redact_simulated_name_leaks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from pitwall.service import OpenAICompatClient

    class FakeClient:
        def __init__(self, settings):
            pass

        async def complete(self, messages, max_tokens=None, temperature=None):
            return "Stay out, Lando. Norris is closing. 兰多·诺里斯在后。"

        stream_texts = ("Stay out, Oscar. ", "Piastri is close. ", "皮亚斯特里在后面。")

        def stream(self, messages, max_tokens=None, temperature=None):
            async def gen():
                for chunk in FakeClient.stream_texts:
                    yield chunk
            return gen()

    monkeypatch.setattr("pitwall.service.OpenAICompatClient", FakeClient)

    async def run():
        for sid, stream_chunks, leak_words in (
            ("will_joseph_en", ("Stay out, Lando. ", "Norris is closing. ", "兰多·诺里斯在后。"), ("Lando", "Norris", "兰多", "诺里斯")),
            ("tom_stallard", ("Stay out, Oscar. ", "Piastri is close. ", "皮亚斯特里在后面。"), ("Oscar", "Piastri", "皮亚斯特里")),
        ):
            FakeClient.stream_texts = stream_chunks
            cfg = Config(tmp_path / f"trial_{sid}.json")
            cfg.update({"dialogue_style": sid, "llm_api_key": "unit-test-placeholder-not-a-real-credential"})
            cfg.set_runtime("tts_enabled", True)
            svc = EngineerService(cfg, RaceState(), audio=_RecordingAudio(), mock=False)
            trial = await svc.preview_style_trial(sid, "现在要不要进站抢 undercut？")
            assert trial["ok"] and trial["simulated"] is False
            for w in leak_words:
                assert w not in trial["text"], (sid, trial["text"])

            # Live generation stream path (submit_text + current task) must redact both UI and speech pieces.
            svc2 = EngineerService(cfg, RaceState(), audio=_RecordingAudio(), mock=False)
            await svc2.submit_text("现在进站吗？")
            if svc2._current_task is not None:
                await asyncio.wait_for(svc2._current_task, timeout=5)
            await asyncio.sleep(0.05)
            last_text = svc2.messages[-1]["text"] if svc2.messages else ""
            spoken_text = " ".join(str(getattr(x, "text", "")) if not isinstance(x, str) else x for x in (svc2.audio.spoken if svc2.audio else []))
            joined = last_text + " " + spoken_text
            for w in leak_words:
                assert w not in joined, (sid, joined)
    asyncio.run(run())


def test_new_voice_presets_real_piper_synthesis():
    piper_dir = Path(__file__).resolve().parents[1] / "models" / "piper"
    if not (piper_dir / "zh_CN-chaowen-medium.onnx").exists() or not (piper_dir / "en_GB-northern_english_male-medium.onnx").exists():
        pytest.skip("Generic male Piper models not installed")
    tts = BilingualLocalTTS(rate=1.0)
    for pid in ("will_bright", "tom_calm"):
        assert VOICE_PROFILES[pid]["zh_pitch"] >= -3.0
        wav = tts.synthesize("收到，stay out。现在哪个弯最湿？", profile=pid)
        with wave.open(io.BytesIO(wav), "rb") as wf:
            assert wf.getnchannels() == 1 and wf.getnframes() > 16000
        assert tts.last_backend == "bilingual-piper"
        assert tts.profile_id == "female_default"


def test_styles_public_dict_exposes_four_new_cards():
    from pitwall.styles import list_styles_public
    cards = {c["id"]: c for c in list_styles_public()}
    for sid in ALL_IDS:
        assert sid in cards and cards[sid]["exemplar_count"] == 30
