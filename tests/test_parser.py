"""Self-tests for the F1 25 (UDP format 2025) telemetry parser.

The tests are intentionally dependency-free (standard library + the parser),
so they can be executed with ``pytest`` or directly with plain Python.

Every fixed-size datagram is synthesised from the workbook's field tables in
wire order (see "02 字段明细" / "05 校验对照" of F1_25_UDP遥测数据分类表.xlsx)
using struct layouts that are written out independently from the parser's own
declarative tables.  Packet sizes, field names, signedness, signed/unsigned
ranges, nested arrays and the interleaved Session wire layout are asserted.
"""

from __future__ import annotations

import json
import struct
from typing import Any

from pitwall.telemetry import (
    EVENT_NAMES,
    FORMAT_2025,
    HEADER_SIZE,
    PACKET_NAMES,
    PACKET_SIZES,
    PacketId,
    TelemetryParseError,
    parse_header,
    parse_packet,
)

# --------------------------------------------------------------------------- #
# Generic helpers
# --------------------------------------------------------------------------- #

HEADER_FMT = "<HBBBBBQfIIBB"  # 29 B: format, year, major, minor, pkt ver, pkt id, ...
HEADER_FIELDS = (
    "m_packetFormat",
    "m_gameYear",
    "m_gameMajorVersion",
    "m_gameMinorVersion",
    "m_packetVersion",
    "m_packetId",
    "m_sessionUID",
    "m_sessionTime",
    "m_frameIdentifier",
    "m_overallFrameIdentifier",
    "m_playerCarIndex",
    "m_secondaryPlayerCarIndex",
)
assert struct.calcsize(HEADER_FMT) == HEADER_SIZE == 29

WORKBOOK_SIZES = (
    1349, 753, 1285, 45, 1284, 1133, 1352, 1239,
    1042, 954, 1041, 1460, 231, 273, 101, 1131,
)
WORKBOOK_NAMES = (
    "Motion", "Session", "Lap Data", "Event", "Participants", "Car Setups",
    "Car Telemetry", "Car Status", "Final Classification", "Lobby Info",
    "Car Damage", "Session History", "Tyre Sets", "Motion Ex", "Time Trial",
    "Lap Positions",
)

DEFAULT_HEADER: dict[str, Any] = {
    "fmt": 2025,
    "game_year": 25,
    "major": 1,
    "minor": 0,
    "version": 1,
    "session_uid": 0x1122334455667788,
    "session_time": 10.5,
    "frame": 7,
    "overall": 8,
    "player": 4,
    "secondary": 255,
}


def make_header(packet_id: int, **overrides: Any) -> bytes:
    values = dict(DEFAULT_HEADER)
    values.update(overrides)
    return struct.pack(
        HEADER_FMT,
        values["fmt"],
        values["game_year"],
        values["major"],
        values["minor"],
        values["version"],
        packet_id,
        values["session_uid"],
        values["session_time"],
        values["frame"],
        values["overall"],
        values["player"],
        values["secondary"],
    )


def _expect_raises(exc_type: type[BaseException], func: Any, *args: Any, **kwargs: Any) -> BaseException:
    try:
        func(*args, **kwargs)
    except exc_type as exc:
        return exc
    except Exception as exc:  # pragma: no cover - diagnostic aid
        raise AssertionError(f"expected {exc_type.__name__}, got {type(exc).__name__}: {exc}") from exc
    raise AssertionError(f"expected {exc_type.__name__}, but nothing was raised")


def _parse_ok(packet_id: int, payload: bytes, **header_overrides: Any) -> dict[str, Any]:
    datagram = make_header(packet_id, **header_overrides) + payload
    assert len(datagram) == PACKET_SIZES[packet_id], (
        f"builder produced {len(datagram)} B for id {packet_id}, workbook says {PACKET_SIZES[packet_id]} B"
    )
    parsed = parse_packet(datagram)
    assert parsed is not None, f"parser rejected valid synthetic packet id {packet_id}"
    assert parsed["packet_id"] == packet_id
    assert parsed["packet_name"] == PACKET_NAMES[packet_id]
    assert parsed["header"]["m_packetId"] == packet_id
    assert len(parsed["header"]) == 12
    return parsed


# Test-local struct layout description: (field name, struct code[, count]).
Layout = tuple[tuple[Any, ...], ...]


def _layout_format(layout: Layout) -> str:
    parts = ["<"]
    for entry in layout:
        code = entry[1]
        count = entry[2] if len(entry) > 2 else 1
        parts.append(code if count == 1 else f"{count}{code}")
    return "".join(parts)


def _pack_record(layout: Layout, values: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    """Pack one record independently and return (raw bytes, expected decoded dict)."""
    flat: list[Any] = []
    for entry in layout:
        name, code = entry[0], entry[1]
        count = entry[2] if len(entry) > 2 else 1
        value = values[name]
        if code == "s":
            assert isinstance(value, (bytes, bytearray)) and len(value) == count, name
            flat.append(bytes(value))
        elif count == 1:
            flat.append(value)
        else:
            assert isinstance(value, (list, tuple)) and len(value) == count, name
            flat.extend(value)
    raw = struct.pack(_layout_format(layout), *flat)

    expected: dict[str, Any] = {}
    for entry in layout:
        name, code = entry[0], entry[1]
        count = entry[2] if len(entry) > 2 else 1
        value = values[name]
        if code == "s":
            expected[name] = bytes(value).split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        elif count == 1:
            expected[name] = value
        else:
            expected[name] = list(value)
    return raw, expected


def _name_slot(raw: bytes) -> bytes:
    assert len(raw) <= 32
    return raw + b"\x00" * (32 - len(raw))


def _slot_with_tail(head: bytes, tail: bytes) -> bytes:
    raw = head + b"\x00" + tail
    return (raw + b"\x00" * 32)[:32]


# --------------------------------------------------------------------------- #
# Constants and header
# --------------------------------------------------------------------------- #


def test_constants_match_workbook() -> None:
    assert FORMAT_2025 == 2025
    assert HEADER_SIZE == 29
    assert PACKET_SIZES == WORKBOOK_SIZES
    assert PACKET_NAMES == WORKBOOK_NAMES
    assert len(PACKET_SIZES) == len(PACKET_NAMES) == 16
    assert [int(member) for member in PacketId] == list(range(16))
    assert [member.value for member in PacketId] == list(range(16))
    assert PacketId.LAP_POSITIONS == 15
    assert len(EVENT_NAMES) == 21
    assert list(EVENT_NAMES) == [
        "SSTA", "SEND", "FTLP", "RTMT", "DRSE", "DRSD", "TMPT", "CHQF", "RCWN",
        "PENA", "SPTP", "STLG", "LGOT", "DTSV", "SGSV", "FLBK", "BUTN", "RDFL",
        "OVTK", "SCAR", "COLL",
    ]
    assert EVENT_NAMES["SPTP"] == "Speed Trap Triggered"
    assert EVENT_NAMES["SGSV"] == "Stop-Go Penalty Served"
    assert EVENT_NAMES["COLL"] == "Collision"


def test_header_raw_fields_and_parse_header() -> None:
    datagram = make_header(
        3,
        game_year=25,
        major=1,
        minor=12,
        version=1,
        session_uid=0xFEDCBA9876543210,
        session_time=123.5,
        frame=0xFFFFFFFE,
        overall=0x80000001,
        player=21,
        secondary=255,
    ) + b"SSTA" + bytes(12)

    expected = {
        "m_packetFormat": 2025,
        "m_gameYear": 25,
        "m_gameMajorVersion": 1,
        "m_gameMinorVersion": 12,
        "m_packetVersion": 1,
        "m_packetId": 3,
        "m_sessionUID": 0xFEDCBA9876543210,
        "m_sessionTime": 123.5,
        "m_frameIdentifier": 0xFFFFFFFE,
        "m_overallFrameIdentifier": 0x80000001,
        "m_playerCarIndex": 21,
        "m_secondaryPlayerCarIndex": 255,
    }
    assert parse_header(datagram) == expected
    assert list(parse_header(datagram)) == list(HEADER_FIELDS)  # type: ignore[arg-type]
    for key, value in expected.items():
        parsed_value = parse_header(datagram)[key]  # type: ignore[index]
        if key == "m_sessionTime":
            assert type(parsed_value) is float and parsed_value == value
        else:
            assert type(parsed_value) is int and parsed_value == value

    parsed = parse_packet(datagram)
    assert parsed is not None
    assert parsed["header"] == expected
    assert parsed["packet_id"] == 3
    assert parsed["packet_name"] == "Event"
    assert parsed["data"] == {"event_code": "SSTA", "event_name": "Session Started", "details": {}}

    # parse_header only needs 29 bytes and does not validate format/packet id.
    short_header_only = struct.pack(HEADER_FMT, 1999, 0, 0, 0, 0, 99, 0, 0.0, 0, 0, 0, 0)
    header = parse_header(short_header_only)
    assert header is not None and header["m_packetFormat"] == 1999 and header["m_packetId"] == 99
    assert parse_header(b"\x00" * 28) is None
    assert parse_header(b"") is None
    assert parse_header(None) is None  # type: ignore[arg-type]
    assert parse_header("not bytes") is None  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# 0 Motion
# --------------------------------------------------------------------------- #

MOTION_LAYOUT: Layout = (
    ("m_worldPositionX", "f"), ("m_worldPositionY", "f"), ("m_worldPositionZ", "f"),
    ("m_worldVelocityX", "f"), ("m_worldVelocityY", "f"), ("m_worldVelocityZ", "f"),
    ("m_worldForwardDirX", "h"), ("m_worldForwardDirY", "h"), ("m_worldForwardDirZ", "h"),
    ("m_worldRightDirX", "h"), ("m_worldRightDirY", "h"), ("m_worldRightDirZ", "h"),
    ("m_gForceLateral", "f"), ("m_gForceLongitudinal", "f"), ("m_gForceVertical", "f"),
    ("m_yaw", "f"), ("m_pitch", "f"), ("m_roll", "f"),
)
assert _layout_format(MOTION_LAYOUT) == "<" + "f" * 6 + "h" * 6 + "f" * 6
assert struct.calcsize("<6f6h6f") == 60
assert struct.calcsize(_layout_format(MOTION_LAYOUT)) == 60


def _motion_values(i: int) -> dict[str, Any]:
    return {
        "m_worldPositionX": i * 0.5 - 3.0,
        "m_worldPositionY": i * 0.25 + 1.5,
        "m_worldPositionZ": -i * 0.125,
        "m_worldVelocityX": i * 0.0625 - 2.0,
        "m_worldVelocityY": i * 0.03125 + 0.5,
        "m_worldVelocityZ": 12.0 - i * 0.25,
        "m_worldForwardDirX": -32768 + i * 100,
        "m_worldForwardDirY": 32767 - i,
        "m_worldForwardDirZ": -30000 + i * 7,
        "m_worldRightDirX": 12345 - i * 11,
        "m_worldRightDirY": -12346 + i * 13,
        "m_worldRightDirZ": 32767 if i == 21 else -i,
        "m_gForceLateral": -i * 0.03125,
        "m_gForceLongitudinal": i * 0.5 - 1.0,
        "m_gForceVertical": i * 0.015625,
        "m_yaw": i * 0.0078125,
        "m_pitch": -i * 0.00390625,
        "m_roll": (i - 10) * 0.03125,
    }


def _build_motion() -> tuple[bytes, dict[str, Any]]:
    parts: list[bytes] = []
    records: list[dict[str, Any]] = []
    for i in range(22):
        raw, expected = _pack_record(MOTION_LAYOUT, _motion_values(i))
        parts.append(raw)
        records.append(expected)
    return b"".join(parts), {"car_motion": records}


def test_motion_packet() -> None:
    payload, expected = _build_motion()
    assert len(payload) == 22 * 60 == PACKET_SIZES[0] - HEADER_SIZE
    parsed = _parse_ok(0, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == ["car_motion"]
    assert len(data["car_motion"]) == 22
    assert list(data["car_motion"][0]) == [entry[0] for entry in MOTION_LAYOUT]
    first, last = data["car_motion"][0], data["car_motion"][21]
    assert first["m_worldPositionX"] == -3.0
    assert first["m_worldForwardDirX"] == -32768 and first["m_worldForwardDirY"] == 32767
    assert last["m_worldRightDirZ"] == 32767 and last["m_worldForwardDirX"] == -32768 + 2100
    assert last["m_roll"] == (21 - 10) * 0.03125
    assert type(first["m_worldForwardDirX"]) is int and type(first["m_worldPositionX"]) is float


# --------------------------------------------------------------------------- #
# 1 Session -- real wire order, arrays interleaved with fixed scalars
# --------------------------------------------------------------------------- #


def _build_session() -> tuple[bytes, dict[str, Any]]:
    parts: list[bytes] = []
    expected: dict[str, Any] = {}
    offset = 0

    def add(name: str, fmt: str, value: Any) -> None:
        nonlocal offset
        raw = struct.pack("<" + fmt, value)
        parts.append(raw)
        offset += len(raw)
        expected[name] = value

    # Prefix (19 B) up to and including m_numMarshalZones.
    add("m_weather", "B", 4)
    add("m_trackTemperature", "b", -3)
    add("m_airTemperature", "b", 19)
    add("m_totalLaps", "B", 78)
    add("m_trackLength", "H", 5412)
    add("m_sessionType", "B", 15)
    add("m_trackId", "b", 7)
    add("m_formula", "B", 0)
    add("m_sessionTimeLeft", "H", 3600)
    add("m_sessionDuration", "H", 5400)
    add("m_pitSpeedLimit", "B", 80)
    add("m_gamePaused", "B", 0)
    add("m_isSpectating", "B", 0)
    add("m_spectatorCarIndex", "B", 255)
    add("m_sliProNativeSupport", "B", 1)
    add("m_numMarshalZones", "B", 21)
    assert offset == 19

    # MarshalZone[21] sits immediately after m_numMarshalZones on the wire.
    zones: list[dict[str, Any]] = []
    for i in range(21):
        zone = {"m_zoneStart": i * 0.25, "m_zoneFlag": (-1, 0, 1, 2, 3)[i % 5]}
        raw = struct.pack("<fb", zone["m_zoneStart"], zone["m_zoneFlag"])
        parts.append(raw)
        offset += len(raw)
        zones.append(zone)
    expected["marshal_zones"] = zones
    assert offset == 19 + 105 == 124

    add("m_safetyCarStatus", "B", 2)
    add("m_networkGame", "B", 1)
    add("m_numWeatherForecastSamples", "B", 64)
    assert offset == 127

    # WeatherForecastSample[64] sits between m_numWeatherForecastSamples and m_forecastAccuracy.
    forecasts: list[dict[str, Any]] = []
    for i in range(64):
        sample = {
            "m_sessionType": 10 if i < 32 else 14,
            "m_timeOffset": i * 4,
            "m_weather": i % 6,
            "m_trackTemperature": 28 - i,
            "m_trackTemperatureChange": (i % 3) - 1,
            "m_airTemperature": 22 - i,
            "m_airTemperatureChange": (i % 3) - 1,
            "m_rainPercentage": (i * 7) % 101,
        }
        raw = struct.pack("<3B4bB", *sample.values())
        parts.append(raw)
        offset += len(raw)
        forecasts.append(sample)
    expected["weather_forecast"] = forecasts
    assert offset == 127 + 512 == 639

    add("m_forecastAccuracy", "B", 1)
    add("m_aiDifficulty", "B", 110)
    add("m_seasonLinkIdentifier", "I", 0x80000001)
    add("m_weekendLinkIdentifier", "I", 0xA1B2C3D4)
    add("m_sessionLinkIdentifier", "I", 0xFFFFFFFE)
    add("m_pitStopWindowIdealLap", "B", 24)
    add("m_pitStopWindowLatestLap", "B", 31)
    add("m_pitStopRejoinPosition", "B", 8)
    add("m_steeringAssist", "B", 0)
    add("m_brakingAssist", "B", 2)
    add("m_gearboxAssist", "B", 3)
    add("m_pitAssist", "B", 1)
    add("m_pitReleaseAssist", "B", 0)
    add("m_ERSAssist", "B", 1)
    add("m_DRSAssist", "B", 0)
    add("m_dynamicRacingLine", "B", 2)
    add("m_dynamicRacingLineType", "B", 1)
    add("m_gameMode", "B", 4)
    add("m_ruleSet", "B", 1)
    add("m_timeOfDay", "I", 845)
    add("m_sessionLength", "B", 5)
    add("m_speedUnitsLeadPlayer", "B", 1)
    add("m_temperatureUnitsLeadPlayer", "B", 0)
    add("m_speedUnitsSecondaryPlayer", "B", 0)
    add("m_temperatureUnitsSecondaryPlayer", "B", 1)
    add("m_numSafetyCarPeriods", "B", 2)
    add("m_numVirtualSafetyCarPeriods", "B", 3)
    add("m_numRedFlagPeriods", "B", 1)
    assert offset == 679
    add("m_equalCarPerformance", "B", 1)
    add("m_recoveryMode", "B", 2)
    add("m_flashbackLimit", "B", 3)
    add("m_surfaceType", "B", 1)
    add("m_lowFuelMode", "B", 0)
    add("m_raceStarts", "B", 1)
    add("m_tyreTemperature", "B", 1)
    add("m_pitLaneTyreSim", "B", 0)
    add("m_carDamage", "B", 2)
    add("m_carDamageRate", "B", 1)
    add("m_collisions", "B", 2)
    add("m_collisionsOffForFirstLapOnly", "B", 0)
    add("m_mpUnsafePitRelease", "B", 1)
    add("m_mpOffForGriefing", "B", 0)
    add("m_cornerCuttingStringency", "B", 1)
    add("m_parcFermeRules", "B", 0)
    add("m_pitStopExperience", "B", 2)
    add("m_safetyCar", "B", 3)
    add("m_safetyCarExperience", "B", 1)
    add("m_formationLap", "B", 1)
    add("m_formationLapExperience", "B", 0)
    add("m_redFlags", "B", 2)
    add("m_affectsLicenceLevelSolo", "B", 1)
    add("m_affectsLicenceLevelMP", "B", 0)
    add("m_numSessionsInWeekend", "B", 6)
    weekend = [1, 2, 3, 4, 5, 7, 10, 14, 15, 17, 18, 0]
    raw = struct.pack("<12B", *weekend)
    parts.append(raw)
    offset += len(raw)
    expected["weekend_structure"] = weekend
    expected["m_weekendStructure"] = weekend
    add("m_sector2LapDistanceStart", "f", 1850.5)
    add("m_sector3LapDistanceStart", "f", 3421.25)
    assert offset == 724
    return b"".join(parts), expected


def test_session_packet_wire_layout() -> None:
    payload, expected = _build_session()
    assert len(payload) == 724 == PACKET_SIZES[1] - HEADER_SIZE
    parsed = _parse_ok(1, payload)
    data = parsed["data"]
    assert data == expected

    # Interleaved arrays must be decoded at their true wire offsets.
    assert list(data)[:17] == list(expected)[:17]
    assert data["marshal_zones"][0] == {"m_zoneStart": 0.0, "m_zoneFlag": -1}
    assert data["marshal_zones"][20] == {"m_zoneStart": 5.0, "m_zoneFlag": -1}
    assert len(data["marshal_zones"]) == 21 and len(data["weather_forecast"]) == 64
    first_fc, last_fc = data["weather_forecast"][0], data["weather_forecast"][63]
    assert first_fc == {
        "m_sessionType": 10, "m_timeOffset": 0, "m_weather": 0,
        "m_trackTemperature": 28, "m_trackTemperatureChange": -1,
        "m_airTemperature": 22, "m_airTemperatureChange": -1, "m_rainPercentage": 0,
    }
    assert last_fc["m_sessionType"] == 14 and last_fc["m_timeOffset"] == 252
    assert last_fc["m_trackTemperature"] == -35 and last_fc["m_airTemperature"] == -41
    assert last_fc["m_weather"] == 3 and last_fc["m_rainPercentage"] == 37
    # Scalars that follow the interleaved arrays must not be shifted.
    assert data["m_safetyCarStatus"] == 2 and data["m_networkGame"] == 1
    assert data["m_forecastAccuracy"] == 1
    assert data["m_aiDifficulty"] == 110 and data["m_seasonLinkIdentifier"] == 0x80000001
    assert data["m_weekendLinkIdentifier"] == 0xA1B2C3D4
    assert data["m_sessionLinkIdentifier"] == 0xFFFFFFFE
    assert data["m_timeOfDay"] == 845
    assert data["m_ERSAssist"] == 1 and data["m_DRSAssist"] == 0
    assert data["m_mpUnsafePitRelease"] == 1 and data["m_mpOffForGriefing"] == 0
    assert data["weekend_structure"] == [1, 2, 3, 4, 5, 7, 10, 14, 15, 17, 18, 0]
    assert data["m_weekendStructure"] is data["weekend_structure"]
    assert data["m_sector2LapDistanceStart"] == 1850.5
    assert data["m_sector3LapDistanceStart"] == 3421.25
    assert type(data["m_trackId"]) is int and data["m_trackId"] == 7
    assert type(data["m_trackTemperature"]) is int and data["m_trackTemperature"] == -3
    # Raw layout spot-checks, relative to the start of the datagram.
    assert payload[19:24] == struct.pack("<fb", 0.0, -1)
    assert payload[124:127] == struct.pack("<3B", 2, 1, 64)
    assert payload[127:135] == struct.pack("<3B4bB", 10, 0, 0, 28, -1, 22, -1, 0)
    assert payload[639] == 1 and payload[678] == 1 and payload[716:720] == struct.pack("<f", 1850.5)


def test_session_structure_counts_match_workbook() -> None:
    payload, _ = _build_session()
    data = _parse_ok(1, payload)["data"]
    # 74 scalar m_* fields + 3 container keys (+ 1 alias) = 78 keys.
    scalar_names = [key for key in data if key.startswith("m_") and key != "m_weekendStructure"]
    assert len(scalar_names) == 74, len(scalar_names)
    assert len(data) == 78
    assert len(data["marshal_zones"]) == 21
    assert len(data["weather_forecast"]) == 64
    assert len(data["weekend_structure"]) == 12


# --------------------------------------------------------------------------- #
# 2 Lap Data
# --------------------------------------------------------------------------- #

LAP_DATA_LAYOUT: Layout = (
    ("m_lastLapTimeInMS", "I"), ("m_currentLapTimeInMS", "I"),
    ("m_sector1TimeMSPart", "H"), ("m_sector1TimeMinutesPart", "B"),
    ("m_sector2TimeMSPart", "H"), ("m_sector2TimeMinutesPart", "B"),
    ("m_deltaToCarInFrontMSPart", "H"), ("m_deltaToCarInFrontMinutesPart", "B"),
    ("m_deltaToRaceLeaderMSPart", "H"), ("m_deltaToRaceLeaderMinutesPart", "B"),
    ("m_lapDistance", "f"), ("m_totalDistance", "f"), ("m_safetyCarDelta", "f"),
    ("m_carPosition", "B"), ("m_currentLapNum", "B"), ("m_pitStatus", "B"),
    ("m_numPitStops", "B"), ("m_sector", "B"), ("m_currentLapInvalid", "B"),
    ("m_penalties", "B"), ("m_totalWarnings", "B"), ("m_cornerCuttingWarnings", "B"),
    ("m_numUnservedDriveThroughPens", "B"), ("m_numUnservedStopGoPens", "B"),
    ("m_gridPosition", "B"), ("m_driverStatus", "B"), ("m_resultStatus", "B"),
    ("m_pitLaneTimerActive", "B"), ("m_pitLaneTimeInLaneInMS", "H"),
    ("m_pitStopTimerInMS", "H"), ("m_pitStopShouldServePen", "B"),
    ("m_speedTrapFastestSpeed", "f"), ("m_speedTrapFastestLap", "B"),
)
LAP_TAIL_LAYOUT: Layout = (("m_timeTrialPBCarIdx", "B"), ("m_timeTrialRivalCarIdx", "B"))
assert _layout_format(LAP_DATA_LAYOUT) == "<IIHBHBHBHBfff" + "B" * 15 + "HHBfB"
assert struct.calcsize(_layout_format(LAP_DATA_LAYOUT)) == 57

_LAP_BYTE_FIELDS = (
    "m_carPosition", "m_currentLapNum", "m_pitStatus", "m_numPitStops", "m_sector",
    "m_currentLapInvalid", "m_penalties", "m_totalWarnings", "m_cornerCuttingWarnings",
    "m_numUnservedDriveThroughPens", "m_numUnservedStopGoPens", "m_gridPosition",
    "m_driverStatus", "m_resultStatus", "m_pitLaneTimerActive",
)


def _lap_values(i: int) -> dict[str, Any]:
    values: dict[str, Any] = {
        "m_lastLapTimeInMS": 0xFFFFFFF0 if i == 21 else 90_000 + i * 137,
        "m_currentLapTimeInMS": 0x80000000 if i == 21 else 45_000 + i * 53,
        "m_sector1TimeMSPart": 28_500 + i * 3,
        "m_sector1TimeMinutesPart": i % 2,
        "m_sector2TimeMSPart": 31_000 + i * 5,
        "m_sector2TimeMinutesPart": (i + 1) % 2,
        "m_deltaToCarInFrontMSPart": 1_000 + i * 11,
        "m_deltaToCarInFrontMinutesPart": i % 3,
        "m_deltaToRaceLeaderMSPart": 5_000 + i * 17,
        "m_deltaToRaceLeaderMinutesPart": (i * 2) % 4,
        "m_lapDistance": i * 125.5 - 50.25,
        "m_totalDistance": i * 1000.5 + 3000.25,
        "m_safetyCarDelta": -i * 0.5 + 1.25,
    }
    for j, name in enumerate(_LAP_BYTE_FIELDS):
        values[name] = (i * 9 + j * 7 + 1) % 256
    values.update(
        {
            "m_pitLaneTimeInLaneInMS": 3000 + i * 7,
            "m_pitStopTimerInMS": 2500 + i * 9,
            "m_pitStopShouldServePen": i % 2,
            "m_speedTrapFastestSpeed": 320.25 + i * 0.5,
            "m_speedTrapFastestLap": (i * 11) % 256,
        }
    )
    return values


def _build_lap_data() -> tuple[bytes, dict[str, Any]]:
    parts: list[bytes] = []
    records: list[dict[str, Any]] = []
    for i in range(22):
        raw, expected = _pack_record(LAP_DATA_LAYOUT, _lap_values(i))
        parts.append(raw)
        records.append(expected)
    tail_raw, tail_expected = _pack_record(
        LAP_TAIL_LAYOUT, {"m_timeTrialPBCarIdx": 17, "m_timeTrialRivalCarIdx": 255}
    )
    return b"".join(parts) + tail_raw, {"lap_data": records, **tail_expected}


def test_lap_data_packet() -> None:
    payload, expected = _build_lap_data()
    assert len(payload) == 22 * 57 + 2 == 1256 == PACKET_SIZES[2] - HEADER_SIZE
    parsed = _parse_ok(2, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == ["lap_data", "m_timeTrialPBCarIdx", "m_timeTrialRivalCarIdx"]
    assert len(data["lap_data"]) == 22
    first = data["lap_data"][0]
    assert list(first) == [entry[0] for entry in LAP_DATA_LAYOUT]
    assert first["m_lastLapTimeInMS"] == 90_000 and first["m_currentLapTimeInMS"] == 45_000
    assert first["m_sector1TimeMSPart"] == 28_500 and first["m_sector1TimeMinutesPart"] == 0
    assert first["m_sector2TimeMSPart"] == 31_000 and first["m_sector2TimeMinutesPart"] == 1
    assert first["m_deltaToCarInFrontMSPart"] == 1000 and first["m_deltaToCarInFrontMinutesPart"] == 0
    assert first["m_deltaToRaceLeaderMSPart"] == 5000 and first["m_deltaToRaceLeaderMinutesPart"] == 0
    assert first["m_lapDistance"] == -50.25 and first["m_totalDistance"] == 3000.25
    assert first["m_safetyCarDelta"] == 1.25
    last = data["lap_data"][21]
    assert last["m_lastLapTimeInMS"] == 0xFFFFFFF0  # unsigned uint32 preserved
    assert last["m_currentLapTimeInMS"] == 0x80000000
    assert last["m_speedTrapFastestLap"] == (21 * 11) % 256
    assert data["m_timeTrialPBCarIdx"] == 17 and data["m_timeTrialRivalCarIdx"] == 255


# --------------------------------------------------------------------------- #
# 4 Participants
# --------------------------------------------------------------------------- #

PARTICIPANT_LAYOUT: Layout = (
    ("m_aiControlled", "B"), ("m_driverId", "B"), ("m_networkId", "B"),
    ("m_teamId", "B"), ("m_myTeam", "B"), ("m_raceNumber", "B"),
    ("m_nationality", "B"), ("m_name", "s", 32), ("m_yourTelemetry", "B"),
    ("m_showOnlineNames", "B"), ("m_techLevel", "H"), ("m_platform", "B"),
    ("m_numColours", "B"),
)
LIVERY_COLOUR_LAYOUT: Layout = (("red", "B"), ("green", "B"), ("blue", "B"))
assert _layout_format(PARTICIPANT_LAYOUT) == "<BBBBBBB32sBBHBB"
assert struct.calcsize(_layout_format(PARTICIPANT_LAYOUT)) == 45
assert struct.calcsize(_layout_format(LIVERY_COLOUR_LAYOUT)) == 3

_CAR_NUMBERS = [1, 44, 16, 63, 4, 81, 22, 23, 14, 2, 11, 18, 55, 10, 27, 31, 20, 30, 43, 87, 6, 12]


def _participant_name_slot(i: int) -> bytes:
    if i == 0:
        return _name_slot(b"Max VERSTAPPEN")
    if i == 1:
        return _name_slot("周冠宇".encode("utf-8"))
    if i == 2:
        return _slot_with_tail(b"BAD\xffUTF8", b"IGNORED_JUNK")
    if i == 21:
        return b"Z" * 32  # exactly 32 bytes, no NUL terminator
    return _name_slot(f"DRIVER {i:02d}".encode("ascii"))


def _build_participants() -> tuple[bytes, dict[str, Any]]:
    parts: list[bytes] = [struct.pack("<B", 20)]
    records: list[dict[str, Any]] = []
    for i in range(22):
        values = {
            "m_aiControlled": i % 2,
            "m_driverId": (i * 3) % 256,
            "m_networkId": (i * 7 + 1) % 256,
            "m_teamId": i % 11,
            "m_myTeam": 1 if i == 5 else 0,
            "m_raceNumber": _CAR_NUMBERS[i],
            "m_nationality": (i * 5) % 200,
            "m_name": _participant_name_slot(i),
            "m_yourTelemetry": i % 2,
            "m_showOnlineNames": (i + 1) % 2,
            "m_techLevel": 1000 + i * 137,
            "m_platform": (1, 3, 4, 6, 255)[i % 5],
            "m_numColours": i % 5,
        }
        raw, expected = _pack_record(PARTICIPANT_LAYOUT, values)
        parts.append(raw)
        colours: list[dict[str, int]] = []
        for k in range(4):
            colour_values = {
                "red": (i * 13 + k * 17 + 1) % 256,
                "green": (i * 7 + k * 29 + 2) % 256,
                "blue": (i * 3 + k * 41 + 3) % 256,
            }
            colour_raw, colour_expected = _pack_record(LIVERY_COLOUR_LAYOUT, colour_values)
            parts.append(colour_raw)
            colours.append(colour_expected)
        expected["m_liveryColours"] = colours
        records.append(expected)
    return b"".join(parts), {"m_numActiveCars": 20, "participants": records}


def test_participants_packet() -> None:
    payload, expected = _build_participants()
    assert len(payload) == 1 + 22 * 57 == 1255 == PACKET_SIZES[4] - HEADER_SIZE
    parsed = _parse_ok(4, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == ["m_numActiveCars", "participants"]
    assert data["m_numActiveCars"] == 20 and len(data["participants"]) == 22
    first = data["participants"][0]
    assert list(first) == [entry[0] for entry in PARTICIPANT_LAYOUT] + ["m_liveryColours"]
    assert first["m_name"] == "Max VERSTAPPEN" and first["m_teamId"] == 0
    assert first["m_myTeam"] == 0 and first["m_raceNumber"] == 1
    assert first["m_techLevel"] == 1000 and first["m_platform"] == 1
    assert data["participants"][1]["m_name"] == "周冠宇"
    assert data["participants"][2]["m_name"] == "BAD\ufffdUTF8"  # stops at NUL, bad UTF-8 replaced
    assert data["participants"][21]["m_name"] == "Z" * 32  # full slot without NUL
    assert data["participants"][5]["m_myTeam"] == 1 and data["participants"][5]["m_teamId"] == 5
    five = data["participants"][5]
    assert five["m_name"] == "DRIVER 05" and five["m_raceNumber"] == 81
    assert five["m_techLevel"] == 1000 + 5 * 137 and five["m_platform"] == 1
    assert data["participants"][4]["m_platform"] == 255
    assert len(first["m_liveryColours"]) == 4
    assert first["m_liveryColours"][0] == {"red": 1, "green": 2, "blue": 3}
    assert first["m_liveryColours"][3] == {"red": 1 + 51, "green": 2 + 87, "blue": 3 + 123}
    assert data["participants"][21]["m_liveryColours"][3] == {
        "red": (21 * 13 + 51 + 1) % 256,
        "green": (21 * 7 + 87 + 2) % 256,
        "blue": (21 * 3 + 123 + 3) % 256,
    }
    for participant in data["participants"]:
        assert len(participant["m_liveryColours"]) == 4
        assert all(set(colour) == {"red", "green", "blue"} for colour in participant["m_liveryColours"])


# --------------------------------------------------------------------------- #
# 5 Car Setups
# --------------------------------------------------------------------------- #

CAR_SETUP_LAYOUT: Layout = (
    ("m_frontWing", "B"), ("m_rearWing", "B"), ("m_onThrottle", "B"), ("m_offThrottle", "B"),
    ("m_frontCamber", "f"), ("m_rearCamber", "f"), ("m_frontToe", "f"), ("m_rearToe", "f"),
    ("m_frontSuspension", "B"), ("m_rearSuspension", "B"), ("m_frontAntiRollBar", "B"),
    ("m_rearAntiRollBar", "B"), ("m_frontSuspensionHeight", "B"), ("m_rearSuspensionHeight", "B"),
    ("m_brakePressure", "B"), ("m_brakeBias", "B"), ("m_engineBraking", "B"),
    ("m_rearLeftTyrePressure", "f"), ("m_rearRightTyrePressure", "f"),
    ("m_frontLeftTyrePressure", "f"), ("m_frontRightTyrePressure", "f"),
    ("m_ballast", "B"), ("m_fuelLoad", "f"),
)
assert _layout_format(CAR_SETUP_LAYOUT) == "<BBBBffff" + "B" * 9 + "ffffBf"
assert struct.calcsize(_layout_format(CAR_SETUP_LAYOUT)) == 50


def _setup_values(i: int) -> dict[str, Any]:
    return {
        "m_frontWing": 1 + i % 40,
        "m_rearWing": 2 + i % 30,
        "m_onThrottle": 50 + i % 10,
        "m_offThrottle": 55 + i % 10,
        "m_frontCamber": -3.5 + i * 0.03125,
        "m_rearCamber": -2.0 + i * 0.03125,
        "m_frontToe": 0.0625 + i * 0.00390625,
        "m_rearToe": 0.125 + i * 0.00390625,
        "m_frontSuspension": 3 + i % 8,
        "m_rearSuspension": 4 + i % 8,
        "m_frontAntiRollBar": 5 + i % 6,
        "m_rearAntiRollBar": 6 + i % 6,
        "m_frontSuspensionHeight": 10 + i % 10,
        "m_rearSuspensionHeight": 12 + i % 10,
        "m_brakePressure": 90 + i % 15,
        "m_brakeBias": 55 + i % 5,
        "m_engineBraking": 60 + i % 20,
        "m_rearLeftTyrePressure": 22.5 + i * 0.03125,
        "m_rearRightTyrePressure": 22.75 + i * 0.03125,
        "m_frontLeftTyrePressure": 23.5 + i * 0.03125,
        "m_frontRightTyrePressure": 23.75 + i * 0.03125,
        "m_ballast": i % 11,
        "m_fuelLoad": 100.5 - i * 2.25,
    }


def _build_car_setups() -> tuple[bytes, dict[str, Any]]:
    parts: list[bytes] = []
    records: list[dict[str, Any]] = []
    for i in range(22):
        raw, expected = _pack_record(CAR_SETUP_LAYOUT, _setup_values(i))
        parts.append(raw)
        records.append(expected)
    parts.append(struct.pack("<f", 3.5))
    return b"".join(parts), {"car_setups": records, "m_nextFrontWingValue": 3.5}


def test_car_setups_packet() -> None:
    payload, expected = _build_car_setups()
    assert len(payload) == 22 * 50 + 4 == 1104 == PACKET_SIZES[5] - HEADER_SIZE
    parsed = _parse_ok(5, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == ["car_setups", "m_nextFrontWingValue"]
    assert len(data["car_setups"]) == 22 and data["m_nextFrontWingValue"] == 3.5
    first = data["car_setups"][0]
    assert list(first) == [entry[0] for entry in CAR_SETUP_LAYOUT]
    assert first["m_frontWing"] == 1 and first["m_rearWing"] == 2
    assert first["m_onThrottle"] == 50 and first["m_offThrottle"] == 55
    assert first["m_frontCamber"] == -3.5 and first["m_rearCamber"] == -2.0
    assert first["m_engineBraking"] == 60 and first["m_ballast"] == 0
    assert first["m_fuelLoad"] == 100.5
    last = data["car_setups"][21]
    assert last["m_engineBraking"] == 61  # 60 + 21 % 20
    assert last["m_rearLeftTyrePressure"] == 22.5 + 21 * 0.03125
    assert last["m_fuelLoad"] == 100.5 - 21 * 2.25
    assert last["m_ballast"] == 10


# --------------------------------------------------------------------------- #
# 6 Car Telemetry
# --------------------------------------------------------------------------- #

CAR_TELEMETRY_LAYOUT: Layout = (
    ("m_speed", "H"), ("m_throttle", "f"), ("m_steer", "f"), ("m_brake", "f"),
    ("m_clutch", "B"), ("m_gear", "b"), ("m_engineRPM", "H"), ("m_drs", "B"),
    ("m_revLightsPercent", "B"), ("m_revLightsBitValue", "H"),
    ("m_brakesTemperature", "H", 4), ("m_tyresSurfaceTemperature", "B", 4),
    ("m_tyresInnerTemperature", "B", 4), ("m_engineTemperature", "H"),
    ("m_tyresPressure", "f", 4), ("m_surfaceType", "B", 4),
)
CAR_TELEMETRY_TAIL_LAYOUT: Layout = (
    ("m_mfdPanelIndex", "B"), ("m_mfdPanelIndexSecondaryPlayer", "B"), ("m_suggestedGear", "b"),
)
assert _layout_format(CAR_TELEMETRY_LAYOUT) == "<HfffBbHBBH4H4B4BH4f4B"
assert struct.calcsize(_layout_format(CAR_TELEMETRY_LAYOUT)) == 60


def _telemetry_values(i: int) -> dict[str, Any]:
    return {
        "m_speed": 280 + i * 3,
        "m_throttle": (0.0, 1.0, 0.25, 0.5, 0.75)[i % 5],
        "m_steer": (0.0, 0.25, -0.25, 0.5, -0.5, 0.75, -0.75, 1.0, -1.0)[i % 9],
        "m_brake": (0.0, 0.125, 0.25, 0.5, 0.75, 1.0)[i % 6],
        "m_clutch": (i * 5) % 101,
        "m_gear": -1 if i == 0 else (0 if i == 1 else (i % 8) + 1),
        "m_engineRPM": 9000 + i * 123,
        "m_drs": i % 2,
        "m_revLightsPercent": (i * 4) % 101,
        "m_revLightsBitValue": (1 << (i % 15)) | 0x4000,
        "m_brakesTemperature": [400 + i * 5 + k for k in range(4)],
        "m_tyresSurfaceTemperature": [80 + i + k for k in range(4)],
        "m_tyresInnerTemperature": [90 + i + k for k in range(4)],
        "m_engineTemperature": 110 + i,
        "m_tyresPressure": [22.5 + i * 0.25 + k * 0.75 for k in range(4)],
        "m_surfaceType": [(i + k) % 12 for k in range(4)],
    }


def _build_car_telemetry() -> tuple[bytes, dict[str, Any]]:
    parts: list[bytes] = []
    records: list[dict[str, Any]] = []
    for i in range(22):
        raw, expected = _pack_record(CAR_TELEMETRY_LAYOUT, _telemetry_values(i))
        parts.append(raw)
        records.append(expected)
    tail_raw, tail_expected = _pack_record(
        CAR_TELEMETRY_TAIL_LAYOUT,
        {"m_mfdPanelIndex": 255, "m_mfdPanelIndexSecondaryPlayer": 3, "m_suggestedGear": -1},
    )
    return b"".join(parts) + tail_raw, {"car_telemetry": records, **tail_expected}


def test_car_telemetry_packet() -> None:
    payload, expected = _build_car_telemetry()
    assert len(payload) == 22 * 60 + 3 == 1323 == PACKET_SIZES[6] - HEADER_SIZE
    parsed = _parse_ok(6, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == [
        "car_telemetry", "m_mfdPanelIndex", "m_mfdPanelIndexSecondaryPlayer", "m_suggestedGear",
    ]
    assert len(data["car_telemetry"]) == 22
    first = data["car_telemetry"][0]
    assert list(first) == [entry[0] for entry in CAR_TELEMETRY_LAYOUT]
    assert first["m_speed"] == 280 and first["m_throttle"] == 0.0 and first["m_steer"] == 0.0
    assert first["m_gear"] == -1 and first["m_clutch"] == 0  # signed reverse gear
    assert first["m_engineRPM"] == 9000
    assert first["m_brakesTemperature"] == [400, 401, 402, 403]
    assert first["m_tyresSurfaceTemperature"] == [80, 81, 82, 83]
    assert first["m_tyresInnerTemperature"] == [90, 91, 92, 93]
    assert first["m_engineTemperature"] == 110
    assert first["m_tyresPressure"] == [22.5, 23.25, 24.0, 24.75]
    assert first["m_surfaceType"] == [0, 1, 2, 3]
    second = data["car_telemetry"][1]
    assert second["m_gear"] == 0 and second["m_throttle"] == 1.0 and second["m_clutch"] == 5
    last = data["car_telemetry"][21]
    assert last["m_speed"] == 343 and last["m_gear"] == 6
    assert last["m_tyresPressure"] == [22.5 + 21 * 0.25 + k * 0.75 for k in range(4)]
    for record in data["car_telemetry"]:
        for array_name in (
            "m_brakesTemperature", "m_tyresSurfaceTemperature", "m_tyresInnerTemperature",
            "m_tyresPressure", "m_surfaceType",
        ):
            assert isinstance(record[array_name], list) and len(record[array_name]) == 4
    assert data["m_mfdPanelIndex"] == 255 and data["m_mfdPanelIndexSecondaryPlayer"] == 3
    assert data["m_suggestedGear"] == -1


# --------------------------------------------------------------------------- #
# 7 Car Status
# --------------------------------------------------------------------------- #

CAR_STATUS_LAYOUT: Layout = (
    ("m_tractionControl", "B"), ("m_antiLockBrakes", "B"), ("m_fuelMix", "B"),
    ("m_frontBrakeBias", "B"), ("m_pitLimiterStatus", "B"),
    ("m_fuelInTank", "f"), ("m_fuelCapacity", "f"), ("m_fuelRemainingLaps", "f"),
    ("m_maxRPM", "H"), ("m_idleRPM", "H"), ("m_maxGears", "B"), ("m_drsAllowed", "B"),
    ("m_drsActivationDistance", "H"), ("m_actualTyreCompound", "B"),
    ("m_visualTyreCompound", "B"), ("m_tyresAgeLaps", "B"), ("m_vehicleFiaFlags", "b"),
    ("m_enginePowerICE", "f"), ("m_enginePowerMGUK", "f"), ("m_ersStoreEnergy", "f"),
    ("m_ersDeployMode", "B"), ("m_ersHarvestedThisLapMGUK", "f"),
    ("m_ersHarvestedThisLapMGUH", "f"), ("m_ersDeployedThisLap", "f"), ("m_networkPaused", "B"),
)
assert _layout_format(CAR_STATUS_LAYOUT) == "<BBBBBfffHHBBHBBBbfffBfffB"
assert struct.calcsize(_layout_format(CAR_STATUS_LAYOUT)) == 55


def _status_values(i: int) -> dict[str, Any]:
    return {
        "m_tractionControl": i % 3,
        "m_antiLockBrakes": i % 2,
        "m_fuelMix": i % 4,
        "m_frontBrakeBias": 55 + i % 5,
        "m_pitLimiterStatus": 1 if i == 7 else 0,
        "m_fuelInTank": 108.5 - i * 2.25,
        "m_fuelCapacity": 110.0,
        "m_fuelRemainingLaps": 30.75 - i * 0.25,
        "m_maxRPM": 15000 + i * 10,
        "m_idleRPM": 4000 + i * 5,
        "m_maxGears": 8,
        "m_drsAllowed": i % 2,
        "m_drsActivationDistance": 500 - i * 10,
        "m_actualTyreCompound": 16 + i % 6,
        "m_visualTyreCompound": 16 + i % 3,
        "m_tyresAgeLaps": i * 2,
        "m_vehicleFiaFlags": -1 if i % 4 == 0 else i % 4,
        "m_enginePowerICE": 500_000.0 + i * 1000.0,
        "m_enginePowerMGUK": 120_000.0 + i * 500.0,
        "m_ersStoreEnergy": 2_500_000.0 - i * 50_000.0,
        "m_ersDeployMode": i % 4,
        "m_ersHarvestedThisLapMGUK": 1000.5 + i * 25.0,
        "m_ersHarvestedThisLapMGUH": 500.25 + i * 10.0,
        "m_ersDeployedThisLap": 1500.75 + i * 30.0,
        "m_networkPaused": 1 if i == 21 else 0,
    }


def _build_car_status() -> tuple[bytes, dict[str, Any]]:
    parts: list[bytes] = []
    records: list[dict[str, Any]] = []
    for i in range(22):
        raw, expected = _pack_record(CAR_STATUS_LAYOUT, _status_values(i))
        parts.append(raw)
        records.append(expected)
    return b"".join(parts), {"car_status": records}


def test_car_status_packet() -> None:
    payload, expected = _build_car_status()
    assert len(payload) == 22 * 55 == 1210 == PACKET_SIZES[7] - HEADER_SIZE
    parsed = _parse_ok(7, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == ["car_status"] and len(data["car_status"]) == 22
    first = data["car_status"][0]
    assert list(first) == [entry[0] for entry in CAR_STATUS_LAYOUT]
    assert first["m_tractionControl"] == 0 and first["m_antiLockBrakes"] == 0
    assert first["m_fuelMix"] == 0 and first["m_frontBrakeBias"] == 55
    assert first["m_pitLimiterStatus"] == 0 and first["m_fuelInTank"] == 108.5
    assert first["m_fuelCapacity"] == 110.0 and first["m_fuelRemainingLaps"] == 30.75
    assert first["m_maxRPM"] == 15000 and first["m_idleRPM"] == 4000
    assert first["m_actualTyreCompound"] == 16 and first["m_visualTyreCompound"] == 16
    assert first["m_vehicleFiaFlags"] == -1  # signed int8
    assert first["m_enginePowerICE"] == 500_000.0 and first["m_enginePowerMGUK"] == 120_000.0
    assert first["m_ersStoreEnergy"] == 2_500_000.0
    assert first["m_ersHarvestedThisLapMGUK"] == 1000.5
    assert first["m_ersHarvestedThisLapMGUH"] == 500.25
    assert first["m_ersDeployedThisLap"] == 1500.75
    seven = data["car_status"][7]
    assert seven["m_pitLimiterStatus"] == 1
    assert seven["m_drsActivationDistance"] == 430 and seven["m_actualTyreCompound"] == 17
    assert seven["m_vehicleFiaFlags"] == 3
    last = data["car_status"][21]
    assert last["m_vehicleFiaFlags"] == 1 and last["m_networkPaused"] == 1
    assert last["m_ersStoreEnergy"] == 1_450_000.0
    assert last["m_ersDeployMode"] == 1 and last["m_tyresAgeLaps"] == 42
    assert last["m_actualTyreCompound"] == 19 and last["m_visualTyreCompound"] == 16


# --------------------------------------------------------------------------- #
# 8 Final Classification
# --------------------------------------------------------------------------- #

FINAL_CLASSIFICATION_LAYOUT: Layout = (
    ("m_position", "B"), ("m_numLaps", "B"), ("m_gridPosition", "B"), ("m_points", "B"),
    ("m_numPitStops", "B"), ("m_resultStatus", "B"), ("m_resultReason", "B"),
    ("m_bestLapTimeInMS", "I"), ("m_totalRaceTime", "d"), ("m_penaltiesTime", "B"),
    ("m_numPenalties", "B"), ("m_numTyreStints", "B"),
    ("m_tyreStintsActual", "B", 8), ("m_tyreStintsVisual", "B", 8),
    ("m_tyreStintsEndLaps", "B", 8),
)
assert _layout_format(FINAL_CLASSIFICATION_LAYOUT) == "<BBBBBBBIdBBB8B8B8B"
assert struct.calcsize(_layout_format(FINAL_CLASSIFICATION_LAYOUT)) == 46

_POINTS = (25, 18, 15, 12, 10, 8, 6, 4, 2, 1)


def _classification_values(i: int) -> dict[str, Any]:
    finished = i < 20
    return {
        "m_position": i + 1,
        "m_numLaps": 57 + i % 3,
        "m_gridPosition": ((i * 3) % 22) + 1,
        "m_points": _POINTS[i] if i < len(_POINTS) else 0,
        "m_numPitStops": i % 4,
        "m_resultStatus": 3 if finished else 7,
        "m_resultReason": 2 if finished else 10,  # 2025 field, e.g. 10 = simulated
        "m_bestLapTimeInMS": 0xFFFFFF00 if i == 21 else 90_500 + i * 111,
        "m_totalRaceTime": 5400.0 + i * 12.345678901,
        "m_penaltiesTime": i % 6,
        "m_numPenalties": i % 3,
        "m_numTyreStints": 1 + i % 8,
        "m_tyreStintsActual": [16 + (i + k) % 6 for k in range(8)],
        "m_tyreStintsVisual": [16 + (i + k) % 3 for k in range(8)],
        "m_tyreStintsEndLaps": [5 + k * 7 + i for k in range(8)],
    }


def _build_final_classification() -> tuple[bytes, dict[str, Any]]:
    parts: list[bytes] = [struct.pack("<B", 20)]
    records: list[dict[str, Any]] = []
    for i in range(22):
        raw, expected = _pack_record(FINAL_CLASSIFICATION_LAYOUT, _classification_values(i))
        parts.append(raw)
        records.append(expected)
    return b"".join(parts), {"m_numCars": 20, "classification": records}


def test_final_classification_packet() -> None:
    payload, expected = _build_final_classification()
    assert len(payload) == 1 + 22 * 46 == 1013 == PACKET_SIZES[8] - HEADER_SIZE
    parsed = _parse_ok(8, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == ["m_numCars", "classification"]
    assert data["m_numCars"] == 20 and len(data["classification"]) == 22
    first = data["classification"][0]
    assert list(first) == [entry[0] for entry in FINAL_CLASSIFICATION_LAYOUT]
    assert first["m_position"] == 1 and first["m_points"] == 25
    assert first["m_resultReason"] == 2 and first["m_resultStatus"] == 3
    assert first["m_bestLapTimeInMS"] == 90_500
    assert first["m_totalRaceTime"] == 5400.0
    assert first["m_tyreStintsActual"] == [16, 17, 18, 19, 20, 21, 16, 17]
    assert first["m_tyreStintsVisual"] == [16, 17, 18, 16, 17, 18, 16, 17]
    assert first["m_tyreStintsEndLaps"] == [5, 12, 19, 26, 33, 40, 47, 54]
    seventh = data["classification"][6]
    assert seventh["m_position"] == 7 and seventh["m_points"] == 6
    assert seventh["m_totalRaceTime"] == 5400.0 + 6 * 12.345678901
    nineteenth = data["classification"][19]
    assert nineteenth["m_position"] == 20 and nineteenth["m_resultStatus"] == 3 and nineteenth["m_resultReason"] == 2
    last = data["classification"][21]
    assert last["m_position"] == 22 and last["m_points"] == 0
    assert last["m_resultStatus"] == 7 and last["m_resultReason"] == 10
    assert last["m_bestLapTimeInMS"] == 0xFFFFFF00  # uint32
    assert last["m_numTyreStints"] == 6
    assert data["classification"][7]["m_numTyreStints"] == 8
    for record in data["classification"]:
        for array_name in ("m_tyreStintsActual", "m_tyreStintsVisual", "m_tyreStintsEndLaps"):
            assert isinstance(record[array_name], list) and len(record[array_name]) == 8


# --------------------------------------------------------------------------- #
# 9 Lobby Info
# --------------------------------------------------------------------------- #

LOBBY_LAYOUT: Layout = (
    ("m_aiControlled", "B"), ("m_teamId", "B"), ("m_nationality", "B"), ("m_platform", "B"),
    ("m_name", "s", 32), ("m_carNumber", "B"), ("m_yourTelemetry", "B"),
    ("m_showOnlineNames", "B"), ("m_techLevel", "H"), ("m_readyStatus", "B"),
)
assert _layout_format(LOBBY_LAYOUT) == "<BBBB32sBBBHB"
assert struct.calcsize(_layout_format(LOBBY_LAYOUT)) == 42


def _lobby_name_slot(i: int) -> bytes:
    if i == 0:
        return _name_slot(b"Lando NORRIS")
    if i == 1:
        return _name_slot("周冠宇".encode("utf-8"))
    if i == 2:
        return _slot_with_tail(b"BAD\xffNAME", b"ONLINE-ID-JUNK")
    if i == 21:
        return b"N" * 32
    return _name_slot(f"PLAYER {i:02d}".encode("ascii"))


def _build_lobby_info() -> tuple[bytes, dict[str, Any]]:
    parts: list[bytes] = [struct.pack("<B", 18)]
    records: list[dict[str, Any]] = []
    for i in range(22):
        values = {
            "m_aiControlled": i % 2,
            "m_teamId": 255 if i == 21 else i % 11,
            "m_nationality": (i * 3) % 200,
            "m_platform": (1, 3, 4, 6, 255)[i % 5],
            "m_name": _lobby_name_slot(i),
            "m_carNumber": _CAR_NUMBERS[i],
            "m_yourTelemetry": i % 2,
            "m_showOnlineNames": (i + 1) % 2,
            "m_techLevel": 300 + i * 111,
            "m_readyStatus": i % 3,
        }
        raw, expected = _pack_record(LOBBY_LAYOUT, values)
        parts.append(raw)
        records.append(expected)
    return b"".join(parts), {"m_numPlayers": 18, "lobby_players": records}


def test_lobby_info_packet() -> None:
    payload, expected = _build_lobby_info()
    assert len(payload) == 1 + 22 * 42 == 925 == PACKET_SIZES[9] - HEADER_SIZE
    parsed = _parse_ok(9, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == ["m_numPlayers", "lobby_players"]
    assert data["m_numPlayers"] == 18 and len(data["lobby_players"]) == 22
    first = data["lobby_players"][0]
    assert list(first) == [entry[0] for entry in LOBBY_LAYOUT]
    assert first["m_name"] == "Lando NORRIS" and first["m_readyStatus"] == 0
    assert first["m_techLevel"] == 300 and first["m_carNumber"] == 1
    assert data["lobby_players"][1]["m_name"] == "周冠宇"
    assert data["lobby_players"][2]["m_name"] == "BAD\ufffdNAME"
    assert data["lobby_players"][21]["m_name"] == "N" * 32
    last = data["lobby_players"][21]
    assert last["m_teamId"] == 255 and last["m_platform"] == 3
    assert last["m_techLevel"] == 300 + 21 * 111 and last["m_readyStatus"] == 0
    assert data["lobby_players"][2]["m_readyStatus"] == 2 and data["lobby_players"][2]["m_aiControlled"] == 0
    assert data["lobby_players"][3]["m_readyStatus"] == 0 and data["lobby_players"][3]["m_showOnlineNames"] == 0


# --------------------------------------------------------------------------- #
# 10 Car Damage
# --------------------------------------------------------------------------- #

CAR_DAMAGE_LAYOUT: Layout = (
    ("m_tyresWear", "f", 4), ("m_tyresDamage", "B", 4), ("m_brakesDamage", "B", 4),
    ("m_tyreBlisters", "B", 4), ("m_frontLeftWingDamage", "B"),
    ("m_frontRightWingDamage", "B"), ("m_rearWingDamage", "B"), ("m_floorDamage", "B"),
    ("m_diffuserDamage", "B"), ("m_sidepodDamage", "B"), ("m_drsFault", "B"),
    ("m_ersFault", "B"), ("m_gearBoxDamage", "B"), ("m_engineDamage", "B"),
    ("m_engineMGUHWear", "B"), ("m_engineESWear", "B"), ("m_engineCEWear", "B"),
    ("m_engineICEWear", "B"), ("m_engineMGUKWear", "B"), ("m_engineTCWear", "B"),
    ("m_engineBlown", "B"), ("m_engineSeized", "B"),
)
assert _layout_format(CAR_DAMAGE_LAYOUT) == "<4f4B4B4B" + "B" * 18
assert struct.calcsize(_layout_format(CAR_DAMAGE_LAYOUT)) == 46


def _damage_values(i: int) -> dict[str, Any]:
    return {
        "m_tyresWear": [10.0 + i * 0.5, 20.25 + i * 0.5, 30.5 + i * 0.25, 40.75 + i * 0.25],
        "m_tyresDamage": [(i * 3 + k) % 101 for k in range(4)],
        "m_brakesDamage": [(i * 5 + k) % 101 for k in range(4)],
        "m_tyreBlisters": [(i * 7 + k) % 101 for k in range(4)],
        "m_frontLeftWingDamage": (i * 7) % 101,
        "m_frontRightWingDamage": (i * 11) % 101,
        "m_rearWingDamage": (i * 13) % 101,
        "m_floorDamage": (i * 17) % 101,
        "m_diffuserDamage": (i * 19) % 101,
        "m_sidepodDamage": (i * 23) % 101,
        "m_drsFault": i % 2,
        "m_ersFault": (i + 1) % 2,
        "m_gearBoxDamage": (i * 5) % 101,
        "m_engineDamage": (i * 9) % 101,
        "m_engineMGUHWear": (i * 2) % 101,
        "m_engineESWear": (i * 3) % 101,
        "m_engineCEWear": (i * 4) % 101,
        "m_engineICEWear": (i * 6) % 101,
        "m_engineMGUKWear": (i * 8) % 101,
        "m_engineTCWear": (i * 10) % 101,
        "m_engineBlown": 1 if i == 13 else 0,
        "m_engineSeized": 1 if i == 14 else 0,
    }


def _build_car_damage() -> tuple[bytes, dict[str, Any]]:
    parts: list[bytes] = []
    records: list[dict[str, Any]] = []
    for i in range(22):
        raw, expected = _pack_record(CAR_DAMAGE_LAYOUT, _damage_values(i))
        parts.append(raw)
        records.append(expected)
    return b"".join(parts), {"car_damage": records}


def test_car_damage_packet() -> None:
    payload, expected = _build_car_damage()
    assert len(payload) == 22 * 46 == 1012 == PACKET_SIZES[10] - HEADER_SIZE
    parsed = _parse_ok(10, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == ["car_damage"] and len(data["car_damage"]) == 22
    first = data["car_damage"][0]
    assert list(first) == [entry[0] for entry in CAR_DAMAGE_LAYOUT]
    assert first["m_tyresWear"] == [10.0, 20.25, 30.5, 40.75]
    assert first["m_tyresDamage"] == [0, 1, 2, 3]
    assert first["m_brakesDamage"] == [0, 1, 2, 3]
    assert first["m_tyreBlisters"] == [0, 1, 2, 3]
    assert first["m_engineMGUHWear"] == 0 and first["m_engineTCWear"] == 0
    middle = data["car_damage"][13]
    assert middle["m_engineBlown"] == 1 and middle["m_engineSeized"] == 0
    assert middle["m_drsFault"] == 1 and middle["m_ersFault"] == 0
    assert middle["m_engineMGUKWear"] == (13 * 8) % 101
    assert data["car_damage"][12]["m_engineBlown"] == 0
    assert data["car_damage"][14]["m_engineSeized"] == 1 and data["car_damage"][14]["m_ersFault"] == 1
    for record in data["car_damage"]:
        for array_name in ("m_tyresWear", "m_tyresDamage", "m_brakesDamage", "m_tyreBlisters"):
            assert isinstance(record[array_name], list) and len(record[array_name]) == 4


# --------------------------------------------------------------------------- #
# 11 Session History
# --------------------------------------------------------------------------- #

HISTORY_PREFIX_LAYOUT: Layout = (
    ("m_carIdx", "B"), ("m_numLaps", "B"), ("m_numTyreStints", "B"),
    ("m_bestLapTimeLapNum", "B"), ("m_bestSector1LapNum", "B"),
    ("m_bestSector2LapNum", "B"), ("m_bestSector3LapNum", "B"),
)
LAP_HISTORY_LAYOUT: Layout = (
    ("m_lapTimeInMS", "I"), ("m_sector1TimeInMS", "H"), ("m_sector1TimeMinutes", "B"),
    ("m_sector2TimeInMS", "H"), ("m_sector2TimeMinutes", "B"),
    ("m_sector3TimeInMS", "H"), ("m_sector3TimeMinutes", "B"), ("m_lapValidBitFlags", "B"),
)
TYRE_STINT_HISTORY_LAYOUT: Layout = (
    ("m_endLap", "B"), ("m_tyreActualCompound", "B"), ("m_tyreVisualCompound", "B"),
)
assert _layout_format(HISTORY_PREFIX_LAYOUT) == "<BBBBBBB"
assert _layout_format(LAP_HISTORY_LAYOUT) == "<IHBHBHBB"
assert _layout_format(TYRE_STINT_HISTORY_LAYOUT) == "<BBB"
assert struct.calcsize(_layout_format(LAP_HISTORY_LAYOUT)) == 14
assert struct.calcsize(_layout_format(TYRE_STINT_HISTORY_LAYOUT)) == 3


def _lap_history_values(i: int) -> dict[str, Any]:
    return {
        "m_lapTimeInMS": 0 if i == 0 else (0xFFFFFF00 if i == 99 else 90_000 + i * 123),
        "m_sector1TimeInMS": 28_000 + i * 7,
        "m_sector1TimeMinutes": i % 2,
        "m_sector2TimeInMS": 30_000 + i * 11,
        "m_sector2TimeMinutes": (i + 1) % 2,
        "m_sector3TimeInMS": 25_000 + i * 13,
        "m_sector3TimeMinutes": (i * 2) % 3,
        "m_lapValidBitFlags": (i * 5 + 1) & 0xFF,
    }


def _stint_values(k: int) -> dict[str, Any]:
    return {
        "m_endLap": 255 if k == 7 else 10 + k * 7,
        "m_tyreActualCompound": (16, 18, 16, 7, 8, 16, 17, 255)[k],
        "m_tyreVisualCompound": (16, 17, 16, 7, 8, 16, 17, 255)[k],
    }


def _build_session_history() -> tuple[bytes, dict[str, Any]]:
    prefix_raw, prefix_expected = _pack_record(
        HISTORY_PREFIX_LAYOUT,
        {
            "m_carIdx": 17, "m_numLaps": 100, "m_numTyreStints": 8,
            "m_bestLapTimeLapNum": 57, "m_bestSector1LapNum": 12,
            "m_bestSector2LapNum": 34, "m_bestSector3LapNum": 56,
        },
    )
    parts = [prefix_raw]
    laps: list[dict[str, Any]] = []
    for i in range(100):
        raw, expected = _pack_record(LAP_HISTORY_LAYOUT, _lap_history_values(i))
        parts.append(raw)
        laps.append(expected)
    stints: list[dict[str, Any]] = []
    for k in range(8):
        raw, expected = _pack_record(TYRE_STINT_HISTORY_LAYOUT, _stint_values(k))
        parts.append(raw)
        stints.append(expected)
    expected_data = {**prefix_expected, "lap_times": laps, "tyre_stints": stints}
    return b"".join(parts), expected_data


def test_session_history_packet() -> None:
    payload, expected = _build_session_history()
    assert len(payload) == 7 + 100 * 14 + 8 * 3 == 1431 == PACKET_SIZES[11] - HEADER_SIZE
    parsed = _parse_ok(11, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == [
        "m_carIdx", "m_numLaps", "m_numTyreStints", "m_bestLapTimeLapNum",
        "m_bestSector1LapNum", "m_bestSector2LapNum", "m_bestSector3LapNum",
        "lap_times", "tyre_stints",
    ]
    assert data["m_carIdx"] == 17 and data["m_numLaps"] == 100 and data["m_numTyreStints"] == 8
    assert data["m_bestLapTimeLapNum"] == 57 and data["m_bestSector1LapNum"] == 12
    assert data["m_bestSector2LapNum"] == 34 and data["m_bestSector3LapNum"] == 56
    assert len(data["lap_times"]) == 100 and len(data["tyre_stints"]) == 8
    first_lap = data["lap_times"][0]
    assert list(first_lap) == [entry[0] for entry in LAP_HISTORY_LAYOUT]
    assert first_lap["m_lapTimeInMS"] == 0 and first_lap["m_lapValidBitFlags"] == 1
    lap57 = data["lap_times"][57]
    assert lap57 == {
        "m_lapTimeInMS": 90_000 + 57 * 123,
        "m_sector1TimeInMS": 28_000 + 57 * 7,
        "m_sector1TimeMinutes": 1,
        "m_sector2TimeInMS": 30_000 + 57 * 11,
        "m_sector2TimeMinutes": 0,
        "m_sector3TimeInMS": 25_000 + 57 * 13,
        "m_sector3TimeMinutes": 0,
        "m_lapValidBitFlags": (57 * 5 + 1) & 0xFF,
    }
    lap99 = data["lap_times"][99]
    assert lap99["m_lapTimeInMS"] == 0xFFFFFF00  # uint32
    assert lap99["m_sector1TimeInMS"] == 28_000 + 99 * 7
    assert lap99["m_sector3TimeMinutes"] == (99 * 2) % 3
    stints = data["tyre_stints"]
    assert list(stints[0]) == ["m_endLap", "m_tyreActualCompound", "m_tyreVisualCompound"]
    assert stints[0] == {"m_endLap": 10, "m_tyreActualCompound": 16, "m_tyreVisualCompound": 16}
    assert stints[3] == {"m_endLap": 31, "m_tyreActualCompound": 7, "m_tyreVisualCompound": 7}
    assert stints[7] == {"m_endLap": 255, "m_tyreActualCompound": 255, "m_tyreVisualCompound": 255}


# --------------------------------------------------------------------------- #
# 12 Tyre Sets
# --------------------------------------------------------------------------- #

TYRE_SET_LAYOUT: Layout = (
    ("m_actualTyreCompound", "B"), ("m_visualTyreCompound", "B"), ("m_wear", "B"),
    ("m_available", "B"), ("m_recommendedSession", "B"), ("m_lifeSpan", "B"),
    ("m_usableLife", "B"), ("m_lapDeltaTime", "h"), ("m_fitted", "B"),
)
assert _layout_format(TYRE_SET_LAYOUT) == "<BBBBBBBhB"
assert struct.calcsize(_layout_format(TYRE_SET_LAYOUT)) == 10


def _tyre_set_values(k: int) -> dict[str, Any]:
    if k == 0:
        delta = -32768
    elif k == 1:
        delta = 32767
    elif k == 2:
        delta = -1
    else:
        delta = -1500 + k * 100
    return {
        "m_actualTyreCompound": (16, 17, 18, 19, 20, 21, 7, 8)[k % 8],
        "m_visualTyreCompound": (16, 17, 18, 7, 8)[k % 5],
        "m_wear": (k * 5) % 101,
        "m_available": 1 if k % 3 else 0,
        "m_recommendedSession": (k % 18) + 1,
        "m_lifeSpan": 25 - k,
        "m_usableLife": 30 - k,
        "m_lapDeltaTime": delta,
        "m_fitted": 1 if k == 19 else 0,
    }


def _build_tyre_sets() -> tuple[bytes, dict[str, Any]]:
    parts: list[bytes] = [struct.pack("<BB", 14, 19)]
    sets: list[dict[str, Any]] = []
    for k in range(20):
        raw, expected = _pack_record(TYRE_SET_LAYOUT, _tyre_set_values(k))
        parts.append(raw)
        sets.append(expected)
    return b"".join(parts), {"m_carIdx": 14, "m_fittedIdx": 19, "tyre_sets": sets}


def test_tyre_sets_packet() -> None:
    payload, expected = _build_tyre_sets()
    assert len(payload) == 2 + 20 * 10 == 202 == PACKET_SIZES[12] - HEADER_SIZE
    parsed = _parse_ok(12, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == ["m_carIdx", "m_fittedIdx", "tyre_sets"]
    assert data["m_carIdx"] == 14 and data["m_fittedIdx"] == 19
    assert len(data["tyre_sets"]) == 20
    first = data["tyre_sets"][0]
    assert list(first) == [entry[0] for entry in TYRE_SET_LAYOUT]
    assert first == {
        "m_actualTyreCompound": 16, "m_visualTyreCompound": 16, "m_wear": 0,
        "m_available": 0, "m_recommendedSession": 1, "m_lifeSpan": 25,
        "m_usableLife": 30, "m_lapDeltaTime": -32768, "m_fitted": 0,
    }
    assert data["tyre_sets"][1]["m_lapDeltaTime"] == 32767
    assert data["tyre_sets"][2]["m_lapDeltaTime"] == -1
    assert data["tyre_sets"][3]["m_actualTyreCompound"] == 19
    assert data["tyre_sets"][3]["m_lapDeltaTime"] == -1200
    assert data["tyre_sets"][19]["m_actualTyreCompound"] == 19 and data["tyre_sets"][19]["m_visualTyreCompound"] == 8
    assert data["tyre_sets"][19]["m_wear"] == (19 * 5) % 101 and data["tyre_sets"][19]["m_lapDeltaTime"] == 400
    assert data["tyre_sets"][19]["m_fitted"] == 1 and data["tyre_sets"][19]["m_lifeSpan"] == 6
    assert data["tyre_sets"][19]["m_usableLife"] == 11 and data["tyre_sets"][19]["m_available"] == 1
    assert all(type(record["m_lapDeltaTime"]) is int for record in data["tyre_sets"])


# --------------------------------------------------------------------------- #
# 13 Motion Ex
# --------------------------------------------------------------------------- #

MOTION_EX_LAYOUT: Layout = (
    ("m_suspensionPosition", "f", 4), ("m_suspensionVelocity", "f", 4),
    ("m_suspensionAcceleration", "f", 4), ("m_wheelSpeed", "f", 4),
    ("m_wheelSlipRatio", "f", 4), ("m_wheelSlipAngle", "f", 4),
    ("m_wheelLatForce", "f", 4), ("m_wheelLongForce", "f", 4),
    ("m_heightOfCOGAboveGround", "f"), ("m_localVelocityX", "f"),
    ("m_localVelocityY", "f"), ("m_localVelocityZ", "f"),
    ("m_angularVelocityX", "f"), ("m_angularVelocityY", "f"), ("m_angularVelocityZ", "f"),
    ("m_angularAccelerationX", "f"), ("m_angularAccelerationY", "f"),
    ("m_angularAccelerationZ", "f"), ("m_frontWheelsAngle", "f"),
    ("m_wheelVertForce", "f", 4), ("m_frontAeroHeight", "f"), ("m_rearAeroHeight", "f"),
    ("m_frontRollAngle", "f"), ("m_rearRollAngle", "f"), ("m_chassisYaw", "f"),
    ("m_chassisPitch", "f"), ("m_wheelCamber", "f", 4), ("m_wheelCamberGain", "f", 4),
)
assert struct.calcsize(_layout_format(MOTION_EX_LAYOUT)) == 61 * 4 == 244
assert _layout_format(MOTION_EX_LAYOUT) == "<" + "4f" * 8 + "f" * 11 + "4f" + "f" * 6 + "4f" + "4f"


def _build_motion_ex() -> tuple[bytes, dict[str, Any]]:
    values: dict[str, Any] = {}
    counter = 0
    for entry in MOTION_EX_LAYOUT:
        name, code = entry[0], entry[1]
        count = entry[2] if len(entry) > 2 else 1
        if count == 1:
            values[name] = (counter - 30) * 0.125
            counter += 1
        else:
            values[name] = [(counter + k - 30) * 0.125 for k in range(count)]
            counter += count
    assert counter == 61
    raw, expected = _pack_record(MOTION_EX_LAYOUT, values)
    return raw, expected


def test_motion_ex_packet() -> None:
    payload, expected = _build_motion_ex()
    assert len(payload) == 244 == PACKET_SIZES[13] - HEADER_SIZE
    parsed = _parse_ok(13, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == [entry[0] for entry in MOTION_EX_LAYOUT]
    assert len(data) == 28
    assert data["m_suspensionPosition"] == [-3.75, -3.625, -3.5, -3.375]
    assert data["m_wheelLongForce"] == [-0.25, -0.125, 0.0, 0.125]
    assert data["m_heightOfCOGAboveGround"] == 0.25
    assert data["m_localVelocityX"] == 0.375 and data["m_localVelocityY"] == 0.5
    assert data["m_localVelocityZ"] == 0.625 and data["m_angularVelocityX"] == 0.75
    assert data["m_angularVelocityY"] == 0.875 and data["m_angularVelocityZ"] == 1.0
    assert data["m_angularAccelerationX"] == 1.125 and data["m_angularAccelerationY"] == 1.25
    assert data["m_angularAccelerationZ"] == 1.375 and data["m_frontWheelsAngle"] == 1.5
    assert data["m_wheelVertForce"] == [1.625, 1.75, 1.875, 2.0]
    assert data["m_frontAeroHeight"] == 2.125 and data["m_rearAeroHeight"] == 2.25
    assert data["m_frontRollAngle"] == 2.375 and data["m_rearRollAngle"] == 2.5
    assert data["m_chassisYaw"] == 2.625 and data["m_chassisPitch"] == 2.75
    assert data["m_wheelCamber"] == [2.875, 3.0, 3.125, 3.25]
    assert data["m_wheelCamberGain"] == [3.375, 3.5, 3.625, 3.75]
    array_fields = [
        entry[0] for entry in MOTION_EX_LAYOUT if len(entry) > 2
    ]
    for name in array_fields:
        assert isinstance(data[name], list) and len(data[name]) == 4
    non_array_fields = [entry[0] for entry in MOTION_EX_LAYOUT if len(entry) == 2]
    assert len(non_array_fields) == 17
    for name in non_array_fields:
        assert type(data[name]) is float


# --------------------------------------------------------------------------- #
# 14 Time Trial
# --------------------------------------------------------------------------- #

TIME_TRIAL_LAYOUT: Layout = (
    ("m_carIdx", "B"), ("m_teamId", "B"), ("m_lapTimeInMS", "I"),
    ("m_sector1TimeInMS", "I"), ("m_sector2TimeInMS", "I"), ("m_sector3TimeInMS", "I"),
    ("m_tractionControl", "B"), ("m_gearboxAssist", "B"), ("m_antiLockBrakes", "B"),
    ("m_equalCarPerformance", "B"), ("m_customSetup", "B"), ("m_valid", "B"),
)
assert _layout_format(TIME_TRIAL_LAYOUT) == "<BBIIIIBBBBBB"
assert struct.calcsize(_layout_format(TIME_TRIAL_LAYOUT)) == 24

_TIME_TRIAL_RECORDS: tuple[dict[str, Any], ...] = (
    {
        "m_carIdx": 0, "m_teamId": 2, "m_lapTimeInMS": 90_500,
        "m_sector1TimeInMS": 28_900, "m_sector2TimeInMS": 31_200, "m_sector3TimeInMS": 30_400,
        "m_tractionControl": 0, "m_gearboxAssist": 1, "m_antiLockBrakes": 0,
        "m_equalCarPerformance": 0, "m_customSetup": 1, "m_valid": 1,
    },
    {
        "m_carIdx": 0, "m_teamId": 2, "m_lapTimeInMS": 90_123,
        "m_sector1TimeInMS": 28_800, "m_sector2TimeInMS": 31_100, "m_sector3TimeInMS": 30_223,
        "m_tractionControl": 1, "m_gearboxAssist": 2, "m_antiLockBrakes": 1,
        "m_equalCarPerformance": 1, "m_customSetup": 0, "m_valid": 1,
    },
    {
        "m_carIdx": 7, "m_teamId": 9, "m_lapTimeInMS": 0xFFFFFFF0,
        "m_sector1TimeInMS": 0x80000001, "m_sector2TimeInMS": 31_000, "m_sector3TimeInMS": 30_000,
        "m_tractionControl": 2, "m_gearboxAssist": 3, "m_antiLockBrakes": 1,
        "m_equalCarPerformance": 1, "m_customSetup": 1, "m_valid": 0,
    },
)


def _build_time_trial() -> tuple[bytes, dict[str, Any]]:
    parts: list[bytes] = []
    records: list[dict[str, Any]] = []
    for values in _TIME_TRIAL_RECORDS:
        raw, expected = _pack_record(TIME_TRIAL_LAYOUT, values)
        parts.append(raw)
        records.append(expected)
    return b"".join(parts), {"time_trial": records}


def test_time_trial_packet() -> None:
    payload, expected = _build_time_trial()
    assert len(payload) == 3 * 24 == 72 == PACKET_SIZES[14] - HEADER_SIZE
    parsed = _parse_ok(14, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == ["time_trial"] and len(data["time_trial"]) == 3
    player_best, personal_best, rival = data["time_trial"]
    assert list(player_best) == [entry[0] for entry in TIME_TRIAL_LAYOUT]
    # Wire order: player session best, personal best, rival.
    assert player_best["m_lapTimeInMS"] == 90_500 and player_best["m_customSetup"] == 1
    assert personal_best["m_lapTimeInMS"] == 90_123 and personal_best["m_gearboxAssist"] == 2
    assert personal_best["m_equalCarPerformance"] == 1 and personal_best["m_customSetup"] == 0
    assert rival["m_carIdx"] == 7 and rival["m_teamId"] == 9
    assert rival["m_lapTimeInMS"] == 0xFFFFFFF0 and rival["m_sector1TimeInMS"] == 0x80000001
    assert rival["m_valid"] == 0 and rival["m_antiLockBrakes"] == 1


# --------------------------------------------------------------------------- #
# 15 Lap Positions
# --------------------------------------------------------------------------- #


def _build_lap_positions() -> tuple[bytes, dict[str, Any]]:
    rows: list[list[int]] = []
    flat: list[int] = []
    for r in range(50):
        row: list[int] = []
        for c in range(22):
            value = (r * 31 + c * 7 + 3) % 256
            if r == 0 and c == 0:
                value = 0  # no record
            if r == 49 and c == 21:
                value = 255
            row.append(value)
            flat.append(value)
        rows.append(row)
    raw = struct.pack("<BB", 17, 50) + bytes(flat)
    return raw, {"m_numLaps": 17, "m_lapStart": 50, "m_positionForVehicleIdx": rows}


def test_lap_positions_packet() -> None:
    payload, expected = _build_lap_positions()
    assert len(payload) == 2 + 1100 == 1102 == PACKET_SIZES[15] - HEADER_SIZE
    parsed = _parse_ok(15, payload)
    data = parsed["data"]
    assert data == expected
    assert list(data) == ["m_numLaps", "m_lapStart", "m_positionForVehicleIdx"]
    assert data["m_numLaps"] == 17 and data["m_lapStart"] == 50
    grid = data["m_positionForVehicleIdx"]
    assert isinstance(grid, list) and len(grid) == 50
    assert all(isinstance(row, list) and len(row) == 22 for row in grid)
    assert grid[0][0] == 0 and grid[0][1] == 10
    assert grid[0][21] == (21 * 7 + 3) % 256
    assert grid[49][21] == 255 and grid[49][20] == (49 * 31 + 20 * 7 + 3) % 256
    # Rows beyond m_numLaps are still returned raw (full-capacity [50][22]).
    assert grid[17][0] == (17 * 31 + 3) % 256 and grid[37][5] == (37 * 31 + 5 * 7 + 3) % 256


# --------------------------------------------------------------------------- #
# 3 Event packets
# --------------------------------------------------------------------------- #

_EVENT_PADDING = bytes((0xA0 + i) & 0xFF for i in range(12))


def _event_datagram(code: bytes, detail: bytes = b"") -> bytes:
    assert len(code) == 4 and len(detail) <= 12
    # Non-zero padding after short branches proves the union tail is ignored.
    return make_header(3) + code + detail + _EVENT_PADDING[: 12 - len(detail)]


def _event_cases() -> list[tuple[bytes, str, bytes, dict[str, Any]]]:
    """(code, workbook name, packed detail, expected details dict) for all 21 events."""
    return [
        (b"SSTA", "Session Started", b"", {}),
        (b"SEND", "Session Ended", b"", {}),
        (b"FTLP", "Fastest Lap", struct.pack("<Bf", 7, 78.5), {"vehicleIdx": 7, "lapTime": 78.5}),
        (b"RTMT", "Retirement", struct.pack("<BB", 3, 10), {"vehicleIdx": 3, "reason": 10}),
        (b"DRSE", "DRS Enabled", b"", {}),
        (b"DRSD", "DRS Disabled", struct.pack("<B", 3), {"reason": 3}),
        (b"TMPT", "Team Mate In Pits", struct.pack("<B", 11), {"vehicleIdx": 11}),
        (b"CHQF", "Chequered Flag", b"", {}),
        (b"RCWN", "Race Winner", struct.pack("<B", 9), {"vehicleIdx": 9}),
        (
            b"PENA", "Penalty Issued", struct.pack("<7B", 3, 24, 5, 8, 10, 27, 2),
            {
                "penaltyType": 3, "infringementType": 24, "vehicleIdx": 5,
                "otherVehicleIdx": 8, "time": 10, "lapNum": 27, "placesGained": 2,
            },
        ),
        (
            b"SPTP", "Speed Trap Triggered", struct.pack("<BfBBBf", 4, 331.5, 0, 1, 11, 338.25),
            {
                "vehicleIdx": 4, "speed": 331.5, "isOverallFastestInSession": 0,
                "isDriverFastestInSession": 1, "fastestVehicleIdxInSession": 11,
                "fastestSpeedInSession": 338.25,
            },
        ),
        (b"STLG", "Start Lights", struct.pack("<B", 5), {"numLights": 5}),
        (b"LGOT", "Lights Out", b"", {}),
        (b"DTSV", "Drive Through Penalty Served", struct.pack("<B", 2), {"vehicleIdx": 2}),
        (b"SGSV", "Stop-Go Penalty Served", struct.pack("<Bf", 6, 5.5), {"vehicleIdx": 6, "stopTime": 5.5}),
        (
            b"FLBK", "Flashback", struct.pack("<If", 0xDEADBEEF, 12.75),
            {"flashbackFrameIdentifier": 0xDEADBEEF, "flashbackSessionTime": 12.75},
        ),
        (b"BUTN", "Button Status", struct.pack("<I", 0xA5A5F00F), {"buttonStatus": 0xA5A5F00F}),
        (b"RDFL", "Red Flag", b"", {}),
        (
            b"OVTK", "Overtake", struct.pack("<BB", 14, 15),
            {"overtakingVehicleIdx": 14, "beingOvertakenVehicleIdx": 15},
        ),
        (
            b"SCAR", "Safety Car", struct.pack("<BB", 2, 3),
            {"safetyCarType": 2, "eventType": 3},
        ),
        (b"COLL", "Collision", struct.pack("<BB", 1, 2), {"vehicle1Idx": 1, "vehicle2Idx": 2}),
    ]


def test_all_21_event_packets() -> None:
    cases = _event_cases()
    assert len(cases) == 21 and len({case[0] for case in cases}) == 21
    assert [case[0].decode("ascii") for case in cases] == list(EVENT_NAMES)
    assert {case[0].decode("ascii"): case[1] for case in cases} == dict(EVENT_NAMES)
    assert sum(1 for case in cases if case[3] == {}) == 6
    assert sum(1 for case in cases if case[3] != {}) == 15

    for code, name, detail, expected_details in cases:
        datagram = _event_datagram(code, detail)
        assert len(datagram) == 45
        parsed = parse_packet(datagram)
        assert parsed is not None, code
        assert parsed["packet_id"] == 3 and parsed["packet_name"] == "Event"
        data = parsed["data"]
        expected = {"event_code": code.decode("ascii"), "event_name": name, "details": expected_details}
        assert data == expected, (code, data)
        assert "raw" not in data and "raw_event_code" not in data
        assert isinstance(data["details"], dict)
        # The specific packed field offsets agreed with the workbook/EA layout.
        if code == b"SPTP":
            assert detail == struct.pack("<BfBBBf", 4, 331.5, 0, 1, 11, 338.25)
            assert data["details"]["isOverallFastestInSession"] == 0
            assert data["details"]["isDriverFastestInSession"] == 1
            assert data["details"]["fastestVehicleIdxInSession"] == 11


def test_event_unknown_code_retains_raw() -> None:
    raw_detail = bytes(range(0x10, 0x1C))
    assert len(raw_detail) == 12
    datagram = make_header(3) + b"ZZZZ" + raw_detail
    parsed = parse_packet(datagram)
    assert parsed is not None
    data = parsed["data"]
    assert data == {
        "event_code": "ZZZZ",
        "event_name": "Unknown",
        "details": {},
        "raw": raw_detail.hex(),
        "raw_event_code": b"ZZZZ".hex(),
    }
    assert data["raw"] == "101112131415161718191a1b"  # 12-byte union as lowercase hex
    assert data["raw_event_code"] == "5a5a5a5a"
    json_ready = json.dumps(parsed)
    assert "ZZZZ" in json_ready

    # Even a non-ASCII code must not crash; raw bytes stay recoverable.
    weird = b"\xffAB\x00"
    parsed = parse_packet(make_header(3) + weird + raw_detail)
    assert parsed is not None
    assert parsed["data"]["event_code"] == "\ufffdAB\x00"
    assert parsed["data"]["event_name"] == "Unknown"
    assert parsed["data"]["raw"] == raw_detail.hex()
    assert parsed["data"]["raw_event_code"] == "ff414200"

    # Lowercase is not a known code: the protocol codes are exact uppercase ASCII.
    parsed = parse_packet(make_header(3) + b"ssta" + bytes(12))
    assert parsed is not None and parsed["data"]["event_name"] == "Unknown"


# --------------------------------------------------------------------------- #
# Validation, error contract, input types and result isolation
# --------------------------------------------------------------------------- #


def _all_valid_datagrams() -> dict[int, bytes]:
    builders = {
        0: _build_motion,
        1: _build_session,
        2: _build_lap_data,
        4: _build_participants,
        5: _build_car_setups,
        6: _build_car_telemetry,
        7: _build_car_status,
        8: _build_final_classification,
        9: _build_lobby_info,
        10: _build_car_damage,
        11: _build_session_history,
        12: _build_tyre_sets,
        13: _build_motion_ex,
        14: _build_time_trial,
        15: _build_lap_positions,
    }
    result: dict[int, bytes] = {}
    for packet_id, builder in builders.items():
        payload, _expected = builder()
        result[packet_id] = make_header(packet_id) + payload
    result[3] = _event_datagram(b"PENA", struct.pack("<7B", 1, 2, 3, 4, 5, 6, 7))
    return result


def test_invalid_inputs_return_none_by_default() -> None:
    assert parse_packet(b"") is None
    assert parse_packet(b"\x00" * 28) is None
    assert parse_packet(make_header(0)) is None  # header only, Motion must be 1349 B
    assert parse_packet(make_header(3) + b"SSTA" + bytes(12)) is not None  # sanity
    assert parse_packet(None) is None  # type: ignore[arg-type]
    assert parse_packet("SSTA") is None  # type: ignore[arg-type]
    assert parse_packet(12345) is None  # type: ignore[arg-type]
    assert parse_packet([0, 1, 2]) is None  # type: ignore[arg-type]
    non_contiguous = memoryview(bytearray(100))[::2]  # length 50, not C-contiguous
    assert parse_packet(non_contiguous) is None


def test_every_packet_rejected_when_truncated_oversized_or_wrong_format() -> None:
    valid = _all_valid_datagrams()
    assert set(valid) == set(range(16))
    for packet_id, datagram in valid.items():
        expected_size = WORKBOOK_SIZES[packet_id]
        assert len(datagram) == expected_size == PACKET_SIZES[packet_id]
        parsed = parse_packet(datagram)
        assert isinstance(parsed, dict) and parsed["packet_id"] == packet_id

        # Truncated and oversized datagrams are both invalid.
        bad_lengths = {
            datagram[:-1],
            datagram + b"\x00",
            datagram[: HEADER_SIZE - 1],
            datagram[:HEADER_SIZE],
            datagram[: len(datagram) // 2],
        }
        for bad in bad_lengths:
            assert parse_packet(bad) is None, (packet_id, len(bad))
            error = _expect_raises(TelemetryParseError, parse_packet, bad, strict=True)
            assert isinstance(error, ValueError)
            assert str(error)  # carries a concrete reason

        # Format other than 2025 is rejected even when the byte length matches.
        wrong_format = struct.pack("<H", 2024) + datagram[2:]
        assert parse_packet(wrong_format) is None
        error = _expect_raises(TelemetryParseError, parse_packet, wrong_format, strict=True)
        assert "format" in str(error).lower()

        # Packet IDs outside 0..15 are rejected.
        bad_id_bytes = datagram[:6] + bytes([16]) + datagram[7:]  # m_packetId is byte offset 6
        assert bad_id_bytes[6] == 16
        assert parse_packet(bad_id_bytes) is None
        error = _expect_raises(TelemetryParseError, parse_packet, bad_id_bytes, strict=True)
        assert "packet id" in str(error).lower()

    # Explicit error contract checks.
    assert parse_packet(b"", strict=False) is None
    error = _expect_raises(TelemetryParseError, parse_packet, b"\x00" * 10, strict=True)
    assert "header" in str(error).lower()
    error = _expect_raises(TelemetryParseError, parse_packet, "not bytes", strict=True)  # type: ignore[arg-type]
    assert "bytes-like" in str(error).lower()
    error = _expect_raises(TelemetryParseError, parse_packet, valid[0][:-1], strict=True)
    assert "1349" in str(error) and "1348" in str(error)
    error = _expect_raises(TelemetryParseError, parse_packet, valid[3] + b"x", strict=True)
    assert "Event" in str(error) and "45" in str(error)
    assert issubclass(TelemetryParseError, ValueError)


def test_accepts_bytes_bytearray_memoryview_and_isolates_results() -> None:
    payload, expected_motion = _build_motion()
    motion_datagram = make_header(0) + payload
    baseline = parse_packet(motion_datagram)
    assert baseline is not None and baseline["data"] == expected_motion

    # bytearray input: accepted, not mutated, and results do not alias it.
    bytearray_copy = bytearray(motion_datagram)
    snapshot = bytes(bytearray_copy)
    from_bytearray = parse_packet(bytearray_copy)
    assert from_bytearray == baseline
    assert bytes(bytearray_copy) == snapshot
    bytearray_copy[0] ^= 0xFF
    assert from_bytearray == baseline  # still intact after mutating the input

    # memoryview input (read-only bytes and writable bytearray backing store).
    assert parse_packet(memoryview(motion_datagram)) == baseline
    assert parse_packet(memoryview(bytearray(motion_datagram))) == baseline
    # Two parses of the same datagram are independent deep structures.
    first = parse_packet(motion_datagram)
    second = parse_packet(motion_datagram)
    assert first is not None and second is not None and first is not second
    assert first == second == baseline
    first["header"]["m_sessionTime"] = -1.0
    first["data"]["car_motion"][0]["m_worldPositionX"] = 999.0
    first["data"]["car_motion"].pop()
    assert second == baseline
    third = parse_packet(motion_datagram)
    assert third == baseline

    # Array fields are fresh lists, not shared tuples or views into the input.
    telemetry_payload, _ = _build_car_telemetry()
    telemetry_datagram = make_header(6) + telemetry_payload
    # A memoryview in a non-byte format (uint16 elements, 1352 B is even) is
    # normalised back to its raw bytes instead of being rejected or doubled.
    as_shorts = memoryview(bytearray(telemetry_datagram)).cast("H")
    assert len(as_shorts) == len(telemetry_datagram) // 2
    assert parse_packet(as_shorts) == parse_packet(telemetry_datagram)
    a = parse_packet(telemetry_datagram)
    b = parse_packet(telemetry_datagram)
    assert a is not None and b is not None
    assert isinstance(a["data"]["car_telemetry"][0]["m_tyresPressure"], list)
    a["data"]["car_telemetry"][0]["m_tyresPressure"][0] = -999.0
    a["data"]["car_telemetry"][0]["m_surfaceType"].append(99)
    assert b["data"]["car_telemetry"][0]["m_tyresPressure"][0] == 22.5
    assert len(b["data"]["car_telemetry"][0]["m_surfaceType"]) == 4

    # Session alias points at the canonical list, and the result is JSON-serialisable.
    session_payload, _ = _build_session()
    session = parse_packet(make_header(1) + session_payload)
    assert session is not None
    assert session["data"]["m_weekendStructure"] is session["data"]["weekend_structure"]
    encoded = json.dumps(session)
    assert '"m_weather": 4' in encoded and '"weekend_structure"' in encoded
