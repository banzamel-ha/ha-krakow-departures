"""Konfiguracja przez UI: wyszukanie przystanku, wybór grupy, słupków i typów pojazdów."""

from __future__ import annotations

import asyncio
import logging
import zipfile

import aiohttp
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)

from . import gtfs
from .const import (
    ALL_TYPES,
    CONF_ALL_PLATFORMS,
    CONF_COUNT,
    CONF_GROUP,
    CONF_HORIZON,
    CONF_LINES,
    CONF_PLATFORMS,
    CONF_STOP_NAME,
    CONF_TYPES,
    DEFAULT_COUNT,
    DEFAULT_HORIZON,
    DOMAIN,
    entry_value,
)

_LOGGER = logging.getLogger(__name__)

CONF_QUERY = "query"
KIND_ICONS = {"tram": "🚋", "bus": "🚌"}


def _platform_options(all_platforms: dict[str, list]) -> list[SelectOptionDict]:
    """Słupki z ikonami pojazdów, np. "01 🚋🚌"."""
    options = []
    for code, refs in all_platforms.items():
        kinds = {gtfs.FEEDS[feed]["kind"] for feed, _sid in refs}
        icons = "".join(KIND_ICONS[k] for k in ("tram", "bus") if k in kinds)
        options.append(SelectOptionDict(value=code, label=f"{code} {icons}".strip()))
    return options


def _group_label(group_id: str, group: dict) -> str:
    icons = "".join(KIND_ICONS[k] for k in gtfs.group_kinds(group))
    codes = ", ".join(group["platforms"])
    return f"{group['name']} ({group_id}) {icons} - {codes}"


def _types_selector(kinds: list[str]) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=kinds,
            multiple=True,
            mode=SelectSelectorMode.LIST,
            translation_key=CONF_TYPES,
        )
    )


def _platforms_selector(all_platforms: dict[str, list]) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=_platform_options(all_platforms),
            multiple=True,
            mode=SelectSelectorMode.LIST,
        )
    )


class KrakowDeparturesConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Obsługa okna konfiguracji integracji."""

    VERSION = 1

    def __init__(self) -> None:
        self._results: list[tuple[str, dict]] = []
        self._group_id: str | None = None
        self._group: dict | None = None

    async def async_step_user(self, user_input=None):
        """Krok 1: nazwa przystanku."""
        errors: dict[str, str] = {}
        if user_input is not None:
            from . import async_get_manager

            manager = await async_get_manager(self.hass)
            try:
                index = await manager.async_ensure_index()
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, zipfile.BadZipFile) as err:
                _LOGGER.warning("Nie udało się pobrać listy przystanków: %s", err)
                errors["base"] = "cannot_connect"
            else:
                self._results = gtfs.search_stops(index, user_input[CONF_QUERY])
                if not self._results:
                    errors[CONF_QUERY] = "no_results"
                else:
                    return await self.async_step_stop()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_QUERY): TextSelector()}),
            errors=errors,
        )

    async def async_step_stop(self, user_input=None):
        """Krok 2: wybór przystanku z listy wyników."""
        if user_input is not None:
            self._group_id = user_input[CONF_GROUP]
            self._group = dict(self._results)[self._group_id]
            return await self.async_step_platforms()

        options = [
            SelectOptionDict(value=group_id, label=_group_label(group_id, group))
            for group_id, group in self._results
        ]
        return self.async_show_form(
            step_id="stop",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_GROUP, default=options[0]["value"]): SelectSelector(
                        SelectSelectorConfig(
                            options=options,
                            mode=SelectSelectorMode.LIST if len(options) <= 10 else SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            description_placeholders={"count": str(len(options))},
        )

    async def async_step_platforms(self, user_input=None):
        """Krok 3: słupki (domyślnie wszystkie) i typy pojazdów."""
        group = self._group
        all_platforms = group["platforms"]
        kinds = gtfs.group_kinds(group)
        errors: dict[str, str] = {}

        if user_input is not None:
            platforms = [p for p in user_input.get(CONF_PLATFORMS, []) if p in all_platforms]
            types = [t for t in user_input.get(CONF_TYPES, []) if t in ALL_TYPES]
            if not platforms:
                errors[CONF_PLATFORMS] = "no_platforms"
            elif not types:
                errors[CONF_TYPES] = "no_types"
            else:
                all_selected = len(platforms) == len(all_platforms)
                unique = f"{self._group_id}_{'all' if all_selected else '-'.join(sorted(platforms))}"
                await self.async_set_unique_id(unique)
                self._abort_if_unique_id_configured()
                title = group["name"]
                if not all_selected:
                    title = f"{title} ({', '.join(sorted(platforms))})"
                return self.async_create_entry(
                    title=title,
                    data={
                        CONF_GROUP: self._group_id,
                        CONF_STOP_NAME: group["name"],
                        CONF_ALL_PLATFORMS: all_platforms,
                        CONF_PLATFORMS: sorted(platforms),
                        CONF_TYPES: types,
                    },
                    options={CONF_COUNT: DEFAULT_COUNT, CONF_HORIZON: DEFAULT_HORIZON, CONF_LINES: []},
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_PLATFORMS, default=list(all_platforms)): _platforms_selector(all_platforms),
                vol.Required(CONF_TYPES, default=kinds): _types_selector(kinds),
            }
        )
        return self.async_show_form(
            step_id="platforms",
            data_schema=schema,
            errors=errors,
            description_placeholders={"stop": group["name"]},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return KrakowDeparturesOptionsFlow()


class KrakowDeparturesOptionsFlow(config_entries.OptionsFlow):
    """Ustawienia: liczba odjazdów, horyzont, filtr linii, słupki, typy."""

    async def async_step_init(self, user_input=None):
        entry = self.config_entry
        all_platforms = entry.data.get(CONF_ALL_PLATFORMS, {})
        errors: dict[str, str] = {}

        if user_input is not None:
            if not user_input.get(CONF_PLATFORMS):
                errors[CONF_PLATFORMS] = "no_platforms"
            elif not user_input.get(CONF_TYPES):
                errors[CONF_TYPES] = "no_types"
            else:
                user_input[CONF_COUNT] = int(user_input[CONF_COUNT])
                user_input[CONF_HORIZON] = int(user_input[CONF_HORIZON])
                user_input[CONF_LINES] = [str(l).strip() for l in user_input.get(CONF_LINES, []) if str(l).strip()]
                return self.async_create_entry(title="", data=user_input)

        # Linie zatrzymujące się na przystanku (z rozkładu, jeśli już jest gotowy)
        from . import async_get_manager
        from .manager import entry_needed

        manager = await async_get_manager(self.hass)
        lines = manager.lines_for(entry_needed(entry))
        current_lines = entry_value(entry, CONF_LINES) or []
        line_options = sorted(set(lines) | set(current_lines), key=lambda s: (len(s), s))

        kinds = sorted(
            {gtfs.FEEDS[feed]["kind"] for refs in all_platforms.values() for feed, _sid in refs},
            key=ALL_TYPES.index,
        )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_COUNT, default=entry_value(entry, CONF_COUNT, DEFAULT_COUNT)
                ): NumberSelector(
                    NumberSelectorConfig(min=1, max=50, step=1, mode=NumberSelectorMode.BOX)
                ),
                vol.Required(
                    CONF_HORIZON, default=entry_value(entry, CONF_HORIZON, DEFAULT_HORIZON)
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=10, max=720, step=5, mode=NumberSelectorMode.BOX, unit_of_measurement="min"
                    )
                ),
                vol.Optional(CONF_LINES, default=current_lines): SelectSelector(
                    SelectSelectorConfig(
                        options=line_options,
                        multiple=True,
                        custom_value=True,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(
                    CONF_PLATFORMS,
                    default=entry_value(entry, CONF_PLATFORMS) or list(all_platforms),
                ): _platforms_selector(all_platforms),
                vol.Required(
                    CONF_TYPES, default=entry_value(entry, CONF_TYPES) or kinds
                ): _types_selector(kinds),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
