"""Minimalny dekoder GTFS-Realtime (TripUpdates) bez zależności protobuf.

Czysty moduł Pythona (bez importów Home Assistant). Obsługuje tylko pola,
których potrzebujemy (numery pól wg gtfs-realtime.proto):

FeedMessage:      1 header (3 timestamp), 2 entity
FeedEntity:       1 id, 3 trip_update
TripUpdate:       1 trip, 2 stop_time_update, 4 timestamp, 5 delay
TripDescriptor:   1 trip_id, 3 start_date, 4 schedule_relationship (3 = CANCELED), 5 route_id
StopTimeUpdate:   1 stop_sequence, 2 arrival, 3 departure, 4 stop_id, 5 schedule_relationship (1 = SKIPPED)
StopTimeEvent:    1 delay, 2 time
"""

from __future__ import annotations

TRIP_CANCELED = 3
STOP_SKIPPED = 1

_U64 = 1 << 64
_S64 = 1 << 63


class DecodeError(ValueError):
    """Uszkodzony komunikat protobuf."""


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if pos >= len(buf):
            raise DecodeError("Ucięty varint")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if byte < 0x80:
            return result, pos
        shift += 7
        if shift > 70:
            raise DecodeError("Za długi varint")


def _signed(value: int) -> int:
    """int32/int64 zakodowane jako varint (liczby ujemne w kodzie U2 na 64 bitach)."""
    value &= _U64 - 1
    return value - _U64 if value >= _S64 else value


def iter_fields(buf: bytes):
    """Generator (numer_pola, typ, wartość) dla jednego poziomu komunikatu."""
    pos = 0
    end = len(buf)
    while pos < end:
        key, pos = _varint(buf, pos)
        field, wire = key >> 3, key & 7
        if wire == 0:
            value, pos = _varint(buf, pos)
        elif wire == 2:
            length, pos = _varint(buf, pos)
            if pos + length > end:
                raise DecodeError("Ucięte pole")
            value = buf[pos:pos + length]
            pos += length
        elif wire == 1:
            value = buf[pos:pos + 8]
            pos += 8
        elif wire == 5:
            value = buf[pos:pos + 4]
            pos += 4
        else:
            raise DecodeError(f"Nieobsługiwany typ pola {wire}")
        yield field, wire, value


def _event(buf: bytes) -> tuple[int | None, int | None]:
    """StopTimeEvent -> (time, delay). time=0 traktujemy jak brak."""
    time_value = None
    delay = None
    for field, wire, value in iter_fields(buf):
        if wire != 0:
            continue
        if field == 1:
            delay = _signed(value)
        elif field == 2:
            time_value = _signed(value) or None
    return time_value, delay


def _stop_time_update(buf: bytes) -> tuple:
    """-> (stop_sequence, stop_id, time, delay, skipped)."""
    seq = None
    stop_id = None
    arr = (None, None)
    dep = (None, None)
    skipped = False
    for field, wire, value in iter_fields(buf):
        if field == 1 and wire == 0:
            seq = value
        elif field == 4 and wire == 2:
            stop_id = value.decode("utf-8", "replace")
        elif field == 2 and wire == 2:
            arr = _event(value)
        elif field == 3 and wire == 2:
            dep = _event(value)
        elif field == 5 and wire == 0:
            skipped = value == STOP_SKIPPED
    # Odjazd ma pierwszeństwo przed przyjazdem
    time_value = dep[0] if dep[0] is not None else arr[0]
    delay = dep[1] if dep[1] is not None else arr[1]
    return seq, stop_id, time_value, delay, skipped


def _trip_update(buf: bytes, wanted: set[str] | None) -> tuple[str, dict] | None:
    trip_id = None
    start_date = None
    canceled = False
    trip_delay = None
    updates_raw: list[bytes] = []
    for field, wire, value in iter_fields(buf):
        if field == 1 and wire == 2:
            for f2, w2, v2 in iter_fields(value):
                if f2 == 1 and w2 == 2:
                    trip_id = v2.decode("utf-8", "replace")
                elif f2 == 3 and w2 == 2:
                    start_date = v2.decode("ascii", "replace")
                elif f2 == 4 and w2 == 0:
                    canceled = v2 == TRIP_CANCELED
            if trip_id is not None and wanted is not None and trip_id not in wanted:
                return None  # kurs nas nie dotyczy - nie dekodujemy reszty
        elif field == 2 and wire == 2:
            updates_raw.append(value)
        elif field == 5 and wire == 0:
            trip_delay = _signed(value)
    if trip_id is None or (wanted is not None and trip_id not in wanted):
        return None
    return trip_id, {
        "canceled": canceled,
        "start_date": start_date,
        "delay": trip_delay,
        "updates": [_stop_time_update(raw) for raw in updates_raw],
    }


def parse_trip_updates(data: bytes, wanted: set[str] | None = None) -> tuple[int | None, dict[str, dict]]:
    """Dekoduje FeedMessage z TripUpdates.

    Zwraca (timestamp_nagłówka, {trip_id: {canceled, start_date, delay, updates}}),
    gdzie updates to lista krotek (stop_sequence, stop_id, time, delay, skipped).
    `wanted` - opcjonalny zbiór trip_id, tylko te są dekodowane w całości.
    """
    timestamp = None
    trips: dict[str, dict] = {}
    for field, wire, value in iter_fields(data):
        if field == 1 and wire == 2:
            for f2, w2, v2 in iter_fields(value):
                if f2 == 3 and w2 == 0:
                    timestamp = v2
        elif field == 2 and wire == 2:
            for f2, w2, v2 in iter_fields(value):
                if f2 == 3 and w2 == 2:
                    parsed = _trip_update(v2, wanted)
                    if parsed:
                        trips[parsed[0]] = parsed[1]
    return timestamp, trips
