"""Stałe integracji Kraków Departures."""

from datetime import timedelta

DOMAIN = "krakow_departures"

CARD_URL_BASE = "/krakow_departures_local"
CARD_FILENAME = "krakow-departures-card.js"

ATTRIBUTION = "Dane: ZTP Kraków (gtfs.ztp.krakow.pl), CC BY 4.0"
TIMEZONE = "Europe/Warsaw"

UPDATE_INTERVAL = timedelta(seconds=30)
# Dane RT są współdzielone między wpisami - jeden fetch na paczkę na cykl
RT_CACHE_SECONDS = 20
# Starsze dane RT uznajemy za nieaktualne
RT_MAX_AGE_SECONDS = 300

# Codzienne sprawdzenie nowej wersji rozkładu
DAILY_UPDATE_HOUR = 3
DAILY_UPDATE_MINUTE = 30

SIGNAL_SCHEDULE_UPDATED = f"{DOMAIN}_schedule_updated"

# Dane wpisu
CONF_GROUP = "group"
CONF_STOP_NAME = "stop_name"
CONF_ALL_PLATFORMS = "all_platforms"  # {oznaczenie_słupka: [[feed, stop_id], ...]}
CONF_PLATFORMS = "platforms"  # wybrane oznaczenia słupków
CONF_TYPES = "types"

# Opcje
CONF_COUNT = "count"
CONF_HORIZON = "horizon"
CONF_LINES = "lines"

DEFAULT_COUNT = 10
DEFAULT_HORIZON = 90

TYPE_TRAM = "tram"
TYPE_BUS = "bus"
ALL_TYPES = [TYPE_TRAM, TYPE_BUS]


def entry_value(entry, key, default=None):
    """Opcje mają pierwszeństwo przed danymi z pierwszej konfiguracji."""
    if key in entry.options:
        return entry.options[key]
    return entry.data.get(key, default)


def entry_platforms(entry) -> list[tuple[str, str, str]]:
    """Wybrane słupki wpisu jako [(feed, stop_id, oznaczenie), ...]."""
    all_platforms = entry.data.get(CONF_ALL_PLATFORMS, {})
    selected = entry_value(entry, CONF_PLATFORMS) or list(all_platforms)
    result = []
    for code in selected:
        for feed, stop_id in all_platforms.get(code, []):
            result.append((feed, stop_id, code))
    return result


def entry_types(entry) -> set[str]:
    return set(entry_value(entry, CONF_TYPES) or ALL_TYPES)
