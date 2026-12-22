"""GRIDMIND telemetry parser for EA SPORTS F1 25 UDP *format 2025*.

The module is pure Python (standard library :mod:`struct` only), little-endian,
packed with no padding, and decodes all 16 F1 25 packet types (IDs 0-15) and
all 21 event codes.  It performs no I/O, keeps no state and never talks to the
game: callers hand it one UDP datagram at a time.

Public API
----------
``parse_packet(data, *, strict=False) -> dict | None``
    Decode one datagram.  On any invalid input the default (``strict=False``)
    returns ``None``; with ``strict=True`` a :class:`TelemetryParseError`
    (a ``ValueError`` subclass) is raised instead.  Invalid means: not a bytes
    object, shorter than the 29-byte header, ``m_packetFormat != 2025``,
    ``m_packetId`` outside 0..15, or a byte length different from the fixed
    format-2025 size of that packet (truncated *and* oversized datagrams are
    rejected).  ``m_gameYear``/``m_packetVersion`` are reported verbatim in the
    header but not rejected, so minor game updates keep working.
``parse_header(data) -> dict | None``
    Decode only the 29-byte ``PacketHeader`` (requires at least 29 bytes; no
    format or packet-type validation).
``TelemetryParseError``
    Exception used by ``strict=True``.
``PacketId``, ``PACKET_NAMES``, ``PACKET_SIZES``, ``EVENT_NAMES``,
``FORMAT_2025``, ``HEADER_SIZE``
    Constants for callers (``PACKET_NAMES[id]``, ``PACKET_SIZES[id]``).

Return envelope
---------------
Every successful ``parse_packet`` call returns a brand-new plain dictionary::

    {
        "header": {m_packetFormat, m_gameYear, m_gameMajorVersion,
                   m_gameMinorVersion, m_packetVersion, m_packetId,
                   m_sessionUID, m_sessionTime, m_frameIdentifier,
                   m_overallFrameIdentifier, m_playerCarIndex,
                   m_secondaryPlayerCarIndex},
        "packet_id": int,       # == header["m_packetId"]
        "packet_name": str,     # PACKET_NAMES[packet_id]
        "data": {...},          # packet specific, see below
    }

Values are raw wire values: unsigned/signed integers as ``int``, IEEE-754
single/double values as ``float``, with no unit conversion, clamping or
plausibility checks.  (Restricted online fields arrive as zero from the game
and are deliberately passed through as zero; deciding when zero means
"unknown" belongs to the state layer.)  Fixed-capacity arrays are always
returned at full protocol capacity even when a count field says only a prefix
is valid; filter with ``m_numActiveCars``, ``m_numMarshalZones``,
``m_numWeatherForecastSamples``, ``m_numLaps``, ``m_numTyreStints``, etc.
No container returned by the parser aliases the input buffer or a container
from another parse result (the only intentional in-result alias is
``m_weekendStructure`` -> ``weekend_structure`` in the Session packet).

``data`` schema (IDs in wire order)
-----------------------------------
0  Motion (1349 B)
   ``car_motion``: list[22] of dicts -- fields ``m_worldPositionX`` ..
   ``m_roll`` (CarMotionData).
1  Session (753 B)
   Every scalar ``m_*`` field of PacketSessionData (``m_weather``,
   ``m_trackTemperature``, ..., ``m_sector2LapDistanceStart``,
   ``m_sector3LapDistanceStart``), plus:
     * ``marshal_zones``: list[21] of ``{"m_zoneStart", "m_zoneFlag"}``
     * ``weather_forecast``: list[64] of WeatherForecastSample dicts
       (``m_sessionType``, ``m_timeOffset``, ``m_weather``,
       ``m_trackTemperature``, ``m_trackTemperatureChange``,
       ``m_airTemperature``, ``m_airTemperatureChange``,
       ``m_rainPercentage``)
     * ``weekend_structure``: list[12] of ints (wire field
       ``m_weekendStructure[12]``; ``m_weekendStructure`` is also present as
       an alias referencing the same list for raw-field-name callers).
   Wire layout note: see "Session packet layout" below.
2  Lap Data (1285 B)
   ``lap_data``: list[22] of LapData dicts (``m_lastLapTimeInMS`` ..
   ``m_speedTrapFastestLap``), followed by the trailing scalars
   ``m_timeTrialPBCarIdx`` and ``m_timeTrialRivalCarIdx``.
3  Event (45 B) -- see "Event packets" below.
4  Participants (1284 B)
   ``m_numActiveCars``: int, ``participants``: list[22] of ParticipantData
   dicts (``m_aiControlled`` .. ``m_numColours``, ``m_name`` as ``str``,
   ``m_liveryColours``: list[4] of ``{"red", "green", "blue"}`` dicts).
5  Car Setups (1133 B)
   ``car_setups``: list[22] of CarSetupData dicts (``m_frontWing`` ..
   ``m_fuelLoad``), plus trailing scalar ``m_nextFrontWingValue``.
6  Car Telemetry (1352 B)
   ``car_telemetry``: list[22] of CarTelemetryData dicts (``m_speed`` ..
   ``m_surfaceType``; four-wheel arrays are lists of 4), plus trailing
   scalars ``m_mfdPanelIndex``, ``m_mfdPanelIndexSecondaryPlayer``,
   ``m_suggestedGear``.
7  Car Status (1239 B)
   ``car_status``: list[22] of CarStatusData dicts (``m_tractionControl`` ..
   ``m_networkPaused``).
8  Final Classification (1042 B)
   ``m_numCars``: int, ``classification``: list[22] of
   FinalClassificationData dicts (``m_position`` .. ``m_tyreStintsEndLaps``;
   the three tyre-stint arrays are lists of 8).
9  Lobby Info (954 B)
   ``m_numPlayers``: int, ``lobby_players``: list[22] of LobbyInfoData dicts
   (``m_aiControlled`` .. ``m_readyStatus``, ``m_name`` as ``str``).
10 Car Damage (1041 B)
   ``car_damage``: list[22] of CarDamageData dicts (``m_tyresWear`` ..
   ``m_engineSeized``; four-wheel arrays are lists of 4, including the
   2025 ``m_tyreBlisters``).
11 Session History (1460 B)
   Scalar fields ``m_carIdx``, ``m_numLaps``, ``m_numTyreStints``,
   ``m_bestLapTimeLapNum``, ``m_bestSector1LapNum``,
   ``m_bestSector2LapNum``, ``m_bestSector3LapNum``, then
   ``lap_times``: list[100] of LapHistoryData dicts (``m_lapTimeInMS``,
   ``m_sector1TimeInMS``, ``m_sector1TimeMinutes``, ``m_sector2TimeInMS``,
   ``m_sector2TimeMinutes``, ``m_sector3TimeInMS``, ``m_sector3TimeMinutes``,
   ``m_lapValidBitFlags``), then
   ``tyre_stints``: list[8] of TyreStintHistoryData dicts (``m_endLap``,
   ``m_tyreActualCompound``, ``m_tyreVisualCompound``).
12 Tyre Sets (231 B)
   ``m_carIdx``, ``m_fittedIdx``, ``tyre_sets``: list[20] of TyreSetData
   dicts (``m_actualTyreCompound``, ``m_visualTyreCompound``, ``m_wear``,
   ``m_available``, ``m_recommendedSession``, ``m_lifeSpan``,
   ``m_usableLife``, ``m_lapDeltaTime`` (signed int16), ``m_fitted``).
13 Motion Ex (273 B)
   A flat dict of the 28 ``m_*`` fields of PacketMotionExData:
   ``m_suspensionPosition`` .. ``m_frontWheelsAngle`` (the first eight fields
   and ``m_wheelVertForce`` are lists of 4), ``m_wheelVertForce``,
   ``m_frontAeroHeight``, ``m_rearAeroHeight``, ``m_frontRollAngle``,
   ``m_rearRollAngle``, ``m_chassisYaw``, ``m_chassisPitch``,
   ``m_wheelCamber`` (list of 4), ``m_wheelCamberGain`` (list of 4).
14 Time Trial (101 B)
   ``time_trial``: list[3] of TimeTrialDataSet dicts in wire order
   ``[player_session_best, personal_best, rival]``, each with ``m_carIdx``,
   ``m_teamId``, ``m_lapTimeInMS``, ``m_sector1TimeInMS``,
   ``m_sector2TimeInMS``, ``m_sector3TimeInMS``, ``m_tractionControl``,
   ``m_gearboxAssist``, ``m_antiLockBrakes``, ``m_equalCarPerformance``,
   ``m_customSetup``, ``m_valid``.
15 Lap Positions (1131 B)
   ``m_numLaps``, ``m_lapStart``, ``m_positionForVehicleIdx``: list[50] of
   lists of 22 ints -- ``[lap][vehicle_index]``; 0 means no record.

Text fields ``m_name`` are decoded from the fixed 32-byte slot as UTF-8 up to
the first NUL byte (``errors="replace"``).  Input objects are accepted as
``bytes``, ``bytearray`` or a C-contiguous ``memoryview``.

Session packet layout
---------------------
The taxonomy workbook lists the child structures ``MarshalZone[21]`` and
``WeatherForecastSample[64]`` after the scalar rows for readability.  On the
wire (EA F1 25 specification, confirmed against independent parsers) those two
arrays are *interleaved* with the fixed PacketSessionData scalars::

    [0..19)    PacketSessionData prefix: m_weather .. m_numMarshalZones (19 B)
    [19..124)  MarshalZone m_marshalZones[21]                           (105 B)
    [124..127) m_safetyCarStatus, m_networkGame,
               m_numWeatherForecastSamples                               (3 B)
    [127..639) WeatherForecastSample m_weatherForecastSamples[64]       (512 B)
    [639..679) m_forecastAccuracy .. m_numRedFlagPeriods                (40 B)
    [679..724) m_equalCarPerformance .. m_sector3LapDistanceStart       (45 B)
    total payload 724 B + 29 B header = 753 B.

This parser follows the real wire layout; ``marshal_zones`` and
``weather_forecast`` are placed at those offsets (not appended at the end).

Event packets
-------------
``data`` for packet ID 3 is::

    {"event_code": "FTLP",            # 4 ASCII chars, errors="replace"
     "event_name": "Fastest Lap",     # EVENT_NAMES[event_code]
     "details": {...}}               # branch-specific field names below

Codes without details (``SSTA``, ``SEND``, ``DRSE``, ``CHQF``, ``LGOT``,
``RDFL``) return ``details == {}``.  Detail field names are the workbook's
branch names (without an ``m_`` prefix)::

    FTLP vehicleIdx, lapTime
    RTMT vehicleIdx, reason                  (reason is new in 2025)
    DRSD reason
    TMPT vehicleIdx
    RCWN vehicleIdx
    PENA penaltyType, infringementType, vehicleIdx, otherVehicleIdx, time,
         lapNum, placesGained
    SPTP vehicleIdx, speed, isOverallFastestInSession,
         isDriverFastestInSession, fastestVehicleIdxInSession,
         fastestSpeedInSession
    STLG numLights
    DTSV vehicleIdx
    SGSV vehicleIdx, stopTime                (stopTime is new in 2025)
    FLBK flashbackFrameIdentifier, flashbackSessionTime
    BUTN buttonStatus
    OVTK overtakingVehicleIdx, beingOvertakenVehicleIdx
    SCAR safetyCarType, eventType
    COLL vehicle1Idx, vehicle2Idx

The 12-byte ``m_eventDetails`` union is packed without C alignment (e.g.
``SPTP`` is ``<BfBBBf`` = 12 B, ``SGSV``/``FTLP`` are ``<Bf`` = 5 B, ``FLBK``
is ``<If`` = 8 B, ``BUTN`` is ``<I`` = 4 B).  For an event code not listed in
``EVENT_NAMES`` the parser keeps everything instead of guessing::

    {"event_code": "ZZZZ", "event_name": "Unknown", "details": {},
     "raw": "<24 lowercase hex chars: the 12-byte detail union>",
     "raw_event_code": "<8 lowercase hex chars: the 4 raw code bytes>"}

``raw`` / ``raw_event_code`` are only present for unknown codes so that
logging a parsed event stays JSON-friendly.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum
from types import MappingProxyType
from typing import Any, Callable, Final, Mapping

__all__ = [
    "EVENT_NAMES",
    "FORMAT_2025",
    "HEADER_SIZE",
    "PACKET_NAMES",
    "PACKET_SIZES",
    "PacketId",
    "TelemetryParseError",
    "parse_header",
    "parse_packet",
]

# --------------------------------------------------------------------------- #
# Public constants
# --------------------------------------------------------------------------- #

FORMAT_2025: Final[int] = 2025
HEADER_SIZE: Final[int] = 29
CAR_COUNT: Final[int] = 22

BytesLike = bytes | bytearray | memoryview


class PacketId(IntEnum):
    """F1 25 format-2025 UDP packet identifiers."""

    MOTION = 0
    SESSION = 1
    LAP_DATA = 2
    EVENT = 3
    PARTICIPANTS = 4
    CAR_SETUPS = 5
    CAR_TELEMETRY = 6
    CAR_STATUS = 7
    FINAL_CLASSIFICATION = 8
    LOBBY_INFO = 9
    CAR_DAMAGE = 10
    SESSION_HISTORY = 11
    TYRE_SETS = 12
    MOTION_EX = 13
    TIME_TRIAL = 14
    LAP_POSITIONS = 15


# Indexed by packet ID (0..15).  Names follow the "数据包" column of the workbook.
PACKET_NAMES: Final[tuple[str, ...]] = (
    "Motion",
    "Session",
    "Lap Data",
    "Event",
    "Participants",
    "Car Setups",
    "Car Telemetry",
    "Car Status",
    "Final Classification",
    "Lobby Info",
    "Car Damage",
    "Session History",
    "Tyre Sets",
    "Motion Ex",
    "Time Trial",
    "Lap Positions",
)

# Indexed by packet ID (0..15).  Fixed format-2025 datagram sizes in bytes
# (29 B header included); matches "05 校验对照" in the workbook.
PACKET_SIZES: Final[tuple[int, ...]] = (
    1349,  # 0  Motion
    753,   # 1  Session
    1285,  # 2  Lap Data
    45,    # 3  Event
    1284,  # 4  Participants
    1133,  # 5  Car Setups
    1352,  # 6  Car Telemetry
    1239,  # 7  Car Status
    1042,  # 8  Final Classification
    954,   # 9  Lobby Info
    1041,  # 10 Car Damage
    1460,  # 11 Session History
    231,   # 12 Tyre Sets
    273,   # 13 Motion Ex
    101,   # 14 Time Trial
    1131,  # 15 Lap Positions
)


class TelemetryParseError(ValueError):
    """Raised by ``parse_packet(..., strict=True)`` for an invalid datagram."""


# --------------------------------------------------------------------------- #
# Declarative struct codec
# --------------------------------------------------------------------------- #

_SCALAR: Final[int] = 0
_ARRAY: Final[int] = 1
_TEXT: Final[int] = 2
_NUMERIC_CODES: Final[frozenset[str]] = frozenset("bBhHiIqQfd")


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """One packed little-endian C struct member.

    ``code`` is a :mod:`struct` format character.  ``count == 1`` is a scalar;
    ``count > 1`` with a numeric code is a fixed array returned as a ``list``;
    ``code == "s"`` with ``count`` bytes is a NUL-terminated text slot returned
    as ``str``.
    """

    name: str
    code: str
    count: int = 1


def _decode_c_string(raw: bytes) -> str:
    """Decode a fixed-width, NUL-terminated UTF-8 field."""
    end = raw.find(b"\x00")
    if end >= 0:
        raw = raw[:end]
    return raw.decode("utf-8", errors="replace")


class _RecordSpec:
    """Compiled little-endian layout for one C struct, returning dicts.

    A layout is described once as ``FieldSpec`` members; the ``struct.Struct``
    format and the field extraction plan are derived from that description so
    field order and byte offsets cannot drift apart.
    """

    __slots__ = ("name", "size", "_plan", "_struct")

    def __init__(self, name: str, fields: tuple[FieldSpec, ...]) -> None:
        parts: list[str] = []
        plan: list[tuple[str, int, int, int]] = []
        seen: set[str] = set()
        slot = 0
        for field in fields:
            if not field.name or field.name in seen:
                raise ValueError(f"{name}: empty or duplicate field name {field.name!r}")
            seen.add(field.name)
            if field.count < 1:
                raise ValueError(f"{name}.{field.name}: invalid count {field.count}")
            if field.code == "s":
                if field.count < 2:
                    raise ValueError(f"{name}.{field.name}: text slot needs count >= 2")
                parts.append(f"{field.count}s")
                plan.append((field.name, _TEXT, slot, field.count))
                slot += 1
            elif field.code in _NUMERIC_CODES:
                if field.count == 1:
                    parts.append(field.code)
                    plan.append((field.name, _SCALAR, slot, 1))
                    slot += 1
                else:
                    parts.append(f"{field.count}{field.code}")
                    plan.append((field.name, _ARRAY, slot, field.count))
                    slot += field.count
            else:
                raise ValueError(f"{name}.{field.name}: unsupported format code {field.code!r}")
        self.name = name
        self._struct = struct.Struct("<" + "".join(parts))
        self.size = self._struct.size
        self._plan = tuple(plan)

    def unpack_from(self, buffer: Any, offset: int = 0) -> dict[str, Any]:
        """Decode one record at ``offset`` bytes into a fresh dictionary."""
        values = self._struct.unpack_from(buffer, offset)
        out: dict[str, Any] = {}
        for name, kind, slot, count in self._plan:
            if kind == _SCALAR:
                out[name] = values[slot]
            elif kind == _ARRAY:
                out[name] = list(values[slot : slot + count])
            else:
                out[name] = _decode_c_string(values[slot])
        return out

    def unpack_many_from(self, buffer: Any, count: int, offset: int = 0) -> list[dict[str, Any]]:
        """Decode ``count`` consecutive records starting at ``offset``."""
        size = self.size
        unpack_from = self.unpack_from
        return [unpack_from(buffer, offset + index * size) for index in range(count)]


# --------------------------------------------------------------------------- #
# Record layouts (workbook "02 字段明细", wire order)
# --------------------------------------------------------------------------- #

_HEADER = _RecordSpec(
    "PacketHeader",
    (
        FieldSpec("m_packetFormat", "H"),
        FieldSpec("m_gameYear", "B"),
        FieldSpec("m_gameMajorVersion", "B"),
        FieldSpec("m_gameMinorVersion", "B"),
        FieldSpec("m_packetVersion", "B"),
        FieldSpec("m_packetId", "B"),
        FieldSpec("m_sessionUID", "Q"),
        FieldSpec("m_sessionTime", "f"),
        FieldSpec("m_frameIdentifier", "I"),
        FieldSpec("m_overallFrameIdentifier", "I"),
        FieldSpec("m_playerCarIndex", "B"),
        FieldSpec("m_secondaryPlayerCarIndex", "B"),
    ),
)

# ---- 0 Motion ------------------------------------------------------------- #
_CAR_MOTION = _RecordSpec(
    "CarMotionData",
    (
        FieldSpec("m_worldPositionX", "f"),
        FieldSpec("m_worldPositionY", "f"),
        FieldSpec("m_worldPositionZ", "f"),
        FieldSpec("m_worldVelocityX", "f"),
        FieldSpec("m_worldVelocityY", "f"),
        FieldSpec("m_worldVelocityZ", "f"),
        FieldSpec("m_worldForwardDirX", "h"),
        FieldSpec("m_worldForwardDirY", "h"),
        FieldSpec("m_worldForwardDirZ", "h"),
        FieldSpec("m_worldRightDirX", "h"),
        FieldSpec("m_worldRightDirY", "h"),
        FieldSpec("m_worldRightDirZ", "h"),
        FieldSpec("m_gForceLateral", "f"),
        FieldSpec("m_gForceLongitudinal", "f"),
        FieldSpec("m_gForceVertical", "f"),
        FieldSpec("m_yaw", "f"),
        FieldSpec("m_pitch", "f"),
        FieldSpec("m_roll", "f"),
    ),
)

# ---- 1 Session ------------------------------------------------------------ #
# Wire order is prefix -> MarshalZone[21] -> middle -> Forecast[64] -> suffix.
_SESSION_PREFIX = _RecordSpec(
    "PacketSessionData.prefix",
    (
        FieldSpec("m_weather", "B"),
        FieldSpec("m_trackTemperature", "b"),
        FieldSpec("m_airTemperature", "b"),
        FieldSpec("m_totalLaps", "B"),
        FieldSpec("m_trackLength", "H"),
        FieldSpec("m_sessionType", "B"),
        FieldSpec("m_trackId", "b"),
        FieldSpec("m_formula", "B"),
        FieldSpec("m_sessionTimeLeft", "H"),
        FieldSpec("m_sessionDuration", "H"),
        FieldSpec("m_pitSpeedLimit", "B"),
        FieldSpec("m_gamePaused", "B"),
        FieldSpec("m_isSpectating", "B"),
        FieldSpec("m_spectatorCarIndex", "B"),
        FieldSpec("m_sliProNativeSupport", "B"),
        FieldSpec("m_numMarshalZones", "B"),
    ),
)

_MARSHAL_ZONE = _RecordSpec(
    "MarshalZone",
    (
        FieldSpec("m_zoneStart", "f"),
        FieldSpec("m_zoneFlag", "b"),
    ),
)

_SESSION_MIDDLE = _RecordSpec(
    "PacketSessionData.afterMarshalZones",
    (
        FieldSpec("m_safetyCarStatus", "B"),
        FieldSpec("m_networkGame", "B"),
        FieldSpec("m_numWeatherForecastSamples", "B"),
    ),
)

_WEATHER_FORECAST_SAMPLE = _RecordSpec(
    "WeatherForecastSample",
    (
        FieldSpec("m_sessionType", "B"),
        FieldSpec("m_timeOffset", "B"),
        FieldSpec("m_weather", "B"),
        FieldSpec("m_trackTemperature", "b"),
        FieldSpec("m_trackTemperatureChange", "b"),
        FieldSpec("m_airTemperature", "b"),
        FieldSpec("m_airTemperatureChange", "b"),
        FieldSpec("m_rainPercentage", "B"),
    ),
)

_SESSION_SUFFIX = _RecordSpec(
    "PacketSessionData.afterWeatherForecast",
    (
        FieldSpec("m_forecastAccuracy", "B"),
        FieldSpec("m_aiDifficulty", "B"),
        FieldSpec("m_seasonLinkIdentifier", "I"),
        FieldSpec("m_weekendLinkIdentifier", "I"),
        FieldSpec("m_sessionLinkIdentifier", "I"),
        FieldSpec("m_pitStopWindowIdealLap", "B"),
        FieldSpec("m_pitStopWindowLatestLap", "B"),
        FieldSpec("m_pitStopRejoinPosition", "B"),
        FieldSpec("m_steeringAssist", "B"),
        FieldSpec("m_brakingAssist", "B"),
        FieldSpec("m_gearboxAssist", "B"),
        FieldSpec("m_pitAssist", "B"),
        FieldSpec("m_pitReleaseAssist", "B"),
        FieldSpec("m_ERSAssist", "B"),
        FieldSpec("m_DRSAssist", "B"),
        FieldSpec("m_dynamicRacingLine", "B"),
        FieldSpec("m_dynamicRacingLineType", "B"),
        FieldSpec("m_gameMode", "B"),
        FieldSpec("m_ruleSet", "B"),
        FieldSpec("m_timeOfDay", "I"),
        FieldSpec("m_sessionLength", "B"),
        FieldSpec("m_speedUnitsLeadPlayer", "B"),
        FieldSpec("m_temperatureUnitsLeadPlayer", "B"),
        FieldSpec("m_speedUnitsSecondaryPlayer", "B"),
        FieldSpec("m_temperatureUnitsSecondaryPlayer", "B"),
        FieldSpec("m_numSafetyCarPeriods", "B"),
        FieldSpec("m_numVirtualSafetyCarPeriods", "B"),
        FieldSpec("m_numRedFlagPeriods", "B"),
        FieldSpec("m_equalCarPerformance", "B"),
        FieldSpec("m_recoveryMode", "B"),
        FieldSpec("m_flashbackLimit", "B"),
        FieldSpec("m_surfaceType", "B"),
        FieldSpec("m_lowFuelMode", "B"),
        FieldSpec("m_raceStarts", "B"),
        FieldSpec("m_tyreTemperature", "B"),
        FieldSpec("m_pitLaneTyreSim", "B"),
        FieldSpec("m_carDamage", "B"),
        FieldSpec("m_carDamageRate", "B"),
        FieldSpec("m_collisions", "B"),
        FieldSpec("m_collisionsOffForFirstLapOnly", "B"),
        FieldSpec("m_mpUnsafePitRelease", "B"),
        FieldSpec("m_mpOffForGriefing", "B"),
        FieldSpec("m_cornerCuttingStringency", "B"),
        FieldSpec("m_parcFermeRules", "B"),
        FieldSpec("m_pitStopExperience", "B"),
        FieldSpec("m_safetyCar", "B"),
        FieldSpec("m_safetyCarExperience", "B"),
        FieldSpec("m_formationLap", "B"),
        FieldSpec("m_formationLapExperience", "B"),
        FieldSpec("m_redFlags", "B"),
        FieldSpec("m_affectsLicenceLevelSolo", "B"),
        FieldSpec("m_affectsLicenceLevelMP", "B"),
        FieldSpec("m_numSessionsInWeekend", "B"),
        FieldSpec("weekend_structure", "B", 12),
        FieldSpec("m_sector2LapDistanceStart", "f"),
        FieldSpec("m_sector3LapDistanceStart", "f"),
    ),
)

_MARSHAL_ZONE_CAPACITY: Final[int] = 21
_WEATHER_FORECAST_CAPACITY: Final[int] = 64

# ---- 2 Lap Data ----------------------------------------------------------- #
_LAP_DATA = _RecordSpec(
    "LapData",
    (
        FieldSpec("m_lastLapTimeInMS", "I"),
        FieldSpec("m_currentLapTimeInMS", "I"),
        FieldSpec("m_sector1TimeMSPart", "H"),
        FieldSpec("m_sector1TimeMinutesPart", "B"),
        FieldSpec("m_sector2TimeMSPart", "H"),
        FieldSpec("m_sector2TimeMinutesPart", "B"),
        FieldSpec("m_deltaToCarInFrontMSPart", "H"),
        FieldSpec("m_deltaToCarInFrontMinutesPart", "B"),
        FieldSpec("m_deltaToRaceLeaderMSPart", "H"),
        FieldSpec("m_deltaToRaceLeaderMinutesPart", "B"),
        FieldSpec("m_lapDistance", "f"),
        FieldSpec("m_totalDistance", "f"),
        FieldSpec("m_safetyCarDelta", "f"),
        FieldSpec("m_carPosition", "B"),
        FieldSpec("m_currentLapNum", "B"),
        FieldSpec("m_pitStatus", "B"),
        FieldSpec("m_numPitStops", "B"),
        FieldSpec("m_sector", "B"),
        FieldSpec("m_currentLapInvalid", "B"),
        FieldSpec("m_penalties", "B"),
        FieldSpec("m_totalWarnings", "B"),
        FieldSpec("m_cornerCuttingWarnings", "B"),
        FieldSpec("m_numUnservedDriveThroughPens", "B"),
        FieldSpec("m_numUnservedStopGoPens", "B"),
        FieldSpec("m_gridPosition", "B"),
        FieldSpec("m_driverStatus", "B"),
        FieldSpec("m_resultStatus", "B"),
        FieldSpec("m_pitLaneTimerActive", "B"),
        FieldSpec("m_pitLaneTimeInLaneInMS", "H"),
        FieldSpec("m_pitStopTimerInMS", "H"),
        FieldSpec("m_pitStopShouldServePen", "B"),
        FieldSpec("m_speedTrapFastestSpeed", "f"),
        FieldSpec("m_speedTrapFastestLap", "B"),
    ),
)

_LAP_DATA_TAIL = _RecordSpec(
    "PacketLapData.tail",
    (
        FieldSpec("m_timeTrialPBCarIdx", "B"),
        FieldSpec("m_timeTrialRivalCarIdx", "B"),
    ),
)

# ---- 4 Participants ------------------------------------------------------- #
_PARTICIPANTS_HEAD = _RecordSpec(
    "PacketParticipantsData.head",
    (FieldSpec("m_numActiveCars", "B"),),
)

_PARTICIPANT_PREFIX = _RecordSpec(
    "ParticipantData",
    (
        FieldSpec("m_aiControlled", "B"),
        FieldSpec("m_driverId", "B"),
        FieldSpec("m_networkId", "B"),
        FieldSpec("m_teamId", "B"),
        FieldSpec("m_myTeam", "B"),
        FieldSpec("m_raceNumber", "B"),
        FieldSpec("m_nationality", "B"),
        FieldSpec("m_name", "s", 32),
        FieldSpec("m_yourTelemetry", "B"),
        FieldSpec("m_showOnlineNames", "B"),
        FieldSpec("m_techLevel", "H"),
        FieldSpec("m_platform", "B"),
        FieldSpec("m_numColours", "B"),
    ),
)

_LIVERY_COLOUR = _RecordSpec(
    "LiveryColour",
    (
        FieldSpec("red", "B"),
        FieldSpec("green", "B"),
        FieldSpec("blue", "B"),
    ),
)
_LIVERY_COLOUR_COUNT: Final[int] = 4
_PARTICIPANT_STRIDE: Final[int] = _PARTICIPANT_PREFIX.size + _LIVERY_COLOUR_COUNT * _LIVERY_COLOUR.size

# ---- 5 Car Setups --------------------------------------------------------- #
_CAR_SETUP = _RecordSpec(
    "CarSetupData",
    (
        FieldSpec("m_frontWing", "B"),
        FieldSpec("m_rearWing", "B"),
        FieldSpec("m_onThrottle", "B"),
        FieldSpec("m_offThrottle", "B"),
        FieldSpec("m_frontCamber", "f"),
        FieldSpec("m_rearCamber", "f"),
        FieldSpec("m_frontToe", "f"),
        FieldSpec("m_rearToe", "f"),
        FieldSpec("m_frontSuspension", "B"),
        FieldSpec("m_rearSuspension", "B"),
        FieldSpec("m_frontAntiRollBar", "B"),
        FieldSpec("m_rearAntiRollBar", "B"),
        FieldSpec("m_frontSuspensionHeight", "B"),
        FieldSpec("m_rearSuspensionHeight", "B"),
        FieldSpec("m_brakePressure", "B"),
        FieldSpec("m_brakeBias", "B"),
        FieldSpec("m_engineBraking", "B"),
        FieldSpec("m_rearLeftTyrePressure", "f"),
        FieldSpec("m_rearRightTyrePressure", "f"),
        FieldSpec("m_frontLeftTyrePressure", "f"),
        FieldSpec("m_frontRightTyrePressure", "f"),
        FieldSpec("m_ballast", "B"),
        FieldSpec("m_fuelLoad", "f"),
    ),
)

_CAR_SETUPS_TAIL = _RecordSpec(
    "PacketCarSetupData.tail",
    (FieldSpec("m_nextFrontWingValue", "f"),),
)

# ---- 6 Car Telemetry ------------------------------------------------------ #
_CAR_TELEMETRY = _RecordSpec(
    "CarTelemetryData",
    (
        FieldSpec("m_speed", "H"),
        FieldSpec("m_throttle", "f"),
        FieldSpec("m_steer", "f"),
        FieldSpec("m_brake", "f"),
        FieldSpec("m_clutch", "B"),
        FieldSpec("m_gear", "b"),
        FieldSpec("m_engineRPM", "H"),
        FieldSpec("m_drs", "B"),
        FieldSpec("m_revLightsPercent", "B"),
        FieldSpec("m_revLightsBitValue", "H"),
        FieldSpec("m_brakesTemperature", "H", 4),
        FieldSpec("m_tyresSurfaceTemperature", "B", 4),
        FieldSpec("m_tyresInnerTemperature", "B", 4),
        FieldSpec("m_engineTemperature", "H"),
        FieldSpec("m_tyresPressure", "f", 4),
        FieldSpec("m_surfaceType", "B", 4),
    ),
)

_CAR_TELEMETRY_TAIL = _RecordSpec(
    "PacketCarTelemetryData.tail",
    (
        FieldSpec("m_mfdPanelIndex", "B"),
        FieldSpec("m_mfdPanelIndexSecondaryPlayer", "B"),
        FieldSpec("m_suggestedGear", "b"),
    ),
)

# ---- 7 Car Status --------------------------------------------------------- #
_CAR_STATUS = _RecordSpec(
    "CarStatusData",
    (
        FieldSpec("m_tractionControl", "B"),
        FieldSpec("m_antiLockBrakes", "B"),
        FieldSpec("m_fuelMix", "B"),
        FieldSpec("m_frontBrakeBias", "B"),
        FieldSpec("m_pitLimiterStatus", "B"),
        FieldSpec("m_fuelInTank", "f"),
        FieldSpec("m_fuelCapacity", "f"),
        FieldSpec("m_fuelRemainingLaps", "f"),
        FieldSpec("m_maxRPM", "H"),
        FieldSpec("m_idleRPM", "H"),
        FieldSpec("m_maxGears", "B"),
        FieldSpec("m_drsAllowed", "B"),
        FieldSpec("m_drsActivationDistance", "H"),
        FieldSpec("m_actualTyreCompound", "B"),
        FieldSpec("m_visualTyreCompound", "B"),
        FieldSpec("m_tyresAgeLaps", "B"),
        FieldSpec("m_vehicleFiaFlags", "b"),
        FieldSpec("m_enginePowerICE", "f"),
        FieldSpec("m_enginePowerMGUK", "f"),
        FieldSpec("m_ersStoreEnergy", "f"),
        FieldSpec("m_ersDeployMode", "B"),
        FieldSpec("m_ersHarvestedThisLapMGUK", "f"),
        FieldSpec("m_ersHarvestedThisLapMGUH", "f"),
        FieldSpec("m_ersDeployedThisLap", "f"),
        FieldSpec("m_networkPaused", "B"),
    ),
)

# ---- 8 Final Classification ----------------------------------------------- #
_FINAL_CLASSIFICATION_HEAD = _RecordSpec(
    "PacketFinalClassificationData.head",
    (FieldSpec("m_numCars", "B"),),
)

_FINAL_CLASSIFICATION = _RecordSpec(
    "FinalClassificationData",
    (
        FieldSpec("m_position", "B"),
        FieldSpec("m_numLaps", "B"),
        FieldSpec("m_gridPosition", "B"),
        FieldSpec("m_points", "B"),
        FieldSpec("m_numPitStops", "B"),
        FieldSpec("m_resultStatus", "B"),
        FieldSpec("m_resultReason", "B"),
        FieldSpec("m_bestLapTimeInMS", "I"),
        FieldSpec("m_totalRaceTime", "d"),
        FieldSpec("m_penaltiesTime", "B"),
        FieldSpec("m_numPenalties", "B"),
        FieldSpec("m_numTyreStints", "B"),
        FieldSpec("m_tyreStintsActual", "B", 8),
        FieldSpec("m_tyreStintsVisual", "B", 8),
        FieldSpec("m_tyreStintsEndLaps", "B", 8),
    ),
)

# ---- 9 Lobby Info --------------------------------------------------------- #
_LOBBY_INFO_HEAD = _RecordSpec(
    "PacketLobbyInfoData.head",
    (FieldSpec("m_numPlayers", "B"),),
)

_LOBBY_PLAYER = _RecordSpec(
    "LobbyInfoData",
    (
        FieldSpec("m_aiControlled", "B"),
        FieldSpec("m_teamId", "B"),
        FieldSpec("m_nationality", "B"),
        FieldSpec("m_platform", "B"),
        FieldSpec("m_name", "s", 32),
        FieldSpec("m_carNumber", "B"),
        FieldSpec("m_yourTelemetry", "B"),
        FieldSpec("m_showOnlineNames", "B"),
        FieldSpec("m_techLevel", "H"),
        FieldSpec("m_readyStatus", "B"),
    ),
)

# ---- 10 Car Damage -------------------------------------------------------- #
_CAR_DAMAGE = _RecordSpec(
    "CarDamageData",
    (
        FieldSpec("m_tyresWear", "f", 4),
        FieldSpec("m_tyresDamage", "B", 4),
        FieldSpec("m_brakesDamage", "B", 4),
        FieldSpec("m_tyreBlisters", "B", 4),
        FieldSpec("m_frontLeftWingDamage", "B"),
        FieldSpec("m_frontRightWingDamage", "B"),
        FieldSpec("m_rearWingDamage", "B"),
        FieldSpec("m_floorDamage", "B"),
        FieldSpec("m_diffuserDamage", "B"),
        FieldSpec("m_sidepodDamage", "B"),
        FieldSpec("m_drsFault", "B"),
        FieldSpec("m_ersFault", "B"),
        FieldSpec("m_gearBoxDamage", "B"),
        FieldSpec("m_engineDamage", "B"),
        FieldSpec("m_engineMGUHWear", "B"),
        FieldSpec("m_engineESWear", "B"),
        FieldSpec("m_engineCEWear", "B"),
        FieldSpec("m_engineICEWear", "B"),
        FieldSpec("m_engineMGUKWear", "B"),
        FieldSpec("m_engineTCWear", "B"),
        FieldSpec("m_engineBlown", "B"),
        FieldSpec("m_engineSeized", "B"),
    ),
)

# ---- 11 Session History --------------------------------------------------- #
_SESSION_HISTORY_PREFIX = _RecordSpec(
    "PacketSessionHistoryData.prefix",
    (
        FieldSpec("m_carIdx", "B"),
        FieldSpec("m_numLaps", "B"),
        FieldSpec("m_numTyreStints", "B"),
        FieldSpec("m_bestLapTimeLapNum", "B"),
        FieldSpec("m_bestSector1LapNum", "B"),
        FieldSpec("m_bestSector2LapNum", "B"),
        FieldSpec("m_bestSector3LapNum", "B"),
    ),
)

_LAP_HISTORY = _RecordSpec(
    "LapHistoryData",
    (
        FieldSpec("m_lapTimeInMS", "I"),
        FieldSpec("m_sector1TimeInMS", "H"),
        FieldSpec("m_sector1TimeMinutes", "B"),
        FieldSpec("m_sector2TimeInMS", "H"),
        FieldSpec("m_sector2TimeMinutes", "B"),
        FieldSpec("m_sector3TimeInMS", "H"),
        FieldSpec("m_sector3TimeMinutes", "B"),
        FieldSpec("m_lapValidBitFlags", "B"),
    ),
)

_TYRE_STINT_HISTORY = _RecordSpec(
    "TyreStintHistoryData",
    (
        FieldSpec("m_endLap", "B"),
        FieldSpec("m_tyreActualCompound", "B"),
        FieldSpec("m_tyreVisualCompound", "B"),
    ),
)

_LAP_HISTORY_CAPACITY: Final[int] = 100
_TYRE_STINT_CAPACITY: Final[int] = 8

# ---- 12 Tyre Sets --------------------------------------------------------- #
_TYRE_SETS_PREFIX = _RecordSpec(
    "PacketTyreSetsData.prefix",
    (
        FieldSpec("m_carIdx", "B"),
        FieldSpec("m_fittedIdx", "B"),
    ),
)

_TYRE_SET = _RecordSpec(
    "TyreSetData",
    (
        FieldSpec("m_actualTyreCompound", "B"),
        FieldSpec("m_visualTyreCompound", "B"),
        FieldSpec("m_wear", "B"),
        FieldSpec("m_available", "B"),
        FieldSpec("m_recommendedSession", "B"),
        FieldSpec("m_lifeSpan", "B"),
        FieldSpec("m_usableLife", "B"),
        FieldSpec("m_lapDeltaTime", "h"),
        FieldSpec("m_fitted", "B"),
    ),
)
_TYRE_SET_CAPACITY: Final[int] = 20

# ---- 13 Motion Ex --------------------------------------------------------- #
_MOTION_EX = _RecordSpec(
    "PacketMotionExData",
    (
        FieldSpec("m_suspensionPosition", "f", 4),
        FieldSpec("m_suspensionVelocity", "f", 4),
        FieldSpec("m_suspensionAcceleration", "f", 4),
        FieldSpec("m_wheelSpeed", "f", 4),
        FieldSpec("m_wheelSlipRatio", "f", 4),
        FieldSpec("m_wheelSlipAngle", "f", 4),
        FieldSpec("m_wheelLatForce", "f", 4),
        FieldSpec("m_wheelLongForce", "f", 4),
        FieldSpec("m_heightOfCOGAboveGround", "f"),
        FieldSpec("m_localVelocityX", "f"),
        FieldSpec("m_localVelocityY", "f"),
        FieldSpec("m_localVelocityZ", "f"),
        FieldSpec("m_angularVelocityX", "f"),
        FieldSpec("m_angularVelocityY", "f"),
        FieldSpec("m_angularVelocityZ", "f"),
        FieldSpec("m_angularAccelerationX", "f"),
        FieldSpec("m_angularAccelerationY", "f"),
        FieldSpec("m_angularAccelerationZ", "f"),
        FieldSpec("m_frontWheelsAngle", "f"),
        FieldSpec("m_wheelVertForce", "f", 4),
        FieldSpec("m_frontAeroHeight", "f"),
        FieldSpec("m_rearAeroHeight", "f"),
        FieldSpec("m_frontRollAngle", "f"),
        FieldSpec("m_rearRollAngle", "f"),
        FieldSpec("m_chassisYaw", "f"),
        FieldSpec("m_chassisPitch", "f"),
        FieldSpec("m_wheelCamber", "f", 4),
        FieldSpec("m_wheelCamberGain", "f", 4),
    ),
)

# ---- 14 Time Trial -------------------------------------------------------- #
_TIME_TRIAL_SET = _RecordSpec(
    "TimeTrialDataSet",
    (
        FieldSpec("m_carIdx", "B"),
        FieldSpec("m_teamId", "B"),
        FieldSpec("m_lapTimeInMS", "I"),
        FieldSpec("m_sector1TimeInMS", "I"),
        FieldSpec("m_sector2TimeInMS", "I"),
        FieldSpec("m_sector3TimeInMS", "I"),
        FieldSpec("m_tractionControl", "B"),
        FieldSpec("m_gearboxAssist", "B"),
        FieldSpec("m_antiLockBrakes", "B"),
        FieldSpec("m_equalCarPerformance", "B"),
        FieldSpec("m_customSetup", "B"),
        FieldSpec("m_valid", "B"),
    ),
)
_TIME_TRIAL_SET_COUNT: Final[int] = 3
# Wire order of PacketTimeTrialData: player session best, personal best, rival.
TIME_TRIAL_SLOTS: Final[tuple[str, ...]] = ("player_session_best", "personal_best", "rival")

# ---- 15 Lap Positions ----------------------------------------------------- #
_LAP_POSITIONS = _RecordSpec(
    "PacketLapPositionsData",
    (
        FieldSpec("m_numLaps", "B"),
        FieldSpec("m_lapStart", "B"),
        FieldSpec("m_positionForVehicleIdx", "B", 50 * CAR_COUNT),
    ),
)
_LAP_POSITIONS_ROWS: Final[int] = 50
_LAP_POSITIONS_COLUMNS: Final[int] = CAR_COUNT

# Validate the declarative layouts against the published format-2025 sizes at
# import time, so a bad edit fails loudly instead of mis-decoding live data.
_SESSION_PAYLOAD_SIZE: Final[int] = (
    _SESSION_PREFIX.size
    + _MARSHAL_ZONE_CAPACITY * _MARSHAL_ZONE.size
    + _SESSION_MIDDLE.size
    + _WEATHER_FORECAST_CAPACITY * _WEATHER_FORECAST_SAMPLE.size
    + _SESSION_SUFFIX.size
)
if _HEADER.size != HEADER_SIZE or _HEADER.size + _SESSION_PAYLOAD_SIZE != PACKET_SIZES[PacketId.SESSION]:
    raise RuntimeError("internal PacketHeader / PacketSessionData layout mismatch")


# --------------------------------------------------------------------------- #
# Event layouts (15 detail branches + 6 no-detail codes = 21 codes)
# --------------------------------------------------------------------------- #

_EVENT_FASTEST_LAP = _RecordSpec(
    "FastestLap", (FieldSpec("vehicleIdx", "B"), FieldSpec("lapTime", "f"))
)
_EVENT_RETIREMENT = _RecordSpec(
    "Retirement", (FieldSpec("vehicleIdx", "B"), FieldSpec("reason", "B"))
)
_EVENT_DRS_DISABLED = _RecordSpec("DRSDisabled", (FieldSpec("reason", "B"),))
_EVENT_TEAMMATE_IN_PITS = _RecordSpec("TeamMateInPits", (FieldSpec("vehicleIdx", "B"),))
_EVENT_RACE_WINNER = _RecordSpec("RaceWinner", (FieldSpec("vehicleIdx", "B"),))
_EVENT_PENALTY = _RecordSpec(
    "Penalty",
    (
        FieldSpec("penaltyType", "B"),
        FieldSpec("infringementType", "B"),
        FieldSpec("vehicleIdx", "B"),
        FieldSpec("otherVehicleIdx", "B"),
        FieldSpec("time", "B"),
        FieldSpec("lapNum", "B"),
        FieldSpec("placesGained", "B"),
    ),
)
_EVENT_SPEED_TRAP = _RecordSpec(
    "SpeedTrap",
    (
        FieldSpec("vehicleIdx", "B"),
        FieldSpec("speed", "f"),
        FieldSpec("isOverallFastestInSession", "B"),
        FieldSpec("isDriverFastestInSession", "B"),
        FieldSpec("fastestVehicleIdxInSession", "B"),
        FieldSpec("fastestSpeedInSession", "f"),
    ),
)
_EVENT_START_LIGHTS = _RecordSpec("StartLights", (FieldSpec("numLights", "B"),))
_EVENT_DRIVE_THROUGH_SERVED = _RecordSpec(
    "DriveThroughPenaltyServed", (FieldSpec("vehicleIdx", "B"),)
)
_EVENT_STOP_GO_SERVED = _RecordSpec(
    "StopGoPenaltyServed", (FieldSpec("vehicleIdx", "B"), FieldSpec("stopTime", "f"))
)
_EVENT_FLASHBACK = _RecordSpec(
    "Flashback",
    (
        FieldSpec("flashbackFrameIdentifier", "I"),
        FieldSpec("flashbackSessionTime", "f"),
    ),
)
_EVENT_BUTTON_STATUS = _RecordSpec("Buttons", (FieldSpec("buttonStatus", "I"),))
_EVENT_OVERTAKE = _RecordSpec(
    "Overtake",
    (
        FieldSpec("overtakingVehicleIdx", "B"),
        FieldSpec("beingOvertakenVehicleIdx", "B"),
    ),
)
_EVENT_SAFETY_CAR = _RecordSpec(
    "SafetyCar", (FieldSpec("safetyCarType", "B"), FieldSpec("eventType", "B"))
)
_EVENT_COLLISION = _RecordSpec(
    "Collision", (FieldSpec("vehicle1Idx", "B"), FieldSpec("vehicle2Idx", "B"))
)

# Four-character ASCII code -> (workbook event name, detail layout or None).
# Insertion order follows workbook sheet "03 事件类型".
_EVENT_DEFINITIONS: Final[dict[bytes, tuple[str, _RecordSpec | None]]] = {
    b"SSTA": ("Session Started", None),
    b"SEND": ("Session Ended", None),
    b"FTLP": ("Fastest Lap", _EVENT_FASTEST_LAP),
    b"RTMT": ("Retirement", _EVENT_RETIREMENT),
    b"DRSE": ("DRS Enabled", None),
    b"DRSD": ("DRS Disabled", _EVENT_DRS_DISABLED),
    b"TMPT": ("Team Mate In Pits", _EVENT_TEAMMATE_IN_PITS),
    b"CHQF": ("Chequered Flag", None),
    b"RCWN": ("Race Winner", _EVENT_RACE_WINNER),
    b"PENA": ("Penalty Issued", _EVENT_PENALTY),
    b"SPTP": ("Speed Trap Triggered", _EVENT_SPEED_TRAP),
    b"STLG": ("Start Lights", _EVENT_START_LIGHTS),
    b"LGOT": ("Lights Out", None),
    b"DTSV": ("Drive Through Penalty Served", _EVENT_DRIVE_THROUGH_SERVED),
    b"SGSV": ("Stop-Go Penalty Served", _EVENT_STOP_GO_SERVED),
    b"FLBK": ("Flashback", _EVENT_FLASHBACK),
    b"BUTN": ("Button Status", _EVENT_BUTTON_STATUS),
    b"RDFL": ("Red Flag", None),
    b"OVTK": ("Overtake", _EVENT_OVERTAKE),
    b"SCAR": ("Safety Car", _EVENT_SAFETY_CAR),
    b"COLL": ("Collision", _EVENT_COLLISION),
}

#: Mapping of the 21 format-2025 event codes to their English workbook names.
EVENT_NAMES: Final[Mapping[str, str]] = MappingProxyType(
    {code.decode("ascii"): name for code, (name, _spec) in _EVENT_DEFINITIONS.items()}
)

_EVENT_DETAIL_SIZE: Final[int] = 12
_EVENT_PAYLOAD_SIZE: Final[int] = 4 + _EVENT_DETAIL_SIZE  # code + union


# --------------------------------------------------------------------------- #
# Packet parsers: each takes the payload *after* the 29-byte header
# --------------------------------------------------------------------------- #


def _parse_motion(payload: Any) -> dict[str, Any]:
    return {"car_motion": _CAR_MOTION.unpack_many_from(payload, CAR_COUNT)}


def _parse_session(payload: Any) -> dict[str, Any]:
    """Decode PacketSessionData in true wire order (see module docstring)."""
    data: dict[str, Any] = {}
    offset = 0

    data.update(_SESSION_PREFIX.unpack_from(payload, offset))
    offset += _SESSION_PREFIX.size

    data["marshal_zones"] = _MARSHAL_ZONE.unpack_many_from(payload, _MARSHAL_ZONE_CAPACITY, offset)
    offset += _MARSHAL_ZONE_CAPACITY * _MARSHAL_ZONE.size

    data.update(_SESSION_MIDDLE.unpack_from(payload, offset))
    offset += _SESSION_MIDDLE.size

    data["weather_forecast"] = _WEATHER_FORECAST_SAMPLE.unpack_many_from(
        payload, _WEATHER_FORECAST_CAPACITY, offset
    )
    offset += _WEATHER_FORECAST_CAPACITY * _WEATHER_FORECAST_SAMPLE.size

    data.update(_SESSION_SUFFIX.unpack_from(payload, offset))
    offset += _SESSION_SUFFIX.size
    if offset != _SESSION_PAYLOAD_SIZE:
        raise RuntimeError("internal PacketSessionData decoder consumed wrong byte count")

    # Raw field-name alias for callers that follow the workbook wire names.
    data["m_weekendStructure"] = data["weekend_structure"]
    return data


def _parse_lap_data(payload: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"lap_data": _LAP_DATA.unpack_many_from(payload, CAR_COUNT)}
    data.update(_LAP_DATA_TAIL.unpack_from(payload, CAR_COUNT * _LAP_DATA.size))
    return data


def _parse_event(payload: Any) -> dict[str, Any]:
    code_bytes = bytes(payload[:4])
    code = code_bytes.decode("ascii", errors="replace")
    definition = _EVENT_DEFINITIONS.get(code_bytes)
    if definition is None:
        return {
            "event_code": code,
            "event_name": "Unknown",
            "details": {},
            "raw": bytes(payload[4:_EVENT_PAYLOAD_SIZE]).hex(),
            "raw_event_code": code_bytes.hex(),
        }
    event_name, spec = definition
    details = spec.unpack_from(payload, 4) if spec is not None else {}
    return {"event_code": code, "event_name": event_name, "details": details}


def _parse_participants(payload: Any) -> dict[str, Any]:
    data: dict[str, Any] = _PARTICIPANTS_HEAD.unpack_from(payload, 0)
    participants: list[dict[str, Any]] = []
    colour_offset = _PARTICIPANT_PREFIX.size
    for index in range(CAR_COUNT):
        base = _PARTICIPANTS_HEAD.size + index * _PARTICIPANT_STRIDE
        participant = _PARTICIPANT_PREFIX.unpack_from(payload, base)
        participant["m_liveryColours"] = _LIVERY_COLOUR.unpack_many_from(
            payload, _LIVERY_COLOUR_COUNT, base + colour_offset
        )
        participants.append(participant)
    data["participants"] = participants
    return data


def _parse_car_setups(payload: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"car_setups": _CAR_SETUP.unpack_many_from(payload, CAR_COUNT)}
    data.update(_CAR_SETUPS_TAIL.unpack_from(payload, CAR_COUNT * _CAR_SETUP.size))
    return data


def _parse_car_telemetry(payload: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"car_telemetry": _CAR_TELEMETRY.unpack_many_from(payload, CAR_COUNT)}
    data.update(_CAR_TELEMETRY_TAIL.unpack_from(payload, CAR_COUNT * _CAR_TELEMETRY.size))
    return data


def _parse_car_status(payload: Any) -> dict[str, Any]:
    return {"car_status": _CAR_STATUS.unpack_many_from(payload, CAR_COUNT)}


def _parse_final_classification(payload: Any) -> dict[str, Any]:
    data: dict[str, Any] = _FINAL_CLASSIFICATION_HEAD.unpack_from(payload, 0)
    data["classification"] = _FINAL_CLASSIFICATION.unpack_many_from(
        payload, CAR_COUNT, _FINAL_CLASSIFICATION_HEAD.size
    )
    return data


def _parse_lobby_info(payload: Any) -> dict[str, Any]:
    data: dict[str, Any] = _LOBBY_INFO_HEAD.unpack_from(payload, 0)
    data["lobby_players"] = _LOBBY_PLAYER.unpack_many_from(
        payload, CAR_COUNT, _LOBBY_INFO_HEAD.size
    )
    return data


def _parse_car_damage(payload: Any) -> dict[str, Any]:
    return {"car_damage": _CAR_DAMAGE.unpack_many_from(payload, CAR_COUNT)}


def _parse_session_history(payload: Any) -> dict[str, Any]:
    data: dict[str, Any] = _SESSION_HISTORY_PREFIX.unpack_from(payload, 0)
    offset = _SESSION_HISTORY_PREFIX.size
    data["lap_times"] = _LAP_HISTORY.unpack_many_from(payload, _LAP_HISTORY_CAPACITY, offset)
    offset += _LAP_HISTORY_CAPACITY * _LAP_HISTORY.size
    data["tyre_stints"] = _TYRE_STINT_HISTORY.unpack_many_from(
        payload, _TYRE_STINT_CAPACITY, offset
    )
    return data


def _parse_tyre_sets(payload: Any) -> dict[str, Any]:
    data: dict[str, Any] = _TYRE_SETS_PREFIX.unpack_from(payload, 0)
    data["tyre_sets"] = _TYRE_SET.unpack_many_from(
        payload, _TYRE_SET_CAPACITY, _TYRE_SETS_PREFIX.size
    )
    return data


def _parse_motion_ex(payload: Any) -> dict[str, Any]:
    return _MOTION_EX.unpack_from(payload, 0)


def _parse_time_trial(payload: Any) -> dict[str, Any]:
    return {"time_trial": _TIME_TRIAL_SET.unpack_many_from(payload, _TIME_TRIAL_SET_COUNT, 0)}


def _parse_lap_positions(payload: Any) -> dict[str, Any]:
    data = _LAP_POSITIONS.unpack_from(payload, 0)
    flat_positions: list[int] = data["m_positionForVehicleIdx"]
    data["m_positionForVehicleIdx"] = [
        flat_positions[row * _LAP_POSITIONS_COLUMNS : (row + 1) * _LAP_POSITIONS_COLUMNS]
        for row in range(_LAP_POSITIONS_ROWS)
    ]
    return data


_PacketParser = Callable[[Any], dict[str, Any]]

# Indexed by packet ID 0..15.  Session and Event consume the full payload too,
# but are validated against PACKET_SIZES in parse_packet before dispatch.
_PACKET_PARSERS: Final[tuple[_PacketParser, ...]] = (
    _parse_motion,                 # 0
    _parse_session,                # 1
    _parse_lap_data,               # 2
    _parse_event,                  # 3
    _parse_participants,           # 4
    _parse_car_setups,             # 5
    _parse_car_telemetry,          # 6
    _parse_car_status,             # 7
    _parse_final_classification,   # 8
    _parse_lobby_info,             # 9
    _parse_car_damage,             # 10
    _parse_session_history,        # 11
    _parse_tyre_sets,              # 12
    _parse_motion_ex,              # 13
    _parse_time_trial,             # 14
    _parse_lap_positions,          # 15
)

if len(_PACKET_PARSERS) != len(PACKET_SIZES) or len(_PACKET_PARSERS) != len(PACKET_NAMES):
    raise RuntimeError("internal packet table length mismatch")


# --------------------------------------------------------------------------- #
# Public entry points
# --------------------------------------------------------------------------- #


def _as_byte_view(data: Any) -> bytes | bytearray | memoryview:
    """Return a byte-oriented view of ``data`` or raise TelemetryParseError."""
    if isinstance(data, (bytes, bytearray)):
        return data
    if isinstance(data, memoryview):
        try:
            return data.cast("B")
        except (TypeError, ValueError) as exc:
            raise TelemetryParseError(
                "memoryview must be C-contiguous and byte-addressable"
            ) from exc
    raise TelemetryParseError(f"expected bytes-like input, got {type(data).__name__}")


def parse_header(data: BytesLike) -> dict[str, Any] | None:
    """Decode the 29-byte ``PacketHeader`` from ``data``.

    Returns a fresh dict of the twelve raw ``m_*`` header fields, or ``None``
    when ``data`` is not bytes-like or carries fewer than 29 bytes.  No format
    or packet-type validation is performed here; use :func:`parse_packet` for
    full datagram validation/decoding.
    """
    try:
        view = _as_byte_view(data)
    except TelemetryParseError:
        return None
    if len(view) < HEADER_SIZE:
        return None
    return _HEADER.unpack_from(view, 0)


def _parse_packet_impl(data: Any) -> dict[str, Any]:
    """Validating decoder; raises TelemetryParseError for any invalid input."""
    view = _as_byte_view(data)
    length = len(view)
    if length < HEADER_SIZE:
        raise TelemetryParseError(f"truncated header: {length} bytes received, need {HEADER_SIZE}")

    header = _HEADER.unpack_from(view, 0)

    packet_format = header["m_packetFormat"]
    if packet_format != FORMAT_2025:
        raise TelemetryParseError(f"unsupported packet format {packet_format}; only format 2025 is supported")

    packet_id = header["m_packetId"]
    if not 0 <= packet_id < len(PACKET_SIZES):
        raise TelemetryParseError(f"unknown packet id {packet_id}; expected 0..15")

    expected = PACKET_SIZES[packet_id]
    if length != expected:
        raise TelemetryParseError(
            f"{PACKET_NAMES[packet_id]} packet (id {packet_id}) must be {expected} bytes, got {length}"
        )

    payload = view[HEADER_SIZE:]
    data_dict = _PACKET_PARSERS[packet_id](payload)
    return {
        "header": header,
        "packet_id": packet_id,
        "packet_name": PACKET_NAMES[packet_id],
        "data": data_dict,
    }


def parse_packet(data: BytesLike, *, strict: bool = False) -> dict[str, Any] | None:
    """Parse one F1 25 format-2025 UDP datagram.

    Args:
        data: The raw datagram as ``bytes``, ``bytearray`` or a C-contiguous
            ``memoryview``.  The buffer is only read, never retained or
            modified.
        strict: When ``False`` (default) any invalid input yields ``None``.
            When ``True`` invalid input raises :class:`TelemetryParseError`
            with the concrete reason (unsupported format, unknown packet ID,
            truncated/oversized datagram, ...).

    Returns:
        ``None`` for invalid input (non-strict mode), otherwise a fresh
        ``{"header", "packet_id", "packet_name", "data"}`` dictionary exactly
        as documented in the module docstring.

    Notes:
        This function is stateless and thread-safe.  It never raises for bad
        *data* in the default mode; ``struct.error`` would only indicate an
        internal layout bug and is not expected.
    """
    if strict:
        return _parse_packet_impl(data)
    try:
        return _parse_packet_impl(data)
    except TelemetryParseError:
        return None
