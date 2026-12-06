"""Sensory najbliższych odjazdów z przystanku."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .const import (
    ATTRIBUTION,
    CONF_GROUP,
    CONF_STOP_NAME,
    DOMAIN,
)
from .coordinator import DeparturesCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Konfiguracja sensorów na podstawie wpisu z UI."""
    coordinator: DeparturesCoordinator = entry.runtime_data
    async_add_entities(
        [
            NextDepartureSensor(coordinator, entry),
            MinutesSensor(coordinator, entry),
        ]
    )


def _next(departures: list[dict]) -> dict | None:
    """Najbliższy odjazd, który nie jest odwołany."""
    return next((d for d in departures if not d.get("canceled")), None)


class _BaseDepartureSensor(CoordinatorEntity[DeparturesCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION

    def __init__(self, coordinator: DeparturesCoordinator, entry: ConfigEntry, key: str) -> None:
        super().__init__(coordinator)
        stop_name = entry.data.get(CONF_STOP_NAME, entry.title)
        self._stop_name = stop_name
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="ZTP Kraków",
            model=f"Przystanek {entry.data.get(CONF_GROUP, '')}".strip(),
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://gtfs.ztp.krakow.pl/",
        )
        # Stałe, udokumentowane entity_id niezależnie od języka UI
        self.entity_id = f"sensor.{slugify(entry.title)}_{key}"

    @property
    def _departures(self) -> list[dict]:
        return (self.coordinator.data or {}).get("departures", [])


class NextDepartureSensor(_BaseDepartureSensor):
    """Czas najbliższego odjazdu + lista odjazdów w atrybutach (dla karty)."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:bus-clock"
    # Lista odjazdów zmienia się co 30 s - nie zapisujemy jej w historii (recorder)
    _unrecorded_attributes = frozenset({"departures"})

    def __init__(self, coordinator: DeparturesCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "next_departure")

    @property
    def native_value(self):
        nxt = _next(self._departures)
        return dt_util.parse_datetime(nxt["expected"]) if nxt else None

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data or {}
        platforms = sorted({p[2] for p in self.coordinator.platforms})
        return {
            "departures": self._departures,
            "stop_name": self._stop_name,
            "platforms": platforms,
            "realtime_available": data.get("realtime_available", False),
            "schedule_ready": data.get("schedule_ready", False),
        }


class MinutesSensor(_BaseDepartureSensor):
    """Minuty do najbliższego odjazdu."""

    _attr_icon = "mdi:timer-outline"
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(self, coordinator: DeparturesCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "minutes")

    @property
    def native_value(self):
        nxt = _next(self._departures)
        return nxt["minutes"] if nxt else None

    @property
    def extra_state_attributes(self):
        nxt = _next(self._departures) or {}
        return {
            "line": nxt.get("line"),
            "direction": nxt.get("direction"),
            "delay": nxt.get("delay"),
            "realtime": nxt.get("realtime"),
        }
