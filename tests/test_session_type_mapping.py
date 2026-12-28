from __future__ import annotations

import time

import pytest

from pitwall.ai.context import build_race_context
from pitwall.telemetry.state import RaceState, SESSION_TYPES, session_mode_from_label
from test_state_service import feed, full_packets, wrap
from test_session_modes import mutate


def test_f1_25_official_session_type_enum_mapping() -> None:
    assert SESSION_TYPES[9] == "单圈排位赛"
    assert [SESSION_TYPES[i] for i in range(10, 15)] == [
        "冲刺排位赛 Q1", "冲刺排位赛 Q2", "冲刺排位赛 Q3", "短冲刺排位赛", "单圈冲刺排位赛",
    ]
    assert [SESSION_TYPES[i] for i in range(15, 19)] == ["正赛", "正赛 R2", "正赛 R3", "计时赛"]
    for i in range(1, 5):
        assert session_mode_from_label(SESSION_TYPES[i]) == "practice"
    for i in range(5, 15):
        assert session_mode_from_label(SESSION_TYPES[i]) == "qualifying", (i, SESSION_TYPES[i])
    for i in range(15, 18):
        assert session_mode_from_label(SESSION_TYPES[i]) == "race", (i, SESSION_TYPES[i])
    assert session_mode_from_label(SESSION_TYPES[18]) == "time_trial"


@pytest.mark.parametrize(
    ("type_id", "label"),
    [
        (10, "冲刺排位赛 Q1"),
        (11, "冲刺排位赛 Q2"),
        (12, "冲刺排位赛 Q3"),
        (13, "短冲刺排位赛"),
        (14, "单圈冲刺排位赛"),
    ],
)
def test_f1_25_sprint_qualifying_is_qualifying_not_race(type_id: int, label: str) -> None:
    state = RaceState()
    now = time.time()
    packets = mutate(full_packets(fuel_laps=18.0, lap=3), session_type=type_id, driver_status=1)
    ts = feed(state, packets, now)
    snap = state.snapshot(now + 0.5)
    session = snap["session"]
    assert session["type_id"] == type_id and session["type"] == label
    assert session["mode"] == "qualifying" and session["mode_label"] == "排位赛"
    assert state.is_race() is False
    # Sprint Qualifying is qualifying: fuel is remaining laps of fuel, not race surplus.
    assert snap["player"]["fuel_laps_remaining"] == 18.0
    assert snap["player"]["fuel_surplus_laps"] is None
    assert snap["player"]["fuel_data_basis"] == "remaining_laps_of_fuel"
    assert any(t["key"] == "session_ready" and label in t["label"] and "排位赛/计时赛数据已就绪" in t["detail"] for t in ts)
    assert not any(t["key"].startswith(("fuel_margin", "strategy_checkpoint")) for t in ts)
    ctx = build_race_context(snap, gear="standard")
    assert "【会话模式：排位赛 · 最高优先级】这不是正赛" in ctx
    assert "燃油（排位/练习口径）" in ctx and "剩余燃油还能跑 18.0 圈" in ctx
    assert "【会话模式：正赛/冲刺赛】" not in ctx
    # Race-only events must not be emitted during Sprint Qualifying.
    ev = state.apply(wrap(3, {"event_code": "OVTK", "details": {"overtakingVehicleIdx": 0, "beingOvertakenVehicleIdx": 2}}), now + 1.2)
    ev += state.poll_triggers(now + 1.6)
    assert not any(t["key"].startswith("event:OVTK") or t["key"] == "safety_car" for t in ev)


def test_actual_race_types_still_use_race_mode_and_surplus_fuel() -> None:
    for type_id in (15, 16, 17):
        state = RaceState()
        now = time.time()
        feed(state, mutate(full_packets(fuel_laps=2.5, lap=10, total_laps=58), session_type=type_id), now)
        snap = state.snapshot(now + 0.5)
        assert snap["session"]["type_id"] == type_id
        assert snap["session"]["mode"] == "race" and state.is_race() is True
        assert snap["player"]["fuel_surplus_laps"] == 2.5 and snap["player"]["fuel_laps_remaining"] is None
        assert snap["player"]["fuel_data_basis"] == "race_surplus_after_finish"


def test_time_trial_type_18_is_neither_race_nor_qualifying() -> None:
    state = RaceState()
    now = time.time()
    feed(state, mutate(full_packets(fuel_laps=12.0, lap=3), session_type=18), now)
    snap = state.snapshot(now + 0.5)
    assert snap["session"]["type"] == "计时赛" and snap["session"]["mode"] == "time_trial"
    assert state.is_race() is False
