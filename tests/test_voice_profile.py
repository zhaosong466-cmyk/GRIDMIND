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
    cfg.update({"tts_voice_profile": "unknown-voice"})
    assert cfg.get("tts_voice_profile") == "auto"


def test_audio_engine_auto_voice_profile_mapping(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "cfg.json")
    engine = AudioEngine.__new__(AudioEngine)
    engine.config = cfg
    assert engine._desired_voice_profile() == "female_default"

    cfg._data["dialogue_style"] = "gp_lambiase"
    assert engine._desired_voice_profile() == "gp_baritone"

    cfg._data["dialogue_style"] = "gp_audio_replay"
    assert engine._desired_voice_profile() == "male_clear"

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
    asyncio.run(run())
