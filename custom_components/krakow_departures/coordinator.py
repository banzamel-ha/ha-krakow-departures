"""Koordynator odjazdów dla jednego przystanku (wpisu konfiguracyjnego)."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    CONF_COUNT,
    CONF_HORIZON,
    CONF_LINES,
    DEFAULT_COUNT,
    DEFAULT_HORIZON,
    DOMAIN,
    TIMEZONE,
    UPDATE_INTERVAL,
    entry_platforms,
    entry_types,
    entry_value,
)
from .departures import compute_departures
from .manager import GtfsManager, entry_needed

_LOGGER = logging.getLogger(__name__)


class DeparturesCoordinator(DataUpdateCoordinator[dict]):
    """Co 30 s łączy rozkład z danymi na żywo (współdzielonymi przez GtfsManager)."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, manager: GtfsManager) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=UPDATE_INTERVAL,
            config_entry=entry,
        )
        self.entry = entry
        self.manager = manager
        self.tz = dt_util.get_time_zone(TIMEZONE)
        self.needed = entry_needed(entry)
        types = entry_types(entry)
        self.platforms = [
            p for p in entry_platforms(entry) if p[1] in self.needed.get(p[0], set())
        ]
        self.kinds = types
        self.lines = set(entry_value(entry, CONF_LINES) or [])
        self.count = int(entry_value(entry, CONF_COUNT, DEFAULT_COUNT))
        self.horizon = int(entry_value(entry, CONF_HORIZON, DEFAULT_HORIZON))

    async def _async_update_data(self) -> dict:
        ready = self.manager.is_ready(self.needed)
        realtime: dict[str, dict | None] = {}
        fresh_feeds = []
        if ready:
            # Tylko paczki, które mają linie na tym przystanku
            for feed in self.needed:
                trips, fresh = await self.manager.async_get_realtime(feed)
                realtime[feed] = trips
                if fresh:
                    fresh_feeds.append(feed)

        departures = compute_departures(
            self.manager.schedules,
            self.platforms,
            realtime,
            dt_util.now(self.tz),
            self.tz,
            horizon_minutes=self.horizon,
            limit=self.count,
            lines=self.lines or None,
            kinds=self.kinds,
        )
        return {
            "departures": departures,
            "schedule_ready": ready,
            "realtime_available": bool(fresh_feeds),
            "realtime_feeds": sorted(fresh_feeds),
        }
