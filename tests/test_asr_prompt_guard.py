from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

import pitwall.audio.asr as asr_module
from pitwall.audio.asr import LocalASR, _is_prompt_echo
from pitwall.audio.engine import AudioEngine
from pitwall.config import Config
from pitwall.service import EngineerService
from pitwall.telemetry.state import RaceState


OLD_ENGINE_PROMPT = "以下是F1赛车队内无线电，车手用简体中文提问，可能夹带 DRS、ERS、VSC、undercut、overcut 等赛车术语。"


class _FakeModel:
    def __init__(self, texts: list[str]) -> None:
        self.texts = texts
        self.calls: list[dict] = []

    def transcribe(self, audio, **kwargs):
        self.calls.append(kwargs)
        segments = [SimpleNamespace(text=text) for text in self.texts]
        info = SimpleNamespace(language="zh", language_probability=1.0, duration=0.3)
        return iter(segments), info


def _fake_asr(texts: list[str], prompt: str | None = None) -> tuple[LocalASR, _FakeModel]:
    asr = LocalASR(model_dir="unused-for-fake-model", language="zh", initial_prompt=prompt)
    model = _FakeModel(texts)
    asr._model = model  # noqa: SLF001
    return asr, model


@pytest.mark.parametrize("leak", [
    "车手用简体中文提问，",
    "这次的赛车队内无线电，车手用简体中文提问，",
    "这次的赛车语是在赛车中的赛车队内无线电，车手用简体中文提问，",
    "可能夹带 DRS、ERS、VSC、undercut、overcut 等赛车术语。",
])
def test_prompt_echo_from_silence_is_never_returned_as_player_speech(leak: str) -> None:
    asr, _ = _fake_asr([leak], prompt=OLD_ENGINE_PROMPT)
    assert asr.transcribe_pcm16(b"\x00\x00" * 4800) == ""


@pytest.mark.parametrize("real", [
    "现在进站的话出站交通怎么样？",
    "用英语回答就可以",
    "用简体中文提问可以吗",
    "undercut 还是 overcut？",
    "DRS 现在可以用吗？",
])
def test_real_short_questions_are_not_mistaken_for_prompt_echo(real: str) -> None:
    assert _is_prompt_echo(real, OLD_ENGINE_PROMPT) is False
    asr, _ = _fake_asr([real], prompt=OLD_ENGINE_PROMPT)
    assert asr.transcribe_pcm16(b"\x00\x00" * 4800) == real


def test_echo_segment_is_dropped_but_real_segment_in_same_result_survives() -> None:
    asr, _ = _fake_asr(["车手用简体中文提问，", "现在进站吗？"], prompt=OLD_ENGINE_PROMPT)
    assert asr.transcribe_pcm16(b"\x00\x00" * 4800) == "现在进站吗？"


def test_audio_engine_no_longer_sends_an_initial_prompt_to_whisper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict = {}

    class FakeLocalASR:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def available(self):
            return True, "fake"

    monkeypatch.setattr(asr_module, "LocalASR", FakeLocalASR)
    engine = AudioEngine(Config(tmp_path / "config.json"))
    engine._init_asr()  # noqa: SLF001
    assert "initial_prompt" not in captured
    # Auto-detect language and transcribe verbatim so English is not translated.
    assert captured["language"] == "auto" and captured["beam_size"] == 1


def test_empty_echo_transcript_never_becomes_a_user_message_or_llm_request(tmp_path: Path) -> None:
    async def run() -> None:
        cfg = Config(tmp_path / "config.json")
        svc = EngineerService(cfg, RaceState(), mock=True)
        await svc.on_transcript("")
        assert not any(m.get("role") == "user" for m in svc.messages)
        assert svc._current_task is None  # noqa: SLF001
        assert svc.messages[-1]["role"] == "system" and "没有听清" in svc.messages[-1]["text"]

    asyncio.run(run())
