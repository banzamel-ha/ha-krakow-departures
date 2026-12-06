"""Wspólny menedżer danych GTFS dla wszystkich wpisów integracji.

- pobiera paczki GTFS (zip) na dysk z If-Modified-Since / ETag,
- buduje indeks przystanków do wyszukiwarki,
- wyciąga rozkład tylko dla skonfigurowanych słupków (jedno przejście na paczkę dla wszystkich wpisów),
- pobiera i dekoduje GTFS-RT (jeden fetch na paczkę na cykl, wspólny dla wpisów).
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import date

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send

from . import gtfs, realtime
from .const import (
    DOMAIN,
    RT_CACHE_SECONDS,
    RT_MAX_AGE_SECONDS,
    SIGNAL_SCHEDULE_UPDATED,
    TYPE_BUS,
    TYPE_TRAM,
    entry_platforms,
    entry_types,
)
from .departures import prepare_schedule

_LOGGER = logging.getLogger(__name__)

DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=600, sock_read=60)
RT_TIMEOUT = aiohttp.ClientTimeout(total=15)
CHUNK = 64 * 1024


def _feed_wanted(feed: str, types: set[str]) -> bool:
    kind = gtfs.FEEDS[feed]["kind"]
    return (kind == TYPE_TRAM and TYPE_TRAM in types) or (kind == TYPE_BUS and TYPE_BUS in types)


def entry_needed(entry) -> dict[str, set[str]]:
    """Słupki wpisu pogrupowane po paczkach: {feed: {stop_id}}."""
    types = entry_types(entry)
    needed: dict[str, set[str]] = {}
    for feed, stop_id, _code in entry_platforms(entry):
        if _feed_wanted(feed, types):
            needed.setdefault(feed, set()).add(stop_id)
    return needed


class GtfsManager:
    """Pliki GTFS, indeks przystanków, rozkład i cache danych na żywo."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.session = async_get_clientsession(hass)
        self.directory = hass.config.path(".storage", DOMAIN)
        self.meta: dict[str, dict] = {}
        self.index: dict | None = None
        self.schedules: dict[str, dict] = {}
        self._schedule_lock = asyncio.Lock()
        self._index_lock = asyncio.Lock()
        self._download_locks = {feed: asyncio.Lock() for feed in gtfs.FEEDS}
        self._rt_locks = {feed: asyncio.Lock() for feed in gtfs.FEEDS}
        # feed -> (czas_pobrania_monotonic, timestamp_nagłówka, {trip_id: ...})
        self._rt_cache: dict[str, tuple[float, int | None, dict]] = {}
        self._rt_error_logged: set[str] = set()

    # ─────────── ścieżki ───────────

    def _path(self, name: str) -> str:
        return os.path.join(self.directory, name)

    def _zip_path(self, feed: str) -> str:
        return self._path(gtfs.FEEDS[feed]["zip"])

    # ─────────── start ───────────

    async def async_load(self) -> None:
        """Wczytuje z dysku metadane, indeks i zapisany rozkład."""

        def _load():
            os.makedirs(self.directory, exist_ok=True)
            meta = gtfs.load_json(self._path("meta.json")) or {}
            index = gtfs.load_json(self._path("stops_index.json"))
            if index and index.get("version") != gtfs.INDEX_VERSION:
                index = None
            schedules = {}
            for feed in gtfs.FEEDS:
                raw = gtfs.load_json(self._path(f"schedule_{feed}.json"))
                if raw and raw.get("version") == gtfs.SCHEDULE_VERSION:
                    schedules[feed] = prepare_schedule(raw)
            return meta, index, schedules

        self.meta, self.index, self.schedules = await self.hass.async_add_executor_job(_load)

    # ─────────── pobieranie paczek ───────────

    async def async_download(self, feed: str, check: bool = False) -> bool:
        """Pobiera paczkę, jeśli jej brak (albo check=True i serwer ma nowszą).

        Zwraca True, gdy plik na dysku się zmienił.
        """
        async with self._download_locks[feed]:
            path = self._zip_path(feed)
            exists = await self.hass.async_add_executor_job(os.path.isfile, path)
            if exists and not check:
                return False

            headers = {}
            meta = self.meta.get(feed, {})
            if exists:
                if meta.get("etag"):
                    headers["If-None-Match"] = meta["etag"]
                if meta.get("last_modified"):
                    headers["If-Modified-Since"] = meta["last_modified"]

            url = gtfs.zip_url(feed)
            tmp = path + ".part"
            async with self.session.get(url, headers=headers, timeout=DOWNLOAD_TIMEOUT) as resp:
                if resp.status == 304:
                    _LOGGER.debug("Paczka %s bez zmian", feed)
                    return False
                resp.raise_for_status()
                fh = await self.hass.async_add_executor_job(open, tmp, "wb")
                try:
                    async for chunk in resp.content.iter_chunked(CHUNK):
                        await self.hass.async_add_executor_job(fh.write, chunk)
                finally:
                    await self.hass.async_add_executor_job(fh.close)
                new_meta = {
                    "etag": resp.headers.get("ETag"),
                    "last_modified": resp.headers.get("Last-Modified"),
                    "downloaded": int(time.time()),
                }

            def _finish():
                os.replace(tmp, path)
                gtfs.save_json(self._path("meta.json"), {**self.meta, feed: new_meta})

            await self.hass.async_add_executor_job(_finish)
            self.meta[feed] = new_meta
            _LOGGER.info("Pobrano rozkład %s (%s)", feed, url)
            return True

    # ─────────── indeks przystanków ───────────

    async def async_ensure_index(self) -> dict:
        """Indeks przystanków (pobiera paczki przy pierwszym użyciu)."""
        async with self._index_lock:
            if self.index is None:
                for feed in gtfs.FEEDS:
                    await self.async_download(feed)
                await self._async_build_index()
            return self.index

    async def _async_build_index(self) -> None:
        paths = {feed: self._zip_path(feed) for feed in gtfs.FEEDS}

        def _build():
            index = gtfs.build_stop_index(paths)
            gtfs.save_json(self._path("stops_index.json"), index)
            return index

        self.index = await self.hass.async_add_executor_job(_build)

    # ─────────── rozkład ───────────

    def _all_needed(self) -> dict[str, set[str]]:
        """Suma słupków ze wszystkich wpisów (także jeszcze nie załadowanych)."""
        needed: dict[str, set[str]] = {}
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            for feed, stop_ids in entry_needed(entry).items():
                needed.setdefault(feed, set()).update(stop_ids)
        return needed

    def is_ready(self, needed: dict[str, set[str]]) -> bool:
        for feed, stop_ids in needed.items():
            schedule = self.schedules.get(feed)
            if not schedule or not stop_ids.issubset(schedule.get("stop_ids", ())):
                return False
        return True

    async def async_ensure_schedule(self) -> None:
        """Dociąga rozkład dla słupków, których jeszcze nie ma (dla wszystkich wpisów naraz)."""
        async with self._schedule_lock:
            needed = self._all_needed()
            changed = False
            for feed, stop_ids in needed.items():
                schedule = self.schedules.get(feed)
                have = set(schedule.get("stop_ids", ())) if schedule else set()
                missing = stop_ids - have
                if not missing:
                    continue
                await self.async_download(feed)
                await self._async_extract(feed, missing, schedule)
                changed = True
            if changed:
                async_dispatcher_send(self.hass, SIGNAL_SCHEDULE_UPDATED)

    async def _async_extract(self, feed: str, stop_ids: set[str], base: dict | None) -> None:
        """Parsuje paczkę w executorze; dokleja do istniejącego rozkładu, jeśli wersja paczki ta sama."""
        path = self._zip_path(feed)
        out = self._path(f"schedule_{feed}.json")

        def _extract():
            started = time.monotonic()
            todo = set(stop_ids)
            merge_base = None
            if base is not None:
                if gtfs.read_feed_version(path) == base.get("feed_version"):
                    merge_base = {k: v for k, v in base.items() if k != "service_sets"}
                else:
                    todo |= set(base.get("stop_ids", ()))  # nowa paczka - pełne przejście
            raw = gtfs.extract_schedule(path, feed, todo, date.today())
            if merge_base is not None:
                raw = gtfs.merge_schedules(merge_base, raw)
            gtfs.save_json(out, raw)
            _LOGGER.debug(
                "Rozkład %s: %d słupków w %.1f s", feed, len(todo), time.monotonic() - started
            )
            return prepare_schedule(raw)

        self.schedules[feed] = await self.hass.async_add_executor_job(_extract)

    def _extract_and_save(self, feed: str, stop_ids: set[str]) -> dict:
        raw = gtfs.extract_schedule(self._zip_path(feed), feed, stop_ids, date.today())
        gtfs.save_json(self._path(f"schedule_{feed}.json"), raw)
        return raw

    async def async_daily_update(self) -> None:
        """Codzienne sprawdzenie nowej wersji paczek i przeliczenie rozkładu.

        Pełne przejście (także bez nowej paczki) odcina nieaktualne daty serwisów
        i słupki usuniętych wpisów.
        """
        needed = self._all_needed()
        index_stale = False
        for feed in gtfs.FEEDS:
            if feed not in needed and self.index is None:
                continue  # paczka nie jest do niczego potrzebna
            try:
                index_stale |= await self.async_download(feed, check=True)
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as err:
                _LOGGER.warning("Nie udało się sprawdzić rozkładu %s: %s", feed, err)

        async with self._schedule_lock:
            for feed, stop_ids in needed.items():
                try:
                    raw = await self.hass.async_add_executor_job(
                        self._extract_and_save, feed, stop_ids
                    )
                except (OSError, ValueError, KeyError) as err:
                    _LOGGER.warning("Nie udało się przeliczyć rozkładu %s: %s", feed, err)
                    continue
                self.schedules[feed] = prepare_schedule(raw)

        if index_stale and self.index is not None:
            paths = [self._zip_path(f) for f in gtfs.FEEDS]
            if all(await self.hass.async_add_executor_job(lambda: [os.path.isfile(p) for p in paths])):
                await self._async_build_index()
        async_dispatcher_send(self.hass, SIGNAL_SCHEDULE_UPDATED)

    def lines_for(self, needed: dict[str, set[str]]) -> list[str]:
        """Linie dostępne na słupkach (do filtra w opcjach)."""
        lines: set[str] = set()
        for feed, stop_ids in needed.items():
            schedule = self.schedules.get(feed)
            if schedule:
                lines |= gtfs.lines_at_stops(schedule, stop_ids)
        return sorted(lines, key=lambda s: (len(s), s))

    # ─────────── dane na żywo ───────────

    async def async_get_realtime(self, feed: str) -> tuple[dict | None, bool]:
        """Zwraca ({trip_id: ...} albo None, czy_dane_aktualne). Nigdy nie rzuca wyjątku."""
        async with self._rt_locks[feed]:
            cached = self._rt_cache.get(feed)
            now = time.monotonic()
            if cached and now - cached[0] < RT_CACHE_SECONDS:
                fresh = self._rt_fresh(cached[1])
                return (cached[2] if fresh else None), fresh

            schedule = self.schedules.get(feed)
            wanted = set(schedule.get("trips", {})) if schedule else set()
            try:
                async with self.session.get(gtfs.rt_url(feed), timeout=RT_TIMEOUT) as resp:
                    resp.raise_for_status()
                    data = await resp.read()
                header_ts, trips = await self.hass.async_add_executor_job(
                    realtime.parse_trip_updates, data, wanted
                )
            except (aiohttp.ClientError, asyncio.TimeoutError, realtime.DecodeError, ValueError) as err:
                # Przerwa techniczna / brak danych RT - pokazujemy sam rozkład
                if feed not in self._rt_error_logged:
                    _LOGGER.warning("Brak danych na żywo dla %s: %s", feed, err)
                    self._rt_error_logged.add(feed)
                old_ts, old_trips = (cached[1], cached[2]) if cached else (None, {})
                # Zapamiętujemy próbę, żeby inne wpisy w tym cyklu nie ponawiały zapytania
                self._rt_cache[feed] = (now, old_ts, old_trips)
                fresh = self._rt_fresh(old_ts)
                return (old_trips if fresh else None), fresh

            if feed in self._rt_error_logged:
                _LOGGER.info("Dane na żywo dla %s znów dostępne", feed)
                self._rt_error_logged.discard(feed)
            self._rt_cache[feed] = (now, header_ts, trips)
            fresh = self._rt_fresh(header_ts)
            return (trips if fresh else None), fresh

    @staticmethod
    def _rt_fresh(header_ts: int | None) -> bool:
        return bool(header_ts) and abs(time.time() - header_ts) < RT_MAX_AGE_SECONDS
