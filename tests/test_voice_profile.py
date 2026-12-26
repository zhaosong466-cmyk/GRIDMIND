from __future__ import annotations

import io
import wave
from pathlib import Path

import pytest

from pitwall.audio.bilingual import VOICE_PROFILES, BilingualLocalTTS
from pitwall.audio.engine import AudioEngine
from pitwall.config import Config


def test_config_tts_voice_profile_validation(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "cfg.json")
    assert cfg.get("tts_voice_profile") == "auto"
    cfg.update({"tts_voice_profile": "gp_baritone"})
    assert Config(tmp_path / "cfg.json").get("tts_voice_profile") == "gp_baritone"
    for pid in ("marcus_warm", "bono_warm", "adami_steady", "bozzi_clear", "santi_steady", "will_bright", "tom_calm"):
        cfg.update({"tts_voice_profile": pid})
        assert Config(tmp_path / "cfg.json").get("tts_voice_profile") == pid
    cfg.update({"tts_voice_profile": "unknown-voice"})
    assert cfg.get("tts_voice_profile") == "auto"


def test_audio_engine_auto_voice_profile_mapping(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "cfg.json")
    engine = AudioEngine.__new__(AudioEngine)
    engine.config = cfg
    assert engine._desired_voice_profile() == "female_default"

    cfg._data["dialogue_style"] = "gp_lambiase"
    assert engine._desired_voice_profile() == "gp_baritone"

    cfg._data["dialogue_style"] = "gp_lambiase_en"
    assert engine._desired_voice_profile() == "male_clear"

    cfg._data["dialogue_style"] = "gp_audio_replay"
    assert engine._desired_voice_profile() == "male_clear"

    # New radio styles follow a matching generic male preset (never the female default).
    expected = {
        "marcus_mercedes": "marcus_warm", "bono_mercedes": "bono_warm",
        "adami_ferrari": "adami_steady", "bozzi_ferrari": "bozzi_clear",
        "marcus_mercedes_en": "male_clear", "bono_mercedes_en": "male_clear",
        "adami_ferrari_en": "male_clear", "bozzi_ferrari_en": "male_clear",
        "marcus_audio_replay": "male_clear", "bono_audio_replay": "male_clear",
        "adami_audio_replay": "male_clear", "bozzi_audio_replay": "male_clear",
        "santi_ferrari": "santi_steady", "santi_ferrari_en": "male_clear", "santi_audio_replay": "male_clear",
        "will_joseph": "will_bright", "will_joseph_en": "male_clear",
        "tom_stallard": "tom_calm", "tom_stallard_en": "male_clear",
    }
    for style_id, pid in expected.items():
        cfg._data.pop("tts_voice_profile", None)
        cfg._data["tts_voice_profile"] = "auto"
        cfg._data["dialogue_style"] = style_id
        assert engine._desired_voice_profile() == pid
        assert VOICE_PROFILES[pid]["zh_model"] == "zh_CN-chaowen-medium.onnx"
        assert VOICE_PROFILES[pid]["en_model"] == "en_GB-northern_english_male-medium.onnx"
        assert -3.0 <= VOICE_PROFILES[pid]["zh_pitch"] <= 0.0
        assert 0.95 <= VOICE_PROFILES[pid]["rate_mult"] <= 1.08

    # Original styles keep original voice unless user explicitly overrides
    for s in ("default", "original_english"):
        cfg._data["dialogue_style"] = s
        assert engine._desired_voice_profile() == "female_default"

    # Explicit user override beats auto rule
    cfg._data["dialogue_style"] = "default"
    cfg._data["tts_voice_profile"] = "gp_baritone"
    assert engine._desired_voice_profile() == "gp_baritone"
    cfg._data["dialogue_style"] = "gp_lambiase"
    cfg._data["tts_voice_profile"] = "male_clear"
    assert engine._desired_voice_profile() == "male_clear"


def test_bilingual_voice_profile_switching_and_real_male_synthesis() -> None:
    tts = BilingualLocalTTS(rate=1.0)
    tts.apply_profile("not-a-profile")
    assert tts.profile_id == "female_default"

    piper_dir = Path(__file__).resolve().parents[1] / "models" / "piper"
    male_zh = piper_dir / "zh_CN-chaowen-medium.onnx"
    male_en = piper_dir / "en_GB-northern_english_male-medium.onnx"
    if not male_zh.exists() or not male_en.exists():
        pytest.skip("Male voice models not downloaded in this environment")

    # Preview override via profile kwarg must not mutate persistent profile
    tts.apply_profile("female_default")
    w = tts.synthesize("进，box box。出站窗口干净，出去直接 push。", profile="gp_baritone")
    with wave.open(io.BytesIO(w), "rb") as wf:
        assert wf.getnchannels() == 1 and wf.getnframes() > 20000
    assert tts.profile_id == "female_default"
    # Verify real Piper male Chinese was used, not SAPI fallback
    assert tts.last_backend == "bilingual-piper"
    zh_male_engine = tts._zh_cache.get("zh_CN-chaowen-medium.onnx")
    assert zh_male_engine is not None and zh_male_engine.last_backend == "piper"

    # Persistent switch applies to subsequent synthesis
    tts.apply_profile("gp_baritone")
    assert tts.current_profile_meta()["zh_pitch"] == VOICE_PROFILES["gp_baritone"]["zh_pitch"]
    w2 = tts.synthesize("Copy, push now.")
    assert w2 and len(w2) > 5000


def test_service_style_preview_uses_gp_baritone_for_gp_style(tmp_path: Path) -> None:
    import asyncio
    from pitwall.service import EngineerService
    from pitwall.telemetry.state import RaceState

    class FakeAudio:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str | None]] = []

        def preview_tts(self, text: str, profile_id=None) -> dict:
            self.calls.append((text, profile_id))
            return {"ok": True, "message": "试听中"}

    cfg = Config(tmp_path / "c.json")
    fake = FakeAudio()
    svc = EngineerService(cfg, RaceState(), audio=fake, mock=True)

    async def run() -> None:
        await svc.preview_style_tts("gp_lambiase")
        assert fake.calls and fake.calls[-1][1] == "gp_baritone"
        await svc.preview_style_tts("gp_lambiase_en")
        assert fake.calls and fake.calls[-1][1] == "male_clear"
        for sid, pid in (("marcus_mercedes", "marcus_warm"), ("bono_mercedes", "bono_warm"), ("adami_ferrari", "adami_steady"), ("bozzi_ferrari", "bozzi_clear"), ("santi_ferrari", "santi_steady"), ("santi_ferrari_en", "male_clear"), ("will_joseph", "will_bright"), ("will_joseph_en", "male_clear"), ("tom_stallard", "tom_calm"), ("tom_stallard_en", "male_clear")):
            await svc.preview_style_tts(sid)
            assert fake.calls and fake.calls[-1][1] == pid
    asyncio.run(run())


def test_new_radio_profiles_synthesize_with_generic_piper_male() -> None:
    piper_dir = Path(__file__).resolve().parents[1] / "models" / "piper"
    if not (piper_dir / "zh_CN-chaowen-medium.onnx").exists() or not (piper_dir / "en_GB-northern_english_male-medium.onnx").exists():
        pytest.skip("Male voice models not downloaded in this environment")
    tts = BilingualLocalTTS(rate=1.0)
    for pid in ("marcus_warm", "bono_warm", "adami_steady", "bozzi_clear", "santi_steady", "will_bright", "tom_calm"):
        wav = tts.synthesize("收到，box box。稳住节奏，push now。", profile=pid)
        with wave.open(io.BytesIO(wav), "rb") as wf:
            assert wf.getnchannels() == 1 and wf.getnframes() > 16000
        assert tts.last_backend == "bilingual-piper", pid
        # Preview override never mutates the persisted/current profile.
        assert tts.profile_id == "female_default"


def test_gp_lambiase_en_block_scene_matching_and_rule_guard() -> None:
    from pitwall.styles import build_style_block, get_style
    st = get_style("gp_lambiase_en")
    assert st.id in ("gp_lambiase_en",) and st.kind == "english_original"
    b_pit = build_style_block("gp_lambiase_en", user_text="Should we pit now to undercut the car ahead?")
    assert "Driver:" in b_pit and "You:" in b_pit and "【本轮" not in b_pit
    b_sc = build_style_block("gp_lambiase_en", user_text="Safety car is out, how long left?")
    assert b_sc != b_pit
    b_pen = build_style_block("gp_lambiase_en", user_text="I got a track limits penalty, what's happening?")
    assert "track limit" in b_pen.lower() or "penalty" in b_pen.lower()
