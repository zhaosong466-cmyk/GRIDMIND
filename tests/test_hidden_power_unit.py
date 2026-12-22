from __future__ import annotations

import copy
import json
import time

from pitwall.ai.context import build_race_context
from pitwall.telemetry.state import RaceState
from test_state_service import full_packets, feed


def _stress_packets() -> list[dict]:
    pkts = copy.deepcopy(full_packets(lap=20, fuel_laps=15.0))
    for p in pkts:
        if p["packet_id"] == 7:
            for row in p["data"]["car_status"]:
                row["m_enginePowerICE"] = 950000.0
                row["m_enginePowerMGUK"] = 160000.0
                row["m_ersHarvestedThisLapMGUK"] = 900000.0
                row["m_ersHarvestedThisLapMGUH"] = 800000.0
                row["m_ersDeployedThisLap"] = 3500000.0
        if p["packet_id"] == 10:
            for row in p["data"]["car_damage"]:
                row.update({
                    "m_engineDamage": 92, "m_gearBoxDamage": 88, "m_engineBlown": 1, "m_engineSeized": 1,
                    "m_ersFault": 1, "m_drsFault": 1, "m_engineMGUHWear": 95, "m_engineESWear": 94,
                    "m_engineCEWear": 93, "m_engineICEWear": 96, "m_engineMGUKWear": 97, "m_engineTCWear": 98,
                    # External aero damage remains driving-relevant and is allowed to produce an alert.
                    "m_frontLeftWingDamage": 42,
                })
        if p["packet_id"] == 6:
            for row in p["data"]["car_telemetry"]:
                row["m_engineTemperature"] = 136
    return pkts


FORBIDDEN_SNAPSHOT_KEYS = {
    "engine_temp_c", "engine_pct", "gearbox_pct", "engine_mguh_wear_pct", "engine_es_wear_pct",
    "engine_ce_wear_pct", "engine_ice_wear_pct", "engine_mguk_wear_pct", "engine_tc_wear_pct",
    "engine_blown", "engine_seized", "ers_fault", "drs_fault",
    "engine_power_ice_w", "engine_power_mguk_w", "ers_energy_j", "ers_deployed_this_lap_j",
    "ers_harvested_mguk_j", "ers_harvested_mguh_j",
}


def test_ai_snapshot_and_context_cannot_obtain_power_unit_state() -> None:
    state = RaceState()
    now = time.time()
    feed(state, _stress_packets(), now)
    snap = state.snapshot(now + 0.2)
    # damage_pct remains only as an aero/body aggregate in UI telemetry, never PU health.
    assert snap["player"]["damage_pct"] == 42
    assert snap["telemetry"]["damage_pct"] == 42
    assert set(snap["player"]["damage"]) == {
        "front_left_wing_pct", "front_right_wing_pct", "rear_wing_pct",
        "floor_pct", "diffuser_pct", "sidepod_pct",
    }
    assert not (set(snap["player"]) & FORBIDDEN_SNAPSHOT_KEYS)
    assert not (set(snap["telemetry"]) & FORBIDDEN_SNAPSHOT_KEYS)
    blob = json.dumps(snap, ensure_ascii=False).lower()
    for token in ("enginedamage", "engineblown", "engineseized", "enginepower", "mguhwear", "mgukwear",
                  "engine_power", "ers_harvested", "ers_deployed", "ers_energy", "engine_temp"):
        assert token not in blob, token
    ctx = build_race_context(snap, gear="detailed").lower()
    for token in ("动力单元", "引擎损伤", "引擎温度", "变速箱损伤", "mgu-h", "mgu-k", "ers 故障", "harvested", "enginepower"):
        assert token not in ctx, token
    # ERS usable energy / deployment mode stays available as driving strategy info only.
    assert snap["telemetry"]["ers_pct"] is not None and "ers 可用储能" in ctx


def test_power_unit_faults_and_wear_never_trigger_ai_announcements() -> None:
    state = RaceState()
    now = time.time()
    triggers = []
    for p in _stress_packets():
        triggers += state.apply(p, now)
        now += 0.05
    triggers += state.poll_triggers(now + 0.6)
    for t in triggers:
        assert not str(t.get("key", "")).startswith(("engine_", "gearbox_"))
        text = f"{t.get('label', '')} {t.get('detail', '')}".lower()
        for token in ("动力单元", "engine", "引擎", "变速箱", "ers 故障", "mgu", "涡轮"):
            assert token not in text, (t.get("key"), text[:160])
    # Driver-relevant aero damage alert still works.
    assert any(t.get("key") == "aero_damage_35" for t in triggers)
