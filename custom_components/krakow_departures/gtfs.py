"""Parsowanie statycznego rozkładu GTFS ZTP Kraków.

Czysty moduł Pythona (bez importów Home Assistant) - da się go testować
samodzielnie. Wszystkie funkcje są blokujące i w HA uruchamiane w executorze.

Paczki ZTP Kraków (https://gtfs.ztp.krakow.pl/, licencja CC BY 4.0):
  T - tramwaje MPK, A - autobusy MPK, M - autobusy Mobilis.
stop_id mogą się powtarzać między paczkami, dlatego klucz to zawsze (feed, stop_id).
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import unicodedata
import zipfile
from datetime import date, timedelta

BASE_URL = "https://gtfs.ztp.krakow.pl/"

FEEDS: dict[str, dict[str, str]] = {
    "T": {
        "zip": "GTFS_KRK_T.zip",
        "rt": "TripUpdates_T.pb",
        "kind": "tram",
    },
    "A": {
        "zip": "GTFS_KRK_A.zip",
        "rt": "TripUpdates_A.pb",
        "kind": "bus",
    },
    "M": {
        "zip": "GTFS_KRK_M.zip",
        "rt": "TripUpdates_M.pb",
        "kind": "bus",
    },
}

KIND_TRAM = "tram"
KIND_BUS = "bus"

# Wersja formatu plików JSON zapisywanych na dysk
INDEX_VERSION = 1
SCHEDULE_VERSION = 1

# Ile dni wstecz zachowujemy daty serwisów (kursy po północy z poprzedniego dnia)
KEEP_PAST_DAYS = 2

_POLISH = str.maketrans({"ł": "l", "Ł": "l"})


def zip_url(feed: str) -> str:
    return BASE_URL + FEEDS[feed]["zip"]


def rt_url(feed: str) -> str:
    return BASE_URL + FEEDS[feed]["rt"]


def normalize(text: str) -> str:
    """Małe litery, bez polskich znaków i interpunkcji ("Sudół" -> "sudol")."""
    text = (text or "").translate(_POLISH)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[^0-9a-z]+", " ", text.lower())
    return text.strip()


def route_kind(route_type: str, feed: str) -> str:
    """Typ pojazdu: tramwaj (0 / 900-906) albo autobus."""
    try:
        rtype = int(route_type)
    except (TypeError, ValueError):
        return FEEDS[feed]["kind"]
    if rtype == 0 or 900 <= rtype <= 906:
        return KIND_TRAM
    return KIND_BUS


def parse_gtfs_time(value: str) -> int | None:
    """'25:13:00' -> liczba sekund od północy dnia serwisu (może być > 86400)."""
    if not value:
        return None
    parts = value.strip().split(":")
    if len(parts) != 3:
        return None
    try:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    except ValueError:
        return None


def _open_csv(zf: zipfile.ZipFile, name: str):
    """Strumieniowy czytnik CSV z pliku w zipie (bez rozpakowywania na dysk)."""
    raw = zf.open(name)
    text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
    reader = csv.reader(text)
    header = next(reader, [])
    cols = {name.strip(): idx for idx, name in enumerate(header)}
    return text, reader, cols


def _col(row: list[str], idx: int | None) -> str:
    if idx is None or idx >= len(row):
        return ""
    return row[idx].strip()


def feed_version(zf: zipfile.ZipFile) -> str:
    """Wersja paczki z feed_info.txt (albo data modyfikacji stop_times)."""
    try:
        text, reader, cols = _open_csv(zf, "feed_info.txt")
        with text:
            row = next(reader, None)
            version = _col(row or [], cols.get("feed_version"))
            if version:
                return version
    except KeyError:
        pass
    info = zf.getinfo("stop_times.txt")
    return "%04d%02d%02d%02d%02d" % info.date_time[:5]


# ─────────────────────────────────────────────
#  Indeks przystanków (do wyszukiwarki w config flow)
# ─────────────────────────────────────────────


def read_stops(zip_path: str, feed: str) -> list[dict]:
    """Lista słupków z stops.txt jednej paczki."""
    stops: list[dict] = []
    with zipfile.ZipFile(zip_path) as zf:
        text, reader, cols = _open_csv(zf, "stops.txt")
        with text:
            for row in reader:
                location_type = _col(row, cols.get("location_type"))
                if location_type not in ("", "0"):
                    continue
                stop_id = _col(row, cols.get("stop_id"))
                code = _col(row, cols.get("stop_code"))
                name = _col(row, cols.get("stop_name"))
                if not stop_id or not name:
                    continue
                if "-" in code:
                    group, _, suffix = code.partition("-")
                else:
                    group, suffix = code or normalize(name).replace(" ", "_"), ""
                platform = (
                    _col(row, cols.get("platform_code"))
                    or _col(row, cols.get("stop_desc"))
                    or suffix
                )
                stops.append(
                    {
                        "feed": feed,
                        "stop_id": stop_id,
                        "group": group,
                        "name": name,
                        "code": code,
                        "platform": platform,
                    }
                )
    return stops


def build_stop_index(zip_paths: dict[str, str]) -> dict:
    """Indeks grup przystanków ze wszystkich paczek.

    Grupa = prefiks stop_code (np. 802 = Rondo Mogilskie), słupki = sufiks / stop_desc.
    Ten sam słupek może występować w kilku paczkach (tramwaj i autobus).
    """
    groups: dict[str, dict] = {}
    for feed, path in zip_paths.items():
        for stop in read_stops(path, feed):
            group = groups.setdefault(
                stop["group"], {"name": stop["name"], "platforms": {}}
            )
            platform = group["platforms"].setdefault(stop["platform"], [])
            platform.append([stop["feed"], stop["stop_id"]])
    for group in groups.values():
        group["platforms"] = dict(sorted(group["platforms"].items()))
    return {"version": INDEX_VERSION, "groups": groups}


def group_kinds(group: dict) -> list[str]:
    """Typy pojazdów obsługujące grupę (wg paczek, w których występuje)."""
    kinds = {
        FEEDS[feed]["kind"]
        for refs in group["platforms"].values()
        for feed, _stop_id in refs
    }
    return [k for k in (KIND_TRAM, KIND_BUS) if k in kinds]


def search_stops(index: dict, query: str, limit: int = 50) -> list[tuple[str, dict]]:
    """Szuka grup przystanków po nazwie (bez wielkości liter i polskich znaków)."""
    tokens = normalize(query).split()
    if not tokens:
        return []
    found: list[tuple[int, str, str, dict]] = []
    for group_id, group in index.get("groups", {}).items():
        name = normalize(group["name"])
        words = name.split()
        if not all(token in name for token in tokens):
            continue
        if name.startswith(tokens[0]):
            rank = 0
        elif any(word.startswith(tokens[0]) for word in words):
            rank = 1
        else:
            rank = 2
        found.append((rank, name, group_id, group))
    found.sort(key=lambda item: (item[0], item[1]))
    return [(group_id, group) for _rank, _name, group_id, group in found[:limit]]


# ─────────────────────────────────────────────
#  Rozkład dla wybranych słupków
# ─────────────────────────────────────────────


def _service_dates(zf: zipfile.ZipFile, service_ids: set[str], since: date) -> dict[str, list[str]]:
    """Aktywne daty serwisów: calendar.txt (dni tygodnia) + calendar_dates.txt (wyjątki)."""
    active: dict[str, set[str]] = {sid: set() for sid in service_ids}
    day_cols = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

    try:
        text, reader, cols = _open_csv(zf, "calendar.txt")
    except KeyError:
        text = None
    if text is not None:
        with text:
            for row in reader:
                sid = _col(row, cols.get("service_id"))
                if sid not in active:
                    continue
                weekdays = [_col(row, cols.get(d)) == "1" for d in day_cols]
                if not any(weekdays):
                    continue  # ZTP: same zera - daty wynikają z calendar_dates.txt
                try:
                    start = date(*_ymd(_col(row, cols.get("start_date"))))
                    end = date(*_ymd(_col(row, cols.get("end_date"))))
                except (TypeError, ValueError):
                    continue
                day = max(start, since)
                while day <= end:
                    if weekdays[day.weekday()]:
                        active[sid].add(day.strftime("%Y%m%d"))
                    day += timedelta(days=1)

    try:
        text, reader, cols = _open_csv(zf, "calendar_dates.txt")
    except KeyError:
        text = None
    if text is not None:
        since_str = since.strftime("%Y%m%d")
        with text:
            for row in reader:
                sid = _col(row, cols.get("service_id"))
                if sid not in active:
                    continue
                day = _col(row, cols.get("date"))
                if day < since_str:
                    continue
                kind = _col(row, cols.get("exception_type"))
                if kind == "1":
                    active[sid].add(day)
                elif kind == "2":
                    active[sid].discard(day)

    return {sid: sorted(days) for sid, days in active.items() if days}


def _ymd(value: str) -> tuple[int, int, int]:
    return int(value[:4]), int(value[4:6]), int(value[6:8])


def extract_schedule(
    zip_path: str,
    feed: str,
    stop_ids: set[str],
    today: date | None = None,
) -> dict:
    """Wyciąga z paczki rozkład tylko dla podanych stop_id - jedno przejście po stop_times.

    Wynik (kompaktowy, do zapisu jako JSON):
      trips:    {trip_id: [linia, typ, kierunek, service_id]}
      services: {service_id: ["YYYYMMDD", ...]}
      stops:    {stop_id: [[trip_id, sekundy_od_północy, stop_sequence, stop_headsign], ...]}
    Pomija odjazdy, w których nie można wsiąść (pickup_type=1, ostatni przystanek kursu).
    """
    today = today or date.today()
    since = today - timedelta(days=KEEP_PAST_DAYS)
    stop_ids = set(stop_ids)
    rows_by_stop: dict[str, list[list]] = {sid: [] for sid in stop_ids}
    max_seq: dict[str, int] = {}

    with zipfile.ZipFile(zip_path) as zf:
        version = feed_version(zf)

        # 1. stop_times - strumieniowo, zostawiamy tylko wiersze naszych słupków
        text, reader, cols = _open_csv(zf, "stop_times.txt")
        i_trip = cols["trip_id"]
        i_stop = cols["stop_id"]
        i_seq = cols["stop_sequence"]
        i_dep = cols.get("departure_time")
        i_arr = cols.get("arrival_time")
        i_pick = cols.get("pickup_type")
        i_head = cols.get("stop_headsign")
        with text:
            for row in reader:
                trip_id = row[i_trip]
                stop_id = row[i_stop]
                if stop_id in rows_by_stop:
                    seconds = parse_gtfs_time(_col(row, i_dep)) or parse_gtfs_time(_col(row, i_arr))
                    try:
                        seq = int(row[i_seq])
                    except ValueError:
                        continue
                    if seconds is None:
                        continue
                    if seq > max_seq.get(trip_id, -1):
                        max_seq[trip_id] = seq
                    if _col(row, i_pick) == "1":
                        continue
                    rows_by_stop[stop_id].append(
                        [trip_id, seconds, seq, _col(row, i_head) or None]
                    )
                elif trip_id in max_seq:
                    # Śledzimy ostatni przystanek kursów, które nas dotyczą
                    try:
                        seq = int(row[i_seq])
                    except ValueError:
                        continue
                    if seq > max_seq[trip_id]:
                        max_seq[trip_id] = seq

        # Odjazd z ostatniego przystanku kursu = przyjazd na pętlę, pomijamy
        for stop_id, rows in rows_by_stop.items():
            rows_by_stop[stop_id] = [r for r in rows if r[2] < max_seq.get(r[0], 0)]
        wanted_trips = {r[0] for rows in rows_by_stop.values() for r in rows}
        del max_seq

        # 2. routes
        routes: dict[str, tuple[str, str]] = {}
        text, reader, cols = _open_csv(zf, "routes.txt")
        with text:
            for row in reader:
                route_id = _col(row, cols.get("route_id"))
                short = _col(row, cols.get("route_short_name")) or _col(row, cols.get("route_long_name"))
                routes[route_id] = (short or route_id, route_kind(_col(row, cols.get("route_type")), feed))

        # 3. trips - tylko potrzebne kursy
        trips: dict[str, list] = {}
        text, reader, cols = _open_csv(zf, "trips.txt")
        i_trip = cols["trip_id"]
        with text:
            for row in reader:
                trip_id = row[i_trip]
                if trip_id not in wanted_trips:
                    continue
                short, kind = routes.get(_col(row, cols.get("route_id")), ("?", FEEDS[feed]["kind"]))
                trips[trip_id] = [
                    short,
                    kind,
                    _col(row, cols.get("trip_headsign")),
                    _col(row, cols.get("service_id")),
                ]

        # 4. kalendarz - odrzucamy serwisy, które już nie kursują
        services = _service_dates(zf, {t[3] for t in trips.values()}, since)

    trips = {tid: t for tid, t in trips.items() if t[3] in services}
    stops: dict[str, list[list]] = {}
    for stop_id, rows in rows_by_stop.items():
        kept = [r for r in rows if r[0] in trips]
        kept.sort(key=lambda r: r[1])
        stops[stop_id] = kept

    return {
        "version": SCHEDULE_VERSION,
        "feed": feed,
        "feed_version": version,
        "generated": today.isoformat(),
        "stop_ids": sorted(stop_ids),
        "trips": trips,
        "services": services,
        "stops": stops,
    }


def merge_schedules(base: dict | None, extra: dict) -> dict:
    """Dokleja rozkład nowych słupków do istniejącego (ta sama wersja paczki)."""
    if not base or base.get("feed_version") != extra.get("feed_version"):
        return extra
    merged = dict(base)
    merged["stop_ids"] = sorted(set(base.get("stop_ids", [])) | set(extra.get("stop_ids", [])))
    merged["trips"] = {**base.get("trips", {}), **extra.get("trips", {})}
    services = {sid: list(days) for sid, days in base.get("services", {}).items()}
    for sid, days in extra.get("services", {}).items():
        services[sid] = sorted(set(services.get(sid, [])) | set(days))
    merged["services"] = services
    merged["stops"] = {**base.get("stops", {}), **extra.get("stops", {})}
    return merged


def lines_at_stops(schedule: dict, stop_ids) -> set[str]:
    """Linie zatrzymujące się na podanych słupkach."""
    trips = schedule.get("trips", {})
    lines: set[str] = set()
    for stop_id in stop_ids:
        for row in schedule.get("stops", {}).get(stop_id, []):
            trip = trips.get(row[0])
            if trip:
                lines.add(trip[0])
    return lines


# ─────────────────────────────────────────────
#  Zapis / odczyt JSON
# ─────────────────────────────────────────────


def save_json(path: str, data) -> None:
    """Atomowy zapis kompaktowego JSON-a."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def load_json(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def read_feed_version(zip_path: str) -> str | None:
    """Wersja paczki zapisanej na dysku (None, gdy pliku brak lub jest uszkodzony)."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            return feed_version(zf)
    except (OSError, zipfile.BadZipFile, KeyError):
        return None
