"""F1 25 (format 2025) UDP telemetry ingestion for GRIDMIND.

Public parser surface (see :mod:`pitwall.telemetry.parser` for the complete
return-value schema and error contract):

* :func:`parse_packet` -- decode one datagram, ``None`` on invalid input
  (or ``strict=True`` to raise :class:`TelemetryParseError`).
* :func:`parse_header` -- decode only the 29-byte ``PacketHeader``.
* :class:`PacketId`, :data:`PACKET_NAMES`, :data:`PACKET_SIZES`,
  :data:`EVENT_NAMES`, :data:`FORMAT_2025`, :data:`HEADER_SIZE` -- constants.
"""

from .parser import (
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
