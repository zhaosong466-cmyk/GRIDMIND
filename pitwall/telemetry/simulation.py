"""Clearly-labelled local demo telemetry for first-run previews and UI smoke tests.

This never opens the game or writes to it. It feeds already-structured packets
through the same RaceState/trigger/service pipeline as real F1 25 UDP frames.
"""
from __future__ import annotations

import asyncio
import math
import time
from typing import Any

DEMO_UID = 2500250025002500
WEATHER = ["晴", "晴", "晴", "多云"]


def _header(pid: int, uid: int, now: float, total_frames: int) -> dict[str, Any]:
    return {
        "m_packetFormat": 2025, "m_gameYear": 25, "m_gameMajorVersion": 1, "m_gameMinorVersion": 0,
        "m_packetVersion": 1, "m_packetId": pid, "m_sessionUID": uid, "m_sessionTime": now,
        "m_frameIdentifier": total_frames & 0xFFFFFFFF, "m_overallFrameIdentifier": total_frames,
        "m_playerCarIndex": 0, "m_secondaryPlayerCarIndex": 255,
    }


def _wrap(pid: int, name: str, data: dict[str, Any], uid: int = DEMO_UID, frames: int = 1) -> dict[str, Any]:
    return {"header": _header(pid, uid, time.time(), frames), "packet_id": pid, "packet_name": name, "data": data}


class DemoSimulation:
    def __init__(self, service: Any) -> None:
        self.service = service
        self._task: asyncio.Task[Any] | None = None
        self._stop = asyncio.Event()
        self._frames = 1000
        self._uid = DEMO_UID
        self._cars = [
            ("YOU", 0, 25, "My Team"), ("VECTOR", 1, 16, "Scuderia Demo"), ("APEX", 1, 44, "Scuderia Demo"),
            ("ORBIT", 1, 1, "Apex Racing"), ("HALO", 1, 11, "Apex Racing"), ("QUARTZ", 1, 4, "Silver Arrow"),
            ("NOVA", 1, 63, "Silver Arrow"), ("KESTREL", 1, 23, "Blue Bulls"), ("LYNX", 1, 22, "Blue Bulls"),
            ("RIFT", 1, 14, "Alpine Demo"),
        ]

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="gridmind-demo-feed")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _run(self) -> None:
        started = time.monotonic()
        last_tick = started
        last_session = 0.0
        last_status = 0.0
        last_lap_pkt = 0.0
        lap_len_s = 26.0
        base_lap_ms = 91_450
        last_lap_ms = base_lap_ms
        cur_lap_ms = 0
        lap = 1
        laps_completed = 0
        try:
            while not self._stop.is_set():
                now_mono = time.monotonic()
                elapsed = now_mono - started
                dt = now_mono - last_tick
                last_tick = now_mono
                cur_lap_ms += dt * 1000.0
                if cur_lap_ms >= lap_len_s * 1000.0:
                    lap += 1
                    laps_completed += 1
                    last_lap_ms = int(base_lap_ms - (laps_completed % 4) * 95 + math.sin(laps_completed) * 140)
                    cur_lap_ms = 0
                # Race trimmed to 14 laps for a compact preview.
                pos = 4 - min(2, laps_completed // 4)
                speed = 292 + 68 * math.sin(elapsed * 0.55) + 16 * math.sin(elapsed * 1.7)
                throttle = max(0.0, min(1.0, 0.58 + 0.42 * math.sin(elapsed * 0.55 + 0.7)))
                brake = max(0.0, min(1.0, 0.82 * max(0.0, -math.cos(elapsed * 0.72)) if throttle < 0.35 else 0.0))
                gear = max(2, min(8, int(speed // 43)))
                rpm = int(7600 + 2700 * (throttle * 0.75 + 0.2 * math.sin(elapsed * 2.2)))
                self._frames += 1
                frames = self._frames
                # --- Session every ~1 s (4 Hz) ---
                if now_mono - last_session >= 1.0 or last_session == 0.0:
                    last_session = now_mono
                    session = {
                        "m_weather": 0, "m_trackTemperature": 39, "m_airTemperature": 25, "m_totalLaps": 14,
                        "m_trackLength": 5412, "m_sessionType": 15, "m_trackId": 7, "m_formula": 0,
                        "m_sessionTimeLeft": max(0, 1300 - int(elapsed)), "m_sessionDuration": 1400, "m_pitSpeedLimit": 80,
                        "m_gamePaused": 0, "m_isSpectating": 0, "m_spectatorCarIndex": 255, "m_securityCarStatus": 0,
                        "m_safetyCarStatus": 0, "m_networkGame": 0, "m_numWeatherForecastSamples": 3,
                        "m_forecastAccuracy": 1, "m_aiDifficulty": 78, "m_pitStopWindowIdealLap": 5,
                        "m_pitStopWindowLatestLap": 7, "m_pitStopRejoinPosition": 6, "m_pitStopRejoinPosition": 6,
                        "m_sessionType": 15, "m_numSafetyCarPeriods": 0, "m_numVirtualSafetyCarPeriods": 0,
                        "m_numRedFlagPeriods": 0, "m_marshalZones": [], "marshals_zones": [],
                        "marshal_zones": [{"m_zoneStart": i / 21, "m_zoneFlag": 1} for i in range(21)],
                        "weather_forecast": [
                            {"m_sessionType": 15, "m_timeOffset": 10, "m_weather": 1, "m_trackTemperature": 38, "m_trackTemperatureChange": 1, "m_airTemperature": 25, "m_airTemperatureChange": 2, "m_rainPercentage": 18},
                            {"m_sessionType": 15, "m_timeOffset": 20, "m_weather": 2, "m_trackTemperature": 36, "m_trackTemperatureChange": 1, "m_airTemperature": 24, "m_airTemperatureChange": 1, "m_rainPercentage": 42},
                            {"m_sessionType": 15, "m_timeOffset": 30, "m_weather": 3, "m_trackTemperature": 33, "m_trackTemperatureChange": 1, "m_airTemperature": 23, "m_airTemperatureChange": 1, "m_rainPercentage": 68},
                        ],
                    }
                    self.service.consume_parsed_packet(_wrap(1, "Session", session, self._uid, frames))
                if self._frames == 1001:
                    # Structured event packets as emitted by the parser.
                    for code, name in (("SSTA", "Session Started"), ("STLG", "Start Lights")):
                        ev = _wrap(3, "Event", {"event_code": code, "event_name": name, "details": {}}, self._uid, frames)
                        self.service.consume_parsed_packet(ev)
                # --- Participants every 5 s (and once immediately) ---
                if not hasattr(self, "_participants_sent") or now_mono - self._participants_sent >= 5.0:
                    self._participants_sent = now_mono
                    participants = []
                    for i, (nm, ai, num, team) in enumerate(self._cars):
                        participants.append({
                            "m_aiControlled": ai, "m_driverId": 255 if i == 0 else i, "m_networkId": 0, "m_teamId": i + 1,
                            "m_myTeam": 1 if i == 0 else 0, "m_raceNumber": num, "m_nationality": 1, "m_name": nm,
                            "m_yourTelemetry": 1, "m_showOnlineNames": 1, "m_techLevel": 1, "m_platform": 1, "m_numColours": 0,
                            "m_liveryColours": [],
                        })
                    self.service.consume_parsed_packet(_wrap(4, "Participants", {"m_numActiveCars": len(self._cars), "participants": participants}, self._uid, frames))
                # --- Lap Data 10 Hz ---
                if now_mono - last_lap_pkt >= 0.1:
                    last_lap_pkt = now_mono
                    rows = []
                    for i, (nm, ai, num, team) in enumerate(self._cars):
                        row = {k: 0 for k in ("m_lastLapTimeInMS", "m_currentLapTimeInMS", "m_sector1TimeMSPart", "m_sector1TimeMinutesPart", "m_sector2TimeMSPart", "m_sector2TimeMinutesPart", "m_deltaToCarInFrontMSPart", "m_deltaToCarInFrontMinutesPart", "m_deltaToRaceLeaderMSPart", "m_deltaToRaceLeaderMinutesPart", "m_safetyCarDelta", "m_carPosition", "m_currentLapNum", "m_pitStatus", "m_numPitStops", "m_sector", "m_currentLapInvalid", "m_penalties", "m_totalWarnings", "m_cornerCuttingWarnings", "m_numUnservedDriveThroughPens", "m_numUnservedStopGoPens", "m_gridPosition", "m_driverStatus", "m_resultStatus", "m_pitLaneTimerActive", "m_pitLaneTimeInLaneInMS", "m_pitStopTimerInMS", "m_pitStopShouldServePen", "m_speedTrapFastestSpeed", "m_speedTrapFastestLap")}
                        ipos = max(1, pos + (i if i == 0 else (i - 3 if i < 4 else i)))
                        # deterministic distinct positions for demo, player fixed at P4-ish
                        order = [2, 3, 1, 0, 4, 5, 6, 7, 8, 9]
                        ipos = order.index(i) + 1
                        row["m_carPosition"] = ipos
                        row["m_currentLapNum"] = min(14, lap)
                        row["m_lastLapTimeInMS"] = last_lap_ms if i == 0 else last_lap_ms + 250 + i * 170
                        row["m_currentLapTimeInMS"] = int(cur_lap_ms) if i == 0 else int((cur_lap_ms - i * 170) % (lap_len_s * 1000))
                        row["m_gridPosition"] = 6 if i == 0 else ipos
                        row["m_resultStatus"] = 2
                        row["m_driverStatus"] = 4
                        row["m_numPitStops"] = 0
                        row["m_sector"] = 0 if cur_lap_ms < lap_len_s * 333 else 1 if cur_lap_ms < lap_len_s * 666 else 2
                        if i == 0:
                            gap_ms = 1240 + int(520 * math.sin(elapsed * 0.07))
                            row["m_deltaToCarInFrontMSPart"], row["m_deltaToCarInFrontMinutesPart"] = gap_ms % 60000, 0
                            row["m_deltaToRaceLeaderMSPart"], row["m_deltaToRaceLeaderMinutesPart"] = (gap_ms + 4900) % 60000, 0
                            row["m_lastLapTimeInMS"] = last_lap_ms
                            row["m_pitLaneTimeInLaneInMS"] = 0
                        else:
                            front = abs(ipos - 1) * 2100 + i * 120
                            row["m_deltaToCarInFrontMSPart"] = front % 60000
                            row["m_deltaToRaceLeaderMSPart"] = (front + (ipos - 1) * 1900) % 60000
                        rows.append(row)
                    self.service.consume_parsed_packet(_wrap(2, "Lap Data", {"lap_data": rows, "m_timeTrialPBCarIdx": 255, "m_timeTrialRivalCarIdx": 255}, self._uid, frames))
                    # --- Telemetry 20 Hz ---
                    trows = []
                    for i, _car in enumerate(self._cars):
                        is_me = i == 0
                        sp = speed - i * 1.7 if is_me else speed * 0.975 - i * 1.3
                        trows.append({
                            "m_speed": max(45, int(sp)), "m_throttle": throttle if is_me else max(0.0, throttle - 0.02 * i),
                            "m_steer": 0.38 * math.sin(elapsed * 0.55) if is_me else 0.1 * math.sin(elapsed + i), "m_brake": brake if is_me else brake * 0.9,
                            "m_clutch": 0, "m_gear": gear if is_me else max(2, gear - i % 2), "m_engineRPM": rpm if is_me else rpm - 130 * i,
                            "m_drs": 1 if is_me and elapsed % 18 > 10 else 0, "m_revLightsPercent": int((rpm - 7000) / 5000 * 100) if is_me else 30,
                            "m_revLightsBitValue": 0, "m_brakesTemperature": [430 + i * 7, 425 + i * 6, 468 + i * 5, 455 + i * 6] if is_me else [380, 380, 390, 390],
                            "m_tyresSurfaceTemperature": [97 + i, 96 + i, 100 + i, 99 + i] if is_me else [88, 88, 90, 90],
                            "m_tyresInnerTemperature": [101, 100, 104, 103] if is_me else [92, 92, 93, 93],
                            "m_engineTemperature": 112 if is_me else 108, "m_tyresPressure": [22.7, 22.5, 23.1, 23.0] if is_me else [22.4] * 4,
                            "m_surfaceType": [0, 0, 0, 0], "m_suggestedGear": min(8, gear + 1) if is_me else 0,
                        })
                    self.service.consume_parsed_packet(_wrap(6, "Car Telemetry", {"car_telemetry": trows, "m_mfdPanelIndex": 255, "m_mfdPanelIndexSecondaryPlayer": 255, "m_suggestedGear": 0}, self._uid, frames))
                    # --- Car Status ~10 Hz ---
                    if now_mono - last_status >= 0.1:
                        last_status = now_mono
                        srows = []
                        for i, _car in enumerate(self._cars):
                            is_me = i == 0
                            age = laps_completed % 8
                            srows.append({
                                "m_tractionControl": 1, "m_antiLockBrakes": 1, "m_fuelMix": 1 if is_me else 0,
                                "m_frontBrakeBias": 56, "m_pitLimiterStatus": 0,
                                "m_fuelInTank": max(12.5, 92.0 - laps_completed * 7.3 - elapsed * 0.02) if is_me else 0,
                                "m_fuelCapacity": 110.0, "m_fuelRemainingLaps": max(-0.6, 3.0 - laps_completed * 0.24) if is_me else 0,
                                "m_maxRPM": 15000, "m_idleRPM": 4000, "m_maxGears": 8,
                                "m_drsAllowed": 1, "m_drsActivationDistance": 0, "m_actualTyreCompound": 17,
                                "m_visualTyreCompound": 17, "m_tyresAgeLaps": age if is_me else (age + i) % 12,
                                "m_vehicleFiaFlags": 1, "m_enginePowerICE": 690000 if is_me else 0, "m_enginePowerMGUK": 135000 if is_me else 0,
                                "m_ersStoreEnergy": (0.62 + 0.15 * math.sin(elapsed * 0.22)) * 4_000_000 if is_me else 0,
                                "m_ersDeployMode": 1 if is_me else 0, "m_ersHarvestedThisLapMGUK": 630000, "m_ersHarvestedThisLapMGUH": 410000,
                                "m_ersDeployedThisLap": 1300000, "m_networkPaused": 0,
                            })
                        self.service.consume_parsed_packet(_wrap(7, "Car Status", {"car_status": srows}, self._uid, frames))
                    # --- Car Damage 10 Hz ---
                    drows = []
                    wear_base = min(92.0, 58.0 + laps_completed * 1.3 + (elapsed % 26) * 0.035)
                    for i, _car in enumerate(self._cars):
                        is_me = i == 0
                        wear = [round(wear_base - (2 if j in (0, 1) else 0), 1) for j in range(4)] if is_me else [round(40 + j, 1) for j in range(4)]
                        drows.append({
                            "m_tyresWear": wear, "m_tyresDamage": [round(x * 0.12, 1) for x in wear],
                            "m_brakesDamage": [3.0, 3.2, 4.1, 4.0], "m_tyreBlisters": [0.0, 0.0, 2.0, 1.0],
                            "m_frontLeftWingDamage": 4, "m_frontRightWingDamage": 3, "m_rearWingDamage": 0, "m_floorDamage": 6,
                            "m_diffuserDamage": 2, "m_sidepodDamage": 1, "m_drsFault": 0, "m_ersFault": 0, "m_gearBoxDamage": 8,
                            "m_engineDamage": 5, "m_engineMGUHWear": 9, "m_engineESWear": 7, "m_engineCEWear": 5,
                            "m_engineICEWear": 11, "m_engineMGUKWear": 8, "m_engineTCWear": 6, "m_engineBlown": 0, "m_engineSeized": 0,
                        } if is_me else {"m_tyresWear": wear, "m_tyresDamage": [0, 0, 0, 0], "m_brakesDamage": [0, 0, 0, 0], "m_tyreBlisters": [0, 0, 0, 0], "m_frontLeftWingDamage": 0, "m_frontRightWingDamage": 0, "m_rearWingDamage": 0, "m_floorDamage": 0, "m_diffuserDamage": 0, "m_sidepodDamage": 0, "m_drsFault": 0, "m_ersFault": 0, "m_gearBoxDamage": 0, "m_engineDamage": 0, "m_engineMGUHWear": 0, "m_engineESWear": 0, "m_engineCEWear": 0, "m_engineICEWear": 0, "m_engineMGUKWear": 0, "m_engineTCWear": 0, "m_engineBlown": 0, "m_engineSeized": 0})
                    self.service.consume_parsed_packet(_wrap(10, "Car Damage", {"car_damage": drows}, self._uid, frames))
                info = self.service._udp_info
                info.update({"packets_received": info.get("packets_received", 0) + 1, "packet_hz": 20.0, "simulation_packets": True})
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            raise
