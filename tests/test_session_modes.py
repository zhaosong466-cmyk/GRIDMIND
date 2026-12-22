from __future__ import annotations

import copy
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from pitwall.ai.context import build_race_context
from pitwall.config import Config
from pitwall.service import EngineerService
from pitwall.telemetry.state import RaceState
from test_state_service import full_packets, lap_rows, telemetry_rows, status_rows, participants_data, session_data, wrap, UID


def mutate(packets: list[dict], *, session_type: int | None = None, driver_status: int | None = None,
           lap: int | None = None, pit: int | None = None, last_lap_ms: int | None = None) -> list[dict]:
    out = copy.deepcopy(packets)
    for p in out:
        if p["packet_id"] == 1 and session_type is not None:
            p["data"]["m_sessionType"] = session_type
        if p["packet_id"] == 2:
            if driver_status is not None:
                p["data"]["m_driverStatus"] = driver_status
                for r in p["data"]["lap_data"]:
                    r["m_driverStatus"] = driver_status
            if lap is not None:
                p["data"]["m_currentLapNum"] = lap
                for r in p["data"]["lap_data"]:
                    r["m_currentLapNum"] = lap
            if pit is not None:
                p["data"]["m_pitStatus"] = pit
                p["data"]["lap_data"][0]["m_pitStatus"] = pit
            if last_lap_ms is not None:
                p["data"]["m_lastLapTimeInMS"] = last_lap_ms
                p["data"]["lap_data"][0]["m_lastLapTimeInMS"] = last_lap_ms
    return out


def feed(state: RaceState, packets: list[dict], t: float) -> list[dict]:
    ts: list[dict] = []
    for p in packets:
        ts += state.apply(p, t)
    ts += state.poll_triggers(t + 0.5)
    return ts


def lap_packet(state: RaceState, **changes) -> dict:
    packets = mutate(full_packets(), **changes)
    lap_data = next(p["data"]["lap_data"] for p in packets if p["packet_id"] == 2)
    return wrap(2, {"lap_data": copy.deepcopy(lap_data)})


def test_qualifying_is_single_lap_only_and_ignores_race_chatter(tmp_path: Path) -> None:
    state = RaceState()
    now = time.time()
    pkts = mutate(full_packets(), session_type=5, driver_status=1, lap=3)
    ts = feed(state, pkts, now)
    snap = state.snapshot(now + 0.5)
    assert snap["session"]["mode"] == "qualifying"
    assert snap["player"]["lap_phase"] == "flying_lap"
    assert snap["telemetry"]["session_mode"] == "qualifying"
    assert snap["telemetry"]["driver_status"] == "飞驰圈"
    assert any(t["key"] == "session_ready" and "排位赛/计时赛数据已就绪" in t["detail"] for t in ts)
    ctx = build_race_context(snap, gear="detailed")
    assert "【会话模式：排位赛 · 最高优先级】" in ctx
    assert "driverStatus =「飞驰圈」" in ctx
    assert "出站交通估算线索" not in ctx
    assert "当前策略窗口" not in ctx and "燃油：油量" not in ctx and "进站与罚时" not in ctx
    assert "飞驰圈期间" in ctx or "飞驰圈进行中" in ctx
    # Overtake and safety-car events are race-only and must not be reported here.
    before_events = len(state._recent_events)  # noqa: SLF001
    ev = wrap(3, {"event_code": "OVTK", "details": {"overtakingVehicleIdx": 0, "beingOvertakenVehicleIdx": 2}})
    ev_ts = state.apply(ev, now + 0.6) + state.poll_triggers(now + 1.0)
    assert not any("超车" in t["label"] or t["key"].startswith("event:OVTK") for t in ev_ts)
    assert len(state._recent_events) == before_events  # noqa: SLF001
    sc = wrap(3, {"event_code": "SCAR", "details": {"safetyCarType": 1, "eventType": 0}})
    sc_ts = state.apply(sc, now + 0.7) + state.poll_triggers(now + 1.2)
    assert not any(t["key"] == "safety_car" for t in sc_ts)
    # A qualifying improvement is relevant; multiple laps never trigger race strategy checkpoints.
    new_pkts = mutate(full_packets(), driver_status=2, lap=6, last_lap_ms=88000)
    new_lap = wrap(2, {"lap_data": copy.deepcopy(next(p["data"]["lap_data"] for p in new_pkts if p["packet_id"] == 2))})
    lt = state.apply(new_lap, now + 1.3) + state.poll_triggers(now + 1.8)
    assert any(t.get("direct") and str(t["key"]).startswith("q_sector3") for t in lt)
    assert not any(t["key"].startswith("strategy_checkpoint") for t in lt)
    assert not any(t["key"] == "lap_complete" for t in lt)
    assert not any(t.get("key", "").startswith(("quali_pb", "quali_lap_complete")) for t in lt)
    # Normal qualifying pit in/out transitions are not race pit strategy events.
    no_pit_msg = state.apply(lap_packet(state, driver_status=2, lap=6, last_lap_ms=88000, pit=1), now + 2.0)
    assert not any(t["key"] in {"pit_enter", "pit_exit"} for t in no_pit_msg)


def test_qualifying_out_lap_transition_has_no_flying_or_race_advice() -> None:
    state = RaceState()
    now = time.time()
    feed(state, mutate(full_packets(), session_type=5, driver_status=4, lap=2), now)
    out = state.apply(lap_packet(state, driver_status=3, lap=2), now + 0.8) + state.poll_triggers(now + 1.2)
    trig = next(t for t in out if t["key"].startswith("quali_out_lap"))
    assert "出场圈" in trig["label"] and "不是飞驰圈" in trig["detail"]
    assert "不要解释基础常识" in trig["detail"] and "不谈正赛" in trig["detail"]
    snap = state.snapshot(now + 1.3)
    assert snap["player"]["lap_phase"] == "out_lap"
    ctx = build_race_context(snap)
    assert "driverStatus =「出场圈」" in ctx and "出场圈/回场圈不是飞驰圈" in ctx


def test_practice_mode_does_not_emit_race_events_or_strategy() -> None:
    state = RaceState()
    now = time.time()
    ts = feed(state, mutate(full_packets(), session_type=1, driver_status=3, lap=6), now)
    assert state.snapshot(now + 0.5)["session"]["mode"] == "practice"
    assert not any(t["key"].startswith("strategy_checkpoint") or "燃油余量" in t["label"] for t in ts)
    ev = state.apply(wrap(3, {"event_code": "OVTK", "details": {"overtakingVehicleIdx": 0, "beingOvertakenVehicleIdx": 2}}), now + 0.6)
    assert not any("超车" in t["label"] for t in ev)
    ctx = build_race_context(state.snapshot(now + 0.7))
    assert "【会话模式：练习赛 · 最高优先级】" in ctx and "出站交通估算线索" not in ctx


def test_race_mode_keeps_overtake_event_and_traffic_clue() -> None:
    state = RaceState()
    now = time.time()
    feed(state, full_packets(), now)
    before = len(state._recent_events)  # noqa: SLF001
    ts = state.apply(wrap(3, {"event_code": "OVTK", "details": {"overtakingVehicleIdx": 0, "beingOvertakenVehicleIdx": 2}}), now + 0.6) + state.poll_triggers(now + 1.0)
    assert any(t["key"].startswith("event:OVTK") and "超车" in t["label"] for t in ts)
    assert len(state._recent_events) == before + 1  # noqa: SLF001
    ctx = build_race_context(state.snapshot(now + 0.7))
    assert "【会话模式：正赛/冲刺赛】" in ctx and "出站交通估算线索" in ctx


def test_flying_lap_holds_proactive_chatter(tmp_path: Path) -> None:
    async def run() -> None:
        cfg = Config(tmp_path / "cfg.json")
        cfg.set_runtime("proactive_enabled", True)
        state = RaceState()
        now = time.time()
        feed(state, mutate(full_packets(), session_type=5, driver_status=1, lap=3), now)
        svc = EngineerService(cfg, state, mock=True)
        started = AsyncMock()
        svc._start_generation = started  # type: ignore[method-assign]
        trig = {"id": "tr1", "t": time.time(), "key": "quali_pb", "priority": "high", "label": "排位圈刷新", "detail": "PB", "code": "LAP"}
        svc._pending_triggers.append(trig)  # noqa: SLF001
        await svc._maybe_start_proactive()  # noqa: SLF001
        assert started.await_count == 0
        assert svc._pending_triggers  # held, not consumed  # noqa: SLF001
        # Leaving the flying lap (in-lap) allows a relevant pending message through.
        state.apply(lap_packet(state, driver_status=2, lap=3), time.time())
        svc._pending_triggers.clear()  # noqa: SLF001
        svc._pending_triggers.append(dict(trig, t=time.time()))  # noqa: SLF001
        await svc._maybe_start_proactive()  # noqa: SLF001
        assert started.await_count == 1
    import asyncio
    asyncio.run(run())
