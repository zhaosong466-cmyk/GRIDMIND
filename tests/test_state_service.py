from __future__ import annotations

import asyncio
import contextlib
import time
from pathlib import Path
from typing import Any

import pytest

from pitwall.ai.context import build_messages, build_race_context
from pitwall.config import Config, DEFAULTS
from pitwall.service import EngineerService, _pop_speakable
from pitwall.telemetry.state import RaceState

UID = 4242424242424242


def wrap(pid: int, data: dict[str, Any], uid: int = UID) -> dict[str, Any]:
    return {
        "header": {
            "m_packetFormat": 2025, "m_gameYear": 25, "m_gameMajorVersion": 1, "m_gameMinorVersion": 0,
            "m_packetVersion": 1, "m_packetId": pid, "m_sessionUID": uid, "m_sessionTime": 12.0,
            "m_frameIdentifier": 1, "m_overallFrameIdentifier": 1, "m_playerCarIndex": 0, "m_secondaryPlayerCarIndex": 255,
        },
        "packet_id": pid, "packet_name": f"p{pid}", "data": data,
    }


def session_data(**overrides: Any) -> dict[str, Any]:
    data = {
        "m_weather": 0, "m_trackTemperature": 37, "m_airTemperature": 24, "m_totalLaps": 58,
        "m_trackLength": 5412, "m_sessionType": 15, "m_trackId": 10, "m_sessionTimeLeft": 3000,
        "m_pitSpeedLimit": 80, "m_safetyCarStatus": 0, "m_networkGame": 0, "m_numActiveCars": 0,
        "m_forecastAccuracy": 0, "m_pitStopWindowIdealLap": 24, "m_pitStopWindowLatestLap": 28,
        "m_pitStopRejoinPosition": 5, "m_weatherForecast": [],
        "marshal_zones": [{"m_zoneStart": i / 21, "m_zoneFlag": 1} for i in range(21)],
        "weather_forecast": [
            {"m_timeOffset": 0, "m_weather": 0, "m_rainPercentage": 5, "m_trackTemperature": 37, "m_airTemperature": 24},
            {"m_timeOffset": 15, "m_weather": 3, "m_rainPercentage": 70, "m_trackTemperature": 33, "m_airTemperature": 22},
        ],
        "m_numSafetyCarPeriods": 1, "m_numVirtualSafetyCarPeriods": 0, "m_numRedFlagPeriods": 0,
    }
    data.update(overrides)
    return data


def participants_data() -> dict[str, Any]:
    rows = []
    for i, name in enumerate(["Player One", "Rival A", "Rival B", "Rival C"]):
        rows.append({
            "m_aiControlled": 0 if i == 0 else 1, "m_driverId": 1, "m_networkId": 0, "m_teamId": 0 if i == 0 else i + 1,
            "m_myTeam": 1 if i == 0 else 0, "m_raceNumber": 11 + i, "m_nationality": 1, "m_name": name,
            "m_yourTelemetry": 0, "m_showOnlineNames": 1, "m_level": 1, "m_platform": 1, "m_numColours": 1,
        })
    return {"m_numActiveCars": len(rows), "participants": rows}


def lap_rows(lap: int = 10, gap_ms: int = 1234, pit: int = 0, penalties: int = 0) -> list[dict[str, Any]]:
    rows = []
    for i in range(4):
        rows.append({
            "m_lastLapTimeInMS": 92450 + i * 300, "m_currentLapTimeInMS": 30123 + i * 500,
            "m_sector1TimeMSPart": 28850, "m_sector1TimeMinutesPart": 0, "m_sector2TimeMSPart": 31220, "m_sector2TimeMinutesPart": 0,
            "m_deltaToCarInFrontMSPart": gap_ms % 60000, "m_deltaToCarInFrontMinutesPart": 0,
            "m_deltaToRaceLeaderMSPart": (gap_ms + 2500) % 60000, "m_deltaToRaceLeaderMinutesPart": 0,
            "m_carPosition": 3 if i == 0 else i + 1, "m_currentLapNum": lap, "m_pitStatus": pit if i == 0 else 0,
            "m_numPitStops": 1, "m_pitLaneTimerActive": 0, "m_pitLaneTimeInLaneInMS": 0, "m_pitStopTimerInMS": 0,
            "m_currentLapInvalid": 0, "m_penalties": penalties if i == 0 else 0, "m_totalWarnings": 0,
            "m_numUnservedDriveThroughPens": 0, "m_numUnservedStopGoPens": 0, "m_gridPosition": 5, "m_driverStatus": 4,
            "m_resultStatus": 2, "m_sector": 1,
        })
    return rows


def telemetry_rows() -> list[dict[str, Any]]:
    return [{
        "m_speed": 281, "m_throttle": 0.82, "m_steer": -0.12, "m_brake": 0.0, "m_clutch": 0, "m_gear": 7,
        "m_engineRPM": 11350, "m_drs": 1, "m_revLightsPercent": 80, "m_revLightsBitValue": 0,
        "m_brakesTemperature": [480, 470, 510, 500], "m_tyresSurfaceTemperature": [92, 93, 96, 95],
        "m_tyresInnerTemperature": [100, 101, 104, 103], "m_engineTemperature": 112,
        "m_tyresPressure": [22.4, 22.5, 23.0, 23.1], "m_surfaceType": [0, 0, 0, 0], "m_suggestedGear": 8,
    }] * 4


def status_rows(age: int = 8, fuel_laps: float = 18.0, ers_j: float = 2_800_000.0) -> list[dict[str, Any]]:
    row = {
        "m_tractionControl": 1, "m_antiLockBrakes": 1, "m_fuelMix": 1, "m_frontBrakeBias": 56, "m_pitLimiterStatus": 0,
        "m_fuelInTank": 42.0, "m_fuelCapacity": 110.0, "m_fuelRemainingLaps": fuel_laps, "m_maxRPM": 15000,
        "m_idleRPM": 4000, "m_maxGears": 8, "m_drsAllowed": 1, "m_drsActivationDistance": 0,
        "m_actualTyreCompound": 17, "m_visualTyreCompound": 17, "m_tyresAgeLaps": age, "m_vehicleFiaFlags": 1,
        "m_enginePowerICE": 690000.0, "m_enginePowerMGUK": 145000.0, "m_ersStoreEnergy": ers_j, "m_ersDeployMode": 1,
        "m_ersHarvestedThisLapMGUK": 652000.0, "m_ersHarvestedThisLapMGUH": 415000.0, "m_ersDeployedThisLap": 1200000.0,
        "m_networkPaused": 0,
    }
    return [row] * 4


def damage_rows(wear: float = 58.0) -> list[dict[str, Any]]:
    return [{
        "m_tyresWear": [wear, wear - 1, wear + 1, wear], "m_tyresDamage": [2.0, 2.0, 3.0, 2.5],
        "m_brakesDamage": [4, 4, 5, 5], "m_tyreBlisters": [1, 2, 0, 0],
        "m_frontLeftWingDamage": 4, "m_frontRightWingDamage": 3, "m_rearWingDamage": 0, "m_floorDamage": 6,
        "m_diffuserDamage": 2, "m_sidepodDamage": 1, "m_drsFault": 0, "m_ersFault": 0, "m_gearBoxDamage": 8,
        "m_engineDamage": 5, "m_engineMGUHWear": 9, "m_engineESWear": 7, "m_engineCEWear": 5,
        "m_engineICEWear": 11, "m_engineMGUKWear": 8, "m_engineTCWear": 6, "m_engineBlown": 0, "m_engineSeized": 0,
    }] * 4


def full_packets(**kw: Any) -> list[dict[str, Any]]:
    return [
        wrap(1, session_data(**{k: v for k, v in kw.items() if k in {"m_weather", "m_totalLaps", "m_sessionType", "m_safetyCarStatus"}})),
        wrap(4, participants_data()), wrap(2, {"lap_data": lap_rows(lap=kw.get("lap", 10), gap_ms=kw.get("gap_ms", 1234), pit=kw.get("pit", 0), penalties=kw.get("penalties", 0))}),
        wrap(6, {"car_telemetry": telemetry_rows(), "m_mfdPanelIndex": 255, "m_mfdPanelIndexSecondaryPlayer": 255, "m_suggestedGear": 8}),
        wrap(7, {"car_status": status_rows(age=kw.get("age", 8), fuel_laps=kw.get("fuel_laps", 18.0), ers_j=kw.get("ers_j", 2_800_000.0))}),
        wrap(10, {"car_damage": damage_rows(wear=kw.get("wear", 58.0))}),
    ]


def feed(state: RaceState, packets: list[dict[str, Any]], now: float | None = None) -> list[dict[str, Any]]:
    triggers: list[dict[str, Any]] = []
    for pkt in packets:
        triggers += state.apply(pkt, received_at=now)
    # The live service polls every ~0.35 s; advance the test clock past the
    # throttled periodic evaluation window after the burst of packets.
    triggers += state.poll_triggers((now if now is not None else time.time()) + 0.5)
    return triggers


def test_snapshot_normalizes_telemetry_and_restrictions() -> None:
    state = RaceState()
    now = 1_700_000_000.0
    ts = feed(state, full_packets(), now)
    assert any(t["key"] == "session_ready" for t in ts)
    snap = state.snapshot(now + 0.2)
    assert snap["live"] and not snap["stale"]
    t = snap["telemetry"]
    assert t["speed_kph"] == 281 and t["gear"] == 7 and t["position"] == 3
    assert t["lap"] == 10 and t["total_laps"] == 58
    assert t["gap_ahead_s"] == pytest.approx(1.234)
    assert t["gap_leader_s"] == pytest.approx(3.734)
    assert t["tyre"] == "C4（标注中性胎）"
    assert t["tyre_age"] == 8
    assert t["fuel_kg"] == pytest.approx(42.0)
    # Race MFD value is laps of fuel surplus AFTER the full race distance.
    assert t["fuel_surplus_laps"] == pytest.approx(18.0)
    assert t["fuel_laps_remaining"] is None
    assert t["fuel_data_basis"] == "race_surplus_after_finish"
    # Laps left including current lap (58-10+1=49) + +18.0 laps surplus.
    assert t["fuel_laps_available"] == pytest.approx(67.0) and t["fuel_laps"] == pytest.approx(67.0)
    assert t["ers_pct"] == pytest.approx(70.0)
    assert t["player"]["name"] == "Player One"
    assert t["tyre_wear_pct"] == pytest.approx(59.0)
    assert snap["session"]["weather"] == "晴"
    assert snap["session"]["forecast"][1]["rain_pct"] == 70.0
    assert snap["player"]["tyres"]["wear_pct"] == [58.0, 57.0, 59.0, 58.0]
    assert snap["player"]["gap_behind_s"] is not None
    assert state.snapshot(now + 10)["stale"] is True


def test_session_reset_drops_old_race() -> None:
    state = RaceState()
    feed(state, full_packets(), 1000.0)
    p2 = wrap(1, session_data(m_sessionType=18), uid=UID + 1)
    state.apply(p2, 1100.0)
    snap = state.snapshot(1100.1)
    assert snap["session"]["type"] == "计时赛"
    assert snap["telemetry"]["speed_kph"] == 0
    assert snap["telemetry"]["fuel_kg"] is None or snap["telemetry"]["fuel_kg"] == 0


def test_event_and_periodic_triggers() -> None:
    state = RaceState()
    now = 2000.0
    initial = feed(state, full_packets(fuel_laps=-0.5), now)
    assert any(t["key"].startswith("fuel_margin") for t in initial)
    events = [
        wrap(3, {"event_code": "SCAR", "event_name": "Safety Car", "details": {"safetyCarType": 1, "eventType": 0}}),
        wrap(3, {"event_code": "COLL", "event_name": "Collision", "details": {"vehicle1Idx": 0, "vehicle2Idx": 2}}),
        wrap(3, {"event_code": "PENA", "event_name": "Penalty Issued", "details": {"penaltyType": 3, "infringementType": 4, "vehicleIdx": 0, "otherVehicleIdx": 255, "time": 5, "lapNum": 10, "placesGained": 0}}),
    ]
    ts = []
    for p in events:
        ts += state.apply(p, now + 0.1)
    keys = [t["key"] for t in ts]
    assert "safety_car" in keys and "event:COLL:0:2" in keys and any(k.startswith("event:PENA:") for k in keys)
    assert all(t["priority"] in {"critical", "high", "medium"} for t in ts)


def test_fuel_tyre_and_pit_triggers() -> None:
    state = RaceState()
    now = 3000.0
    ts = feed(state, full_packets(fuel_laps=-2.0, wear=61.0, lap=52, total_laps=58), now=now)
    assert any(t["key"].startswith("fuel_margin") for t in ts)
    assert "tyre_wear_52" in [t["key"] for t in ts]
    # Pit entry/exit transition.
    for pkt in [wrap(2, {"lap_data": lap_rows(lap=52, pit=1)})]:
        ts2 = state.apply(pkt, now + 1)
    assert any(t["key"] == "pit_enter" for t in ts2)
    ts3 = state.apply(wrap(2, {"lap_data": lap_rows(lap=52, pit=0)}), now + 2)
    assert any(t["key"] == "pit_exit" for t in ts3)


def test_context_is_grounded_compact_and_has_gear() -> None:
    state = RaceState()
    feed(state, full_packets(fuel_laps=18.0), 4000.0)
    snap = state.snapshot(4000.1)
    text = build_race_context(snap, gear="concise")
    assert "<race_state>" in text and "C4（标注中性胎）" in text
    assert "回答档位：精简" in text and "42.0 kg" in text
    assert "正赛口径" in text and "完赛后富余 +18.0 圈" in text and "不是当前剩余可跑总圈数" in text
    assert len(text) < 9000  # bounded for low latency / token cost
    msgs = build_messages(system_prompt="测试角色", snapshot=snap, gear="standard", history=[{"role": "user", "content": "之前的问题"}, {"role": "assistant", "content": "之前的回答"}], user_text="现在轮胎怎么样？")
    assert msgs[0] == {"role": "system", "content": "测试角色"}
    assert msgs[-1] == {"role": "user", "content": "现在轮胎怎么样？"}
    assert len(msgs) == 5
    proactive = build_messages(system_prompt="角色", snapshot=snap, gear="standard", history=[], trigger={"label": "进站", "detail": "已进站", "priority": "high"})
    assert "内部系统事件" in proactive[-1]["content"] and "driver_spoke=false" in proactive[-1]["content"]
    assert proactive[-1]["role"] == "system"


def test_offline_context_does_not_invent_telemetry() -> None:
    text = build_race_context({"live": False})
    assert "尚未收到" in text and "不要假装" in text
    assert "P1" not in text


def test_speakable_split_is_stream_friendly() -> None:
    pieces, rest = _pop_speakable("先管理轮胎。接着看进站窗口，")
    assert pieces == ["先管理轮胎。"] and rest == "接着看进站窗口，"
    pieces2, rest2 = _pop_speakable(rest, flush=True)
    assert pieces2 == ["接着看进站窗口，"] and rest2 == ""
    long_pieces, remainder = _pop_speakable("这是一个很长的句子，" * 10)
    more, tail = _pop_speakable(remainder, flush=True)
    assert len(long_pieces + more) >= 2 and tail == ""


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    c = Config(tmp_path / "config.json")
    c.update({"tts_enabled": False, "simulation_mode": False, "proactive_cooldown_s": 3.0})
    return c


def test_service_mock_reply_and_audio_queue(cfg: Config) -> None:
    async def run() -> None:
        config = Config(cfg.path)
        state = RaceState()
        service = EngineerService(config, state, mock=True)
        await service.start()
        try:
            await service.submit_text("现在轮胎怎么样？", source="text")
            for _ in range(200):
                if service.messages[-1].get("role") == "assistant" and not service.messages[-1].get("pending"):
                    break
                await asyncio.sleep(0.02)
            last = service.messages[-1]
            assert last["role"] == "assistant" and last["kind"] == "reply"
            assert "演示模式" in last["text"] and not last.get("pending")
            assert last["meta"]["mock"] is True
            ui = service.ui_state()
            assert ui["ai"]["ready"] is True and ui["ai"]["status"] == "演示模式"
            assert ui["app"]["name"] == "GRIDMIND"
            assert len([m for m in ui["messages"] if m["role"] == "user"]) == 1
        finally:
            await service.shutdown()
    asyncio.run(run())


def test_service_proactive_and_barge_in(cfg: Config) -> None:
    async def run() -> None:
        config = Config(cfg.path)
        config.update({"gear": "detailed"})
        state = RaceState()
        service = EngineerService(config, state, mock=True)
        await service.start()
        try:
            now = time.time()
            for pkt in full_packets(fuel_laps=-0.5):
                state.apply(pkt, received_at=now)
            # The service records triggers from the live stream; let its background tick run.
            for pkt in full_packets(fuel_laps=-0.5):
                await service.on_parsed_packet(pkt)
            for _ in range(250):
                if any(m.get("kind") == "proactive" and not m.get("pending") for m in service.messages):
                    break
                await asyncio.sleep(0.02)
            proactive = [m for m in service.messages if m.get("kind") == "proactive"]
            assert proactive and not proactive[-1].get("pending")
            assert "演示模式" in proactive[-1]["text"]
            # Start a longer response, then barge in like the microphone/hotkey path.
            await service.submit_text("请详细说明轮胎和进站策略。", source="voice")
            await asyncio.sleep(0.04)
            await service.on_barge_in()
            await asyncio.sleep(0.03)
            interrupted = [m for m in service.messages if m.get("role") == "assistant" and m.get("pending") is False and m.get("interrupted")]
            assert interrupted, "older assistant reply should be marked interrupted"
            assert service._current_task is None
            await service.submit_text("燃油还够吗？", source="text")
            for _ in range(250):
                if service._current_task is None:
                    break
                await asyncio.sleep(0.02)
            assert "剩余燃油" in service.messages[-1]["text"] or "燃油" in service.messages[-1]["text"]
        finally:
            await service.shutdown()
    asyncio.run(run())


def test_api_not_configured_message(cfg: Config) -> None:
    async def run() -> None:
        config = Config(cfg.path)
        # Clear default secrets and disable mock: non-local endpoint without key.
        service = EngineerService(config, RaceState(), mock=False)
        await service.start()
        try:
            assert not service.api_ready()
            await service.submit_text("你好", source="text")
            assert service.messages[-1]["kind"] == "alert"
            assert "尚未" in service.messages[-1]["text"] or "API" in service.messages[-1]["text"]
            res = await service.test_api()
            assert res["ok"] is False
        finally:
            await service.shutdown()
    asyncio.run(run())


def test_settings_mask_secrets_and_validate(cfg: Config) -> None:
    config = Config(cfg.path)
    changed = config.update({
        "llm_api_key": "sk-test-super-secret", "udp_port": "20778", "gear": "detailed",
        "mic_mode": "always_on", "tts_volume": 5, "unknown_key": "ignored", "ptt_key": "x",
    })
    assert changed["llm_api_key"] == "sk-test-super-secret"
    pub = config.public()
    assert pub["llm_api_key"] == "••••••••"
    assert pub["udp_port"] == 20778 and pub["gear"] == "detailed" and pub["tts_volume"] == 1.0
    assert pub["ptt_key"] == "x"
    config.update({"llm_api_key": "••••••••", "gear": "invalid"})
    assert config.get("llm_api_key") == "sk-test-super-secret"
    assert config.get("gear") == "standard"
    # Reload from disk keeps the secret but never exposes it through public().
    assert Config(cfg.path).get("llm_api_key") == "sk-test-super-secret"
