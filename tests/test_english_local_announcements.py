from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

import pytest

from pitwall.ai.rules import CORRECTIONS, CORRECTIONS_EN, audit_response, sanitize_response
from pitwall.config import Config
from pitwall.service import EngineerService
from pitwall.styles import STYLE_REGISTRY, style_output_language
from pitwall.telemetry.state import RaceState
from test_qualifying_announcements import _by_key, _lap_packet, _packets


CJK = re.compile(r"[\u3400-\u9fff]")


def _assert_english(text: str) -> None:
    assert text and not CJK.search(text), text


def test_every_english_style_is_identified_and_chinese_styles_stay_chinese() -> None:
    english = {
        "original_english", "gp_lambiase_en", "marcus_mercedes_en", "bono_mercedes_en",
        "adami_ferrari_en", "bozzi_ferrari_en", "santi_ferrari_en",
        "will_joseph_en", "tom_stallard_en",
        "gp_audio_replay", "marcus_audio_replay", "bono_audio_replay",
        "adami_audio_replay", "bozzi_audio_replay", "santi_audio_replay",
    }
    assert english <= set(STYLE_REGISTRY)
    for sid in STYLE_REGISTRY:
        assert style_output_language(sid) == ("en" if sid in english else "zh"), sid


def test_qualifying_sector_announcements_have_english_variants_for_every_outcome() -> None:
    state = RaceState()
    now = time.time()
    for p in _packets(6, 3, [1, 2, 3, 4]):  # Q2 out lap
        state.apply(p, now)
    state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=1, s1=30000, s2=32000, last=92000), now + 0.2)

    ts = state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=1, s1=28000, s2=32000, last=92000), now + 0.5)
    s1 = _by_key(ts, "q_sector1")[0]
    assert s1["detail"] == "第一段 28.000 秒，暂时是当前最快。"
    assert s1["detail_en"] == "Sector 1: 28.000 seconds. That's the fastest sector so far."
    assert s1["label_en"] == "Sector 1 - vs current fastest"
    _assert_english(s1["detail_en"])

    ts = state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=1, s1=28000, s2=31000, last=92000), now + 0.8)
    assert _by_key(ts, "q_sector2")[0]["detail_en"] == "Sector 2: 31.000 seconds. That's the fastest sector so far."

    ts = state.apply(_lap_packet(status=2, positions=[1, 2, 3, 4], lap=2, s1=28000, s2=31000, last=90000), now + 1.3)
    s3 = _by_key(ts, "q_sector3")[0]
    assert s3["detail_en"] == "Sector 3: 31.000 seconds. That's the fastest sector so far."
    assert s3["label_en"] == "Sector 3 - vs current fastest"

    state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=2, s1=28000, s2=31000, last=90000), now + 1.6)
    ts = state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=2, s1=28500, s2=31000, last=90000), now + 1.9)
    assert _by_key(ts, "q_sector1")[0]["detail_en"] == "Sector 1: 28.500 seconds. That's 0.500 slower than the current fastest."
    ts = state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=2, s1=28500, s2=31500, last=90000), now + 2.2)
    assert _by_key(ts, "q_sector2")[0]["detail_en"] == "Sector 2: 31.500 seconds. That's 0.500 slower than the current fastest."
    ts = state.apply(_lap_packet(status=2, positions=[1, 2, 3, 4], lap=3, s1=28500, s2=31500, last=90500), now + 2.5)
    assert _by_key(ts, "q_sector3")[0]["detail_en"] == "Sector 3: 30.500 seconds. That's 0.500 faster than the current fastest."
    assert state._sector_compare_text(1, 28.0, 28.0, language="en") == "Sector 1: 28.000 seconds. Matches the current fastest."
    assert state._sector_compare_text(1, 28.0, 28.0) == "第一段 28.000 秒，追平当前最快。"


def test_q3_order_and_position_drop_are_fully_english_variants() -> None:
    state = RaceState()
    now = time.time()
    for p in _packets(7, 1, [3, 1, 2, 4]):
        state.apply(p, now)
    ts = state.apply(_lap_packet(status=2, positions=[4, 1, 2, 3], lap=2, s1=30000, s2=32000, last=90000), now + 0.6)
    rank = _by_key(ts, "q3_rank")[0]
    assert rank["detail"] == "Q3 当前排名：P1 Rival A，P2 Rival B，P3 Rival C，P4 Player One（你）。"
    assert rank["detail_en"] == "Q3 current order: P1 Rival A, P2 Rival B, P3 Rival C, P4 Player One (you)."
    assert rank["label_en"] == "Q3 current order"
    _assert_english(rank["detail_en"])
    drop = _by_key(ts, "q_posdrop")[0]
    assert drop["detail"] == "Rival C 提升了成绩，把你挤到了 P4。"
    assert drop["detail_en"] == "Rival C has improved and dropped you to P4."
    assert drop["label_en"] == "Qualifying position drop - P3 to P4"
    _assert_english(drop["detail_en"])

    # Two drivers improving in the same lap are joined naturally in English.
    state2 = RaceState()
    for p in _packets(6, 1, [2, 1, 3, 4]):
        state2.apply(p, now)
    ts2 = state2.apply(_lap_packet(status=1, positions=[4, 1, 2, 3], lap=1, s1=30000, s2=32000, last=92000), now + 0.5)
    drop2 = _by_key(ts2, "q_posdrop")[0]
    assert drop2["detail_en"] == "Rival B and Rival C have improved and dropped you to P4."
    assert drop2["label_en"] == "Qualifying position drop - P2 to P4"


class _RecordingAudio:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def status(self):
        return {"speaking": False, "listening": False, "level": 0.0, "engine_state": "ready"}

    def set_speech_token(self, token: int):
        self.events.append(("token", token))

    def cancel_speech(self):
        self.events.append(("cancel",))

    def enqueue_speech(self, text: str, token: int):
        self.events.append(("speech", text, token))

    def enqueue_ack(self):
        self.events.append(("ack",))


@pytest.mark.parametrize("style_id", ["original_english", "bono_mercedes_en", "gp_audio_replay", "santi_audio_replay"])
def test_english_style_speaks_and_displays_local_announcement_in_english_without_llm(tmp_path: Path, style_id: str) -> None:
    async def run() -> None:
        cfg = Config(tmp_path / "config.json")
        cfg.update({"dialogue_style": style_id})
        cfg.set_runtime("tts_enabled", True)
        cfg.set_runtime("proactive_enabled", True)
        state = RaceState()
        now = time.time()
        for p in _packets(6, 1, [1, 2, 3, 4]):
            state.apply(p, now)
        emitted = state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=1, s1=28000, s2=32000, last=92000), now + 0.5)
        trigger = _by_key(emitted, "q_sector1")[0]
        fake = _RecordingAudio()
        svc = EngineerService(cfg, state, audio=fake, mock=False)
        assert not svc.api_ready()
        svc._record_triggers([trigger])  # noqa: SLF001
        assert svc.events[-1]["label"] == "Sector 1 - vs current fastest"
        await svc._deliver_direct_announcement()  # noqa: SLF001
        for _ in range(150):
            if any(e[0] == "speech" for e in fake.events) and svc._current_task is None:  # noqa: SLF001
                break
            await asyncio.sleep(0.01)
        expected = "Sector 1: 28.000 seconds. That's the fastest sector so far."
        msg = svc.messages[-1]
        assert msg["role"] == "assistant" and msg["text"] == expected and msg["meta"]["direct"] is True
        _assert_english(msg["text"])
        spoken = " ".join(e[1] for e in fake.events if e[0] == "speech")
        assert spoken == expected and all(e[2] == svc._generation for e in fake.events if e[0] == "speech")  # noqa: SLF001
        assert svc.suggestions and svc.suggestions[0]["title"] == "Sector 1 - vs current fastest"
        assert svc._last_error is None  # noqa: SLF001
        await svc.shutdown()

    asyncio.run(run())


def test_queued_local_announcement_uses_language_of_style_at_delivery(tmp_path: Path) -> None:
    async def run() -> None:
        cfg = Config(tmp_path / "config.json")
        cfg.set_runtime("tts_enabled", True)
        cfg.set_runtime("proactive_enabled", True)
        state = RaceState()
        now = time.time()
        for p in _packets(6, 1, [1, 2, 3, 4]):
            state.apply(p, now)
        emitted = state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=1, s1=28000, s2=32000, last=92000), now + 0.5)
        trigger = _by_key(emitted, "q_sector1")[0]
        fake = _RecordingAudio()
        svc = EngineerService(cfg, state, audio=fake, mock=False)
        svc._record_triggers([trigger])  # noqa: SLF001
        cfg.update({"dialogue_style": "marcus_mercedes_en"})
        await svc._deliver_direct_announcement()  # noqa: SLF001
        for _ in range(150):
            if any(e[0] == "speech" for e in fake.events) and svc._current_task is None:  # noqa: SLF001
                break
            await asyncio.sleep(0.01)
        assert svc.messages[-1]["text"] == "Sector 1: 28.000 seconds. That's the fastest sector so far."
        assert svc.suggestions[0]["title"] == "Sector 1 - vs current fastest"
        await svc.shutdown()

    asyncio.run(run())


def test_rule_guard_fallbacks_have_english_wording_for_english_styles() -> None:
    assert set(CORRECTIONS_EN) == set(CORRECTIONS)
    for code, text in CORRECTIONS_EN.items():
        _assert_english(text)
        assert audit_response(text, language="en")["issues"] == [], code
    bad = "During the pit stop you should refuel the car."
    safe_en, issues = sanitize_response(bad, language="en")
    assert "refuel_forbidden" in issues and safe_en == CORRECTIONS_EN["refuel_forbidden"]
    _assert_english(safe_en)
    assert "refuel" not in safe_en.lower() and "pit stop" not in safe_en.lower()
    assert audit_response(safe_en, language="en")["issues"] == []
    safe_zh, issues_zh = sanitize_response(bad)
    assert "refuel_forbidden" in issues_zh and safe_zh == CORRECTIONS["refuel_forbidden"]
    # English fastest-lap advice is also replaced with English, never Chinese.
    safe_fl, issues_fl = sanitize_response("Take the fastest lap for the extra point.", language="en")
    assert "fastest_lap_point_removed" in issues_fl and safe_fl == CORRECTIONS_EN["fastest_lap_point_removed"]
    _assert_english(safe_fl)


@pytest.mark.parametrize("style_id", ["original_english", "gp_lambiase_en", "bono_mercedes_en"])
def test_service_rule_guard_replaces_bad_english_sentence_with_english_fallback(tmp_path: Path, style_id: str) -> None:
    async def run() -> None:
        cfg = Config(tmp_path / "config.json")
        cfg.update({"dialogue_style": style_id})
        cfg.set_runtime("tts_enabled", True)
        fake = _RecordingAudio()
        svc = EngineerService(cfg, RaceState(), audio=fake, mock=True)

        async def bad_stream(**kwargs):
            yield "During the pit stop you should refuel the car."

        svc._mock_stream = bad_stream  # type: ignore[method-assign]  # noqa: SLF001
        await svc.submit_text("Fuel is tight, what should I do?", source="text")
        for _ in range(200):
            if svc._current_task is None:  # noqa: SLF001
                break
            await asyncio.sleep(0.01)
        msg = svc.messages[-1]
        assert msg["role"] == "assistant" and msg["text"] == CORRECTIONS_EN["refuel_forbidden"]
        _assert_english(msg["text"])
        assert "refuel_forbidden" in msg["meta"]["rules_guard"]
        assert ("speech", CORRECTIONS_EN["refuel_forbidden"], svc._generation) in fake.events  # noqa: SLF001
        await svc.shutdown()

    asyncio.run(run())
