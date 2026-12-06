"""Łączenie rozkładu GTFS z danymi GTFS-RT w listę najbliższych odjazdów.

Czysty moduł Pythona (bez importów Home Assistant).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, tzinfo

# Kurs bez danych na żywo, którego planowy odjazd minął, uznajemy za odjechany
PAST_GRACE = 30
# Jak daleko wstecz szukać kursów, które mogą być opóźnione (sekundy)
DELAY_LOOKBACK = 60 * 60
# Dane RT, których czas różni się od planu bardziej niż to, dotyczą innego dnia kursu
MAX_RT_SHIFT = 3 * 3600


def prepare_schedule(raw: dict) -> dict:
    """Zamienia listy dat serwisów na zbiory (szybkie sprawdzanie aktywności)."""
    prepared = dict(raw)
    prepared["service_sets"] = {sid: set(days) for sid, days in raw.get("services", {}).items()}
    return prepared


def service_day_start(day: date, tz: tzinfo) -> float:
    """Początek dnia serwisu wg GTFS: południe minus 12 h (poprawnie przy zmianie czasu)."""
    noon = datetime(day.year, day.month, day.day, 12, 0, tzinfo=tz)
    return noon.timestamp() - 12 * 3600


def _rt_for_stop(trip_rt: dict, stop_id: str, seq: int, scheduled: float) -> tuple[float | None, bool, bool]:
    """Oczekiwany czas odjazdu dla przystanku na podstawie TripUpdate.

    Zwraca (oczekiwany_epoch | None, odwołany, czy_są_dane_rt).
    """
    if trip_rt.get("canceled"):
        return None, True, True
    updates = trip_rt.get("updates") or []

    for u_seq, u_stop, u_time, u_delay, u_skipped in updates:
        if u_stop is not None and u_stop != stop_id:
            continue
        if u_stop is None and u_seq != seq:
            continue
        if u_seq is not None and u_stop is not None and u_seq != seq:
            continue
        if u_skipped:
            return None, True, True
        if u_time:
            return float(u_time), False, True
        if u_delay is not None:
            return scheduled + u_delay, False, True
        break

    # Brak wpisu dla naszego przystanku - propagujemy ostatnie znane opóźnienie
    # z wcześniejszego przystanku kursu (zgodnie ze specyfikacją GTFS-RT)
    best_seq = -1
    best_delay = None
    for u_seq, _u_stop, _u_time, u_delay, _u_skipped in updates:
        if u_seq is not None and u_delay is not None and best_seq < u_seq < seq:
            best_seq = u_seq
            best_delay = u_delay
    if best_delay is not None:
        return scheduled + best_delay, False, True
    if trip_rt.get("delay") is not None:
        return scheduled + trip_rt["delay"], False, True
    return None, False, False


def compute_departures(
    schedules: dict[str, dict],
    platforms: list[tuple[str, str, str]],
    realtime: dict[str, dict | None],
    now: datetime,
    tz: tzinfo,
    horizon_minutes: int = 90,
    limit: int | None = None,
    lines: set[str] | None = None,
    kinds: set[str] | None = None,
) -> list[dict]:
    """Lista odjazdów z podanych słupków, posortowana po oczekiwanym czasie.

    schedules  - {feed: prepare_schedule(...)}
    platforms  - [(feed, stop_id, oznaczenie_słupka), ...]
    realtime   - {feed: {trip_id: trip_rt} albo None, gdy brak danych na żywo}
    now        - bieżący czas (aware)
    """
    now_ts = now.timestamp()
    until_ts = now_ts + horizon_minutes * 60
    today = now.astimezone(tz).date()
    days = [today - timedelta(days=1), today, today + timedelta(days=1)]
    day_starts = {d: service_day_start(d, tz) for d in days}
    day_keys = {d: d.strftime("%Y%m%d") for d in days}

    result: list[dict] = []
    for feed, stop_id, platform in platforms:
        schedule = schedules.get(feed)
        if not schedule:
            continue
        trips = schedule.get("trips", {})
        service_sets = schedule.get("service_sets", {})
        feed_rt = realtime.get(feed) or {}
        for trip_id, seconds, seq, stop_headsign in schedule.get("stops", {}).get(stop_id, []):
            trip = trips.get(trip_id)
            if not trip:
                continue
            line, kind, headsign, service_id = trip
            if lines and line not in lines:
                continue
            if kinds and kind not in kinds:
                continue
            active = service_sets.get(service_id)
            if not active:
                continue
            for day in days:
                scheduled = day_starts[day] + seconds
                if scheduled < now_ts - DELAY_LOOKBACK or scheduled > until_ts:
                    continue
                if day_keys[day] not in active:
                    continue

                expected = None
                canceled = False
                has_rt = False
                trip_rt = feed_rt.get(trip_id)
                if trip_rt and trip_rt.get("start_date") not in (None, "", day_keys[day]):
                    trip_rt = None  # aktualizacja dotyczy innego dnia kursu
                if trip_rt:
                    expected, canceled, has_rt = _rt_for_stop(trip_rt, stop_id, seq, scheduled)
                    if expected is not None and abs(expected - scheduled) > MAX_RT_SHIFT:
                        expected, canceled, has_rt = None, False, False

                if expected is None:
                    expected = scheduled  # brak RT albo kurs odwołany - czas z rozkładu
                if expected < now_ts - PAST_GRACE or expected > until_ts:
                    continue
                if not has_rt and scheduled < now_ts - PAST_GRACE:
                    continue

                delay_s = int(round(expected - scheduled)) if has_rt and not canceled else 0
                result.append(
                    {
                        "line": line,
                        "direction": stop_headsign or headsign,
                        "type": kind,
                        "platform": platform,
                        "scheduled": datetime.fromtimestamp(scheduled, tz).isoformat(),
                        "expected": datetime.fromtimestamp(expected, tz).isoformat(),
                        "delay": int(round(delay_s / 60)),
                        "minutes": max(0, int((expected - now_ts) // 60)),
                        "realtime": has_rt and not canceled,
                        "canceled": canceled,
                        "_ts": expected,
                        "_feed": feed,
                    }
                )

    result.sort(key=lambda dep: (dep["_ts"], dep["line"]))
    for dep in result:
        dep.pop("_ts", None)
        dep.pop("_feed", None)
    if limit is not None:
        result = result[:limit]
    return result
