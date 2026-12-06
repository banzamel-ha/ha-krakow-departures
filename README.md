<p align="center"><img src="custom_components/krakow_departures/brand/icon@2x.png" width="120" alt="Kraków Departures"></p>

# Kraków Departures

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![GitHub release](https://img.shields.io/github/release/banzamel-ha/ha-krakow-departures.svg)](https://github.com/banzamel-ha/ha-krakow-departures/releases)

Home Assistant integration + dashboard card showing the next tram and bus departures from a stop in Kraków, with live delays. Uses the official ZTP Kraków open data (GTFS + GTFS-Realtime) — a replacement for integrations based on the old TTSS API (`ttss.mpk.krakow.pl`), which no longer exists.

## Install

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/banzamel-ha/ha-krakow-departures` as **Integration**
2. Search **Kraków Departures** in HACS → **Download** → restart Home Assistant
3. Settings → Devices & Services → **Add Integration** → **Kraków Departures**
4. Edit a dashboard → **Add card** → **Kraków Departures Card**

Requires Home Assistant 2024.11 or newer. To update: HACS → Kraków Departures → **Update** → restart → refresh the browser (Ctrl+Shift+R).

## Configure

1. Type the stop name — case and Polish characters don't matter (`sudol` finds *Węgrzce Sudół*, `rondo mog` finds *Rondo Mogilskie*)
2. Pick the stop from the list (🚋 tram, 🚌 bus, platform numbers)
3. Choose platforms (poles) and vehicle types — everything is selected by default

Each stop is a separate entry — add the integration again for another stop, or for a different set of platforms of the same stop.

Settings → Devices & Services → Kraków Departures → **Configure**: number of departures (10), time horizon in minutes (90), only selected lines (empty = all), platforms, vehicle types.

The first setup downloads the timetables (~30 MB) and extracts the departures of your stops — on a Raspberry Pi this takes up to a minute, the sensor shows no departures until it's done.

## Sensors

| Entity | Value |
|---|---|
| `sensor.<stop>_next_departure` | time of the next departure (timestamp); full list in the `departures` attribute |
| `sensor.<stop>_minutes` | minutes to the next departure |

Attributes of `sensor.<stop>_next_departure`: `departures`, `stop_name`, `platforms`, `realtime_available`, `attribution`. Each departure:

```yaml
line: "17"
direction: Czerwone Maki P+R
type: tram            # tram | bus
platform: "02"
scheduled: "2026-12-06T22:17:00+01:00"
expected: "2026-12-06T22:19:00+01:00"
delay: 2              # minutes
minutes: 4
realtime: true        # live data available for this departure
canceled: false
```

Without live data (technical break at ZTP) the sensors keep working on the timetable — `realtime_available` is then `false`.

## Card

```yaml
type: custom:krakow-departures-card
entity: sensor.rondo_mogilskie_next_departure
title: Rondo Mogilskie        # optional, default: stop name
max_rows: 8
show_platform: true
compact: false
hide_columns: [platform]      # direction, platform, delay, realtime
tram_color: "#1565c0"
bus_color: "#2e7d32"
```

Shows the line badge (trams and buses in different colours), direction, `in X min` / `now` / clock time for departures over an hour away, delay (+1–4 min orange, +5 min and more red), a live-data icon and struck-through canceled departures. Minutes are recounted in the browser every 15 s. All options are also available in the visual editor.

Example — notify when your tram leaves in 5 minutes:

```yaml
automation:
  - alias: Tram in 5 minutes
    trigger:
      - platform: numeric_state
        entity_id: sensor.rondo_mogilskie_minutes
        below: 6
    condition:
      - condition: time
        after: "07:00:00"
        before: "08:30:00"
        weekday: [mon, tue, wed, thu, fri]
    action:
      - service: notify.notify
        data:
          message: >
            {{ state_attr('sensor.rondo_mogilskie_minutes', 'line') }} →
            {{ state_attr('sensor.rondo_mogilskie_minutes', 'direction') }}
            in {{ states('sensor.rondo_mogilskie_minutes') }} min
```

## Notes

- Data: [ZTP Kraków open data](https://gtfs.ztp.krakow.pl/) (GTFS and GTFS-Realtime: trams, MPK buses, Mobilis buses), licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) — source: Zarząd Transportu Publicznego w Krakowie. Live data is refreshed every 30 s; timetables are checked daily at 03:30 and downloaded only when changed.
- Files are stored in `/config/.storage/krakow_departures/` (downloaded timetables, stop list and the extracted departures of your stops).
- No extra Python packages — the GTFS-Realtime feed is decoded by a small built-in parser.
- Card not showing after an update? Refresh with Ctrl+Shift+R (in the mobile app: Settings → Companion App → Debugging → Reset frontend cache). With Lovelace in YAML mode add the resource manually: `/krakow_departures_local/krakow-departures-card.js` (module).
- Card and UI are in English and Polish (follows your Home Assistant language).
- Changes in each version: [Releases](https://github.com/banzamel-ha/ha-krakow-departures/releases).

## License

MIT — see [LICENSE](LICENSE). Not affiliated with Home Assistant, ZTP Kraków or MPK Kraków.
