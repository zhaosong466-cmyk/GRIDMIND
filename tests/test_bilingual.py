from __future__ import annotations

import io
import wave
from pathlib import Path

import pytest

from pitwall.audio.bilingual import BilingualLocalTTS, _english_clean, _expand_acronyms, split_language_runs


def test_mixed_language_split_preserves_english_terms_and_order() -> None:
    text = "现在 DRS 已打开，ERS 百分之七十，用 undercut/overcut 超 MGU-K 和 F1。"
    assert split_language_runs(text) == [
        ("zh", "现在"), ("en", "DRS"), ("zh", "已打开，"), ("en", "ERS"),
        ("zh", "百分之七十，用"), ("en", "undercut/overcut"), ("zh", "超"),
        ("en", "MGU-K"), ("zh", "和"), ("en", "F1"), ("zh", "。"),
    ]


def test_english_cleaning_and_acronym_expansion_keep_english_readable() -> None:
    cleaned = _english_clean("**Undercut** ahead: DRS enabled, 78% ERS, 290 km/h. https://example.test")
    assert "**" not in cleaned and "https:" not in cleaned
    assert "78 percent" in cleaned and "kilometers per hour" in cleaned
    expanded = _expand_acronyms("DRS ERS VSC MGU-K MGU-H F1 ICE ABS API")
    assert expanded == "D R S E R S V S C M G U K M G U H F one I C E A B S A P I"
    # Lowercase words inside racing phrases remain whole English words.
    assert _expand_acronyms("Use undercut and Safety Car") == "Use undercut and Safety Car"


def test_real_bilingual_speech_synthesis_switches_voices(tmp_path: Path) -> None:
    tts = BilingualLocalTTS(rate=1.0)
    ok, info = tts.available()
    assert ok and "双语" in info
    if tts.en is None:
        pytest.skip("English voice model not installed")
    # Pure English stays on the English voice; mixed uses both voices.
    en = tts.synthesize("Undercut the car ahead. DRS is available on the main straight.")
    assert tts.last_backend == "bilingual-en-piper"
    mixed = tts.synthesize("现在 DRS 打开，ERS 百分之七十，用 undercut 超过前面的 Alpha，注意 MGU-K 的温度。")
    assert tts.last_backend == "bilingual-piper" and tts.last_error is None
    for wav in (en, mixed):
        with wave.open(io.BytesIO(wav), "rb") as w:
            assert w.getnchannels() == 1 and w.getsampwidth() == 2
            assert w.getframerate() == 22050
            assert 1.0 < w.getnframes() / w.getframerate() < 30.0
    out = tmp_path / "mixed.wav"
    assert tts.synthesize("Safety Car 出动，大概率进站。", out_wav=out) == out and out.stat().st_size > 1000
    # Regression: sentence ending with English term + Chinese period used to emit a lone
    # ('zh', '。') run that made Piper and SAPI both return empty audio.
    tail_en = tts.synthesize("进，这圈 box。出去直接 push。", out_wav=tmp_path / "tail_en.wav")
    assert tail_en.stat().st_size > 5000 and tts.last_error is None
