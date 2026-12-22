from __future__ import annotations

import asyncio
import copy
import time
from pathlib import Path
from typing import Any

import pytest

from pitwall.config import Config
from pitwall.service import EngineerService
from pitwall.telemetry.state import RaceState
from test_state_service import full_packets, wrap


def _packets(session_type: int, status: int, positions: list[int], *, lap: int = 1, s1: int = 30000, s2: int = 32000, last: int = 92000) -> list[dict[str, Any]]:
    pkts = full_packets(lap=lap)
    for p in pkts:
        if p["packet_id"] == 1:
            p["data"]["m_sessionType"] = session_type
        if p["packet_id"] == 2:
            for i, row in enumerate(p["data"]["lap_data"]):
                row["m_driverStatus"] = status
                row["m_carPosition"] = positions[i]
                row["m_currentLapNum"] = lap
                if i == 0:
                    row["m_sector1TimeMSPart"] = s1
                    row["m_sector1TimeMinutesPart"] = 0
                    row["m_sector2TimeMSPart"] = s2
                    row["m_sector2TimeMinutesPart"] = 0
                    row["m_lastLapTimeInMS"] = last
    return pkts


def _lap_packet(*, status: int, positions: list[int], lap: int, s1: int, s2: int, last: int) -> dict[str, Any]:
    pkts = _packets(6, status, positions, lap=lap, s1=s1, s2=s2, last=last)
    return next(p for p in pkts if p["packet_id"] == 2)


def _direct(triggers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [t for t in triggers if t.get("direct")]


def _by_key(triggers: list[dict[str, Any]], prefix: str) -> list[dict[str, Any]]:
    return [t for t in _direct(triggers) if str(t.get("key", "")).startswith(prefix)]


def test_flying_lap_each_sector_reports_delta_to_current_best() -> None:
    state = RaceState()
    now = time.time()
    base = _packets(6, 3, [1, 2, 3, 4])  # out lap in Q2
    for p in base:
        state.apply(p, now)
    assert state._q_lap_flying is False  # noqa: SLF001
    # Cross the line and begin the real flying lap; still no sector completed.
    state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=1, s1=30000, s2=32000, last=92000), now + 0.2)
    assert state._q_lap_flying is True  # noqa: SLF001
    assert not _by_key(state.poll_triggers(now + 0.3), "q_sector")

    # S1 first ever benchmark.
    ts = state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=1, s1=28000, s2=32000, last=92000), now + 0.5)
    sent = _by_key(ts, "q_sector1")[0]
    assert sent["detail"] == "第一段 28.000 秒，暂时是当前最快。"
    assert sent["direct"] is True and sent["priority"] == "high"
    # S2 completes later in the same flying lap.
    ts = state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=1, s1=28000, s2=31000, last=92000), now + 0.8)
    sent = _by_key(ts, "q_sector2")[0]
    assert sent["detail"] == "第二段 31.000 秒，暂时是当前最快。"
    # Same values in the next telemetry tick must not be announced again.
    ts = state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=1, s1=28000, s2=31000, last=92000), now + 1.0)
    assert not _by_key(ts, "q_sector2")
    # Crossing the line advances the lap number. S3 is derived from the completed lap total.
    ts = state.apply(_lap_packet(status=2, positions=[1, 2, 3, 4], lap=2, s1=28000, s2=31000, last=90000), now + 1.3)
    sent = _by_key(ts, "q_sector3")[0]
    assert sent["detail"] == "第三段 31.000 秒，暂时是当前最快。"
    assert sum(float(x["data"]["sector_time_s"]) for x in [sent]) == pytest.approx(31.0)

    # Next flying lap: both S1 and S2 are slower than the best set above.
    state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=2, s1=28000, s2=31000, last=90000), now + 1.6)
    ts = state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=2, s1=28500, s2=31000, last=90000), now + 1.9)
    assert _by_key(ts, "q_sector1")[0]["detail"] == "第一段 28.500 秒，比当前最快慢 0.500 秒。"
    ts = state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=2, s1=28500, s2=31500, last=90000), now + 2.2)
    assert _by_key(ts, "q_sector2")[0]["detail"] == "第二段 31.500 秒，比当前最快慢 0.500 秒。"
    # Completed lap S3 = 90.500 - 28.500 - 31.500 = 30.500, 0.500 faster than the 31.000 best.
    ts = state.apply(_lap_packet(status=2, positions=[1, 2, 3, 4], lap=3, s1=28500, s2=31500, last=90500), now + 2.5)
    assert _by_key(ts, "q_sector3")[0]["detail"] == "第三段 30.500 秒，比当前最快快 0.500 秒。"


def test_session_history_contributes_valid_sector_benchmarks() -> None:
    state = RaceState()
    now = time.time()
    for p in _packets(6, 1, [1, 2, 3, 4]):
        state.apply(p, now)
    hist = wrap(11, {
        "m_carIdx": 1, "m_numLaps": 1, "m_numTyreStints": 0,
        "lap_times": [{
            "m_lapTimeInMS": 89000, "m_sector1TimeInMS": 27500, "m_sector1TimeMinutes": 0,
            "m_sector2TimeInMS": 30500, "m_sector2TimeMinutes": 0, "m_sector3TimeInMS": 31000, "m_sector3TimeMinutes": 0,
            "m_lapValidBitFlags": 0x0F,
        }],
    })
    state.apply(hist, now + 0.1)
    assert state._q_sector_best[1] == pytest.approx(27.5)  # noqa: SLF001
    ts = state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=1, s1=28000, s2=32000, last=92000), now + 0.3)
    # Update called directly: simulate a fresh new lap without resetting baseline below 27.5.
    trig = state._sector_compare_text(1, 28.0, state._q_sector_best[1])  # noqa: SLF001
    assert trig == "第一段 28.000 秒，比当前最快慢 0.500 秒。"


def test_q3_announces_full_current_ranking_after_every_lap_even_out_lap() -> None:
    state = RaceState()
    now = time.time()
    base = _packets(7, 1, [3, 1, 2, 4])
    for p in base:
        state.apply(p, now)
    # End of flying lap: positions changed to put player P4 and Rival C P3.
    pkts = _packets(7, 2, [4, 1, 2, 3], lap=2, s1=30000, s2=32000, last=90000)
    ts = state.apply(next(p for p in pkts if p["packet_id"] == 2), now + 0.6)
    ds = _direct(ts)
    rank = _by_key(ts, "q3_rank")[0]
    assert rank["detail"] == "Q3 当前排名：P1 Rival A，P2 Rival B，P3 Rival C，P4 Player One（你）。"
    assert rank["data"] == {} and rank["label"] == "Q3 全员当前排名"
    # Player drop in the same lap is also announced with the driver whose lap improved.
    drop = _by_key(ts, "q_posdrop")[0]
    assert drop["detail"] == "Rival C 提升了成绩，把你挤到了 P4。"
    # Next lap is an out/in lap (not flying) but Q3 still requires a ranking callout on lap completion.
    ts2 = state.apply(
        _lap_packet(status=3, positions=[4, 1, 2, 3], lap=3, s1=30000, s2=32000, last=91500), now + 3.0,
    )
    assert not _by_key(ts2, "q_sector")  # no sector chat for non-flying lap
    assert "Q3 当前排名：" in _by_key(ts2, "q3_rank")[0]["detail"]
    assert len(ds) >= 2


@pytest.mark.parametrize("status", [1, 3])
def test_qualifying_position_drop_is_reported_in_flying_or_non_flying_phase(status: int) -> None:
    state = RaceState()
    now = time.time()
    for p in _packets(6, status, [2, 1, 3, 4]):
        state.apply(p, now)
    ts = state.apply(_lap_packet(status=status, positions=[4, 1, 2, 3], lap=1, s1=30000, s2=32000, last=92000), now + 0.5)
    drop = _by_key(ts, "q_posdrop")[0]
    assert drop["label"] == "排位名次下降 · P2→P4"
    assert drop["detail"] == "Rival B、Rival C 提升了成绩，把你挤到了 P4。"
    assert drop["data"]["climbers"] == ["Rival B", "Rival C"] and drop["data"]["direct"] is True
    # Same order repeated does not spam.
    ts2 = state.apply(_lap_packet(status=status, positions=[4, 1, 2, 3], lap=1, s1=30000, s2=32000, last=92000), now + 0.8)
    assert not _by_key(ts2, "q_posdrop")
    # Improving position (P4 -> P2) is not a "drop" alert.
    ts3 = state.apply(_lap_packet(status=status, positions=[2, 1, 3, 4], lap=1, s1=30000, s2=32000, last=92000), now + 1.1)
    assert not _by_key(ts3, "q_posdrop")


def test_direct_announcement_plays_without_llm_or_api_even_during_flying_lap(tmp_path: Path) -> None:
    class RecordingAudio:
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

    async def run() -> None:
        cfg = Config(tmp_path / "config.json")
        cfg.set_runtime("tts_enabled", True)
        cfg.set_runtime("proactive_enabled", True)
        state = RaceState()
        now = time.time()
        for p in _packets(6, 1, [1, 2, 3, 4]):
            state.apply(p, now)
        fake = RecordingAudio()
        svc = EngineerService(cfg, state, audio=fake, mock=False)
        assert not svc.api_ready()
        text = "第一段 28.500 秒，比当前最快慢 0.500 秒。"
        svc._record_triggers([{  # noqa: SLF001
            "id": "t1", "label": "第一段 · 与当前最快对比", "priority": "high", "t": time.time(),
            "key": "q_sector1_6_1_28500", "code": "SECTOR", "tone": "info", "detail": text, "direct": True,
        }])
        assert len(svc._direct_pending) == 1 and not svc._pending_triggers  # noqa: SLF001
        await svc._deliver_direct_announcement()  # noqa: SLF001
        for _ in range(150):
            if any(e[0] == "speech" for e in fake.events) and svc._current_task is None:  # noqa: SLF001
                break
            await asyncio.sleep(0.01)
        msg = svc.messages[-1]
        assert msg["text"] == text and msg["meta"]["direct"] is True
        assert msg["pending"] is False and msg.get("kind") == "proactive"
        assert ("speech", text, svc._generation) in fake.events  # noqa: SLF001
        assert not svc._last_error or "API" not in svc._last_error  # direct path never calls the LLM  # noqa: SLF001
        assert svc._last_error is None  # noqa: SLF001
        await svc.shutdown()
    asyncio.run(run())


def test_stale_out_lap_llm_advice_is_dropped_when_flying_lap_in_progress(tmp_path: Path) -> None:
    async def run() -> None:
        cfg = Config(tmp_path / "config.json")
        cfg.set_runtime("proactive_enabled", True)
        state = RaceState()
        now = time.time()
        for p in _packets(6, 3, [1, 2, 3, 4]):
            state.apply(p, now)
        svc = EngineerService(cfg, state, audio=None, mock=True)
        svc._pending_triggers.append({  # noqa: SLF001
            "id": "old", "t": time.time(), "key": "quali_out_lap_6_1", "priority": "high",
            "label": "排位赛出场圈 · 准备飞驰圈", "detail": "给暖胎准备提醒",
            "data": {"phase": "out_lap", "lap": 1},
        })
        # The lap has moved on to flying: the old warm-up advice must never be spoken late.
        state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=1, s1=30000, s2=32000, last=92000), now + 0.4)
        await svc._maybe_start_proactive()  # noqa: SLF001
        assert not svc._pending_triggers and svc._current_task is None  # noqa: SLF001
    asyncio.run(run())


def test_out_lap_llm_reply_is_cancelled_at_flying_lap_transition(tmp_path: Path) -> None:
    async def run() -> None:
        cfg = Config(tmp_path / "config.json")
        cfg.set_runtime("proactive_enabled", True)
        cfg.set_runtime("tts_enabled", True)
        state = RaceState()
        now = time.time()
        for p in _packets(6, 3, [1, 2, 3, 4]):
            state.apply(p, now)
        audio = RecordingAudioForPhase()
        svc = EngineerService(cfg, state, audio=audio, mock=True)

        async def slow_stream(**kwargs):
            await asyncio.sleep(0.08)
            yield "出场圈注意事项：把胎温和刹车带上来，进飞驰圈前做好准备。"
            await asyncio.sleep(1.0)

        svc._mock_stream = slow_stream  # type: ignore[method-assign]  # noqa: SLF001
        svc._record_triggers([{  # noqa: SLF001
            "id": "out1", "t": time.time(), "key": "quali_out_lap_6_1", "priority": "high",
            "label": "排位赛出场圈 · 准备飞驰圈", "detail": "出场准备", "code": "QUALI", "tone": "info",
            "data": {"phase": "out_lap", "lap": 1},
        }])
        await svc._maybe_start_proactive()  # noqa: SLF001
        assert svc._current_task is not None and not svc._current_task.done()  # noqa: SLF001
        # Crossing the line starts the flying lap; pending/ongoing out-lap chatter must yield.
        state.apply(_lap_packet(status=1, positions=[1, 2, 3, 4], lap=1, s1=30000, s2=32000, last=92000), now + 0.3)
        await svc._enforce_lap_phase()  # noqa: SLF001
        for _ in range(30):
            if svc._current_task is None:
                break
            await asyncio.sleep(0.01)
        assert svc._current_task is None  # noqa: SLF001
        assert audio.cancels >= 1
        msg = svc.messages[-1]
        assert msg.get("interrupted") is True and "飞驰圈前" not in str(msg.get("text", ""))
    asyncio.run(run())


class RecordingAudioForPhase:
    def __init__(self) -> None:
        self.cancels = 0
    def status(self):
        return {"speaking": False, "listening": False, "level": 0.0, "engine_state": "ready"}
    def set_speech_token(self, token: int):
        pass
    def cancel_speech(self):
        self.cancels += 1
    def enqueue_speech(self, text: str, token: int):
        pass
