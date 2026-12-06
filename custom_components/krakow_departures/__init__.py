"""Kraków Departures - najbliższe odjazdy tramwajów i autobusów z przystanku w Krakowie.

Dane: otwarte dane GTFS / GTFS-RT ZTP Kraków (https://gtfs.ztp.krakow.pl/, CC BY 4.0).
"""

import asyncio
import logging
import os

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_change
from homeassistant.loader import async_get_integration

from .const import (
    CARD_FILENAME,
    CARD_URL_BASE,
    DAILY_UPDATE_HOUR,
    DAILY_UPDATE_MINUTE,
    DOMAIN,
    SIGNAL_SCHEDULE_UPDATED,
)
from .coordinator import DeparturesCoordinator
from .manager import GtfsManager

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["sensor"]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

DATA_MANAGER = "manager"
DATA_MANAGER_LOCK = "manager_lock"


async def async_get_manager(hass: HomeAssistant) -> GtfsManager:
    """Jeden wspólny menedżer GTFS dla wszystkich wpisów i config flow."""
    data = hass.data.setdefault(DOMAIN, {})
    lock = data.setdefault(DATA_MANAGER_LOCK, asyncio.Lock())
    async with lock:
        if DATA_MANAGER not in data:
            manager = GtfsManager(hass)
            await manager.async_load()
            data[DATA_MANAGER] = manager
    return data[DATA_MANAGER]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Konfiguracja statycznej ścieżki, wersjonowanie zasobów i codzienna aktualizacja rozkładu."""
    from homeassistant.components.http import StaticPathConfig

    # 1. Wersja z manifest.json (bez blokującego odczytu pliku w pętli zdarzeń)
    integration = await async_get_integration(hass, DOMAIN)
    version = str(integration.version or "1.0.0")

    # 2. Rejestracja fizycznej ścieżki do plików
    await hass.http.async_register_static_paths([
        StaticPathConfig(
            CARD_URL_BASE,
            os.path.join(os.path.dirname(__file__), "www"),
            True,
        )
    ])

    # 3. Automatyczna rejestracja karty w zasobach Lovelace z wersją
    url_with_version = f"{CARD_URL_BASE}/{CARD_FILENAME}?v={version}"
    try:
        await _register_frontend_resource(hass, url_with_version)
    except Exception as err:  # noqa: BLE001 - brak zasobów nie może blokować integracji
        _LOGGER.warning(
            "Nie udało się zarejestrować karty w zasobach Lovelace (%s). "
            "Dodaj ręcznie zasób: %s",
            err,
            url_with_version,
        )

    # 4. Raz na dobę sprawdzamy nową wersję rozkładu (tylko gdy są wpisy)
    async def _daily_update(_now) -> None:
        if not hass.config_entries.async_entries(DOMAIN):
            return
        manager = await async_get_manager(hass)
        await manager.async_daily_update()

    async_track_time_change(
        hass, _daily_update, hour=DAILY_UPDATE_HOUR, minute=DAILY_UPDATE_MINUTE, second=0
    )

    return True


async def _register_frontend_resource(hass: HomeAssistant, url: str) -> None:
    """Rejestruje plik JS w zasobach, usuwając stare wersje."""
    lovelace = hass.data.get("lovelace")
    resources = getattr(lovelace, "resources", None)
    if resources is None and isinstance(lovelace, dict):
        resources = lovelace.get("resources")

    # Tryb YAML nie pozwala na edycję zasobów z poziomu integracji
    if resources is None or not hasattr(resources, "async_create_item"):
        _LOGGER.info(
            "Lovelace w trybie YAML - dodaj ręcznie zasób (module): %s", url
        )
        return

    if not resources.loaded:
        await resources.async_load()

    items = resources.async_items()
    if any(r.get("url") == url for r in items):
        return

    # Usuwamy stare wpisy naszej karty (cache busting)
    for item in list(items):
        if f"{CARD_URL_BASE}/{CARD_FILENAME}" in item.get("url", ""):
            await resources.async_delete_item(item.get("id"))

    await resources.async_create_item({"res_type": "module", "url": url})


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """To wywołuje HA podczas ładowania integracji z UI."""
    manager = await async_get_manager(hass)
    coordinator = DeparturesCoordinator(hass, entry, manager)

    if not manager.is_ready(coordinator.needed):
        # Pobranie i parsowanie paczek trwa (na RPi kilkadziesiąt sekund) - w tle,
        # sensor do tego czasu pokazuje brak odjazdów
        async def _prepare() -> None:
            for delay in (60, 300, 900, 1800, 3600):
                try:
                    await manager.async_ensure_schedule()
                    return
                except Exception as err:  # noqa: BLE001 - ponawiamy z rosnącą przerwą
                    _LOGGER.warning(
                        "Nie udało się przygotować rozkładu (%s), ponowna próba za %d s",
                        err,
                        delay,
                    )
                await asyncio.sleep(delay)
            _LOGGER.error("Nie udało się przygotować rozkładu - spróbuję ponownie o 3:30")

        entry.async_create_background_task(
            hass, _prepare(), f"{DOMAIN}_prepare_{entry.entry_id}"
        )

    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    @callback
    def _schedule_updated() -> None:
        hass.async_create_task(coordinator.async_request_refresh())

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_SCHEDULE_UPDATED, _schedule_updated)
    )
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Zmiana opcji - przeładuj wpis (nowe słupki / filtry)."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """To wywołuje HA podczas usuwania integracji."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
