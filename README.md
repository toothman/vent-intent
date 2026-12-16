# Vent Intent: dry your cellar by ventilating only when it helps

[![Build](https://github.com/toothman/vent-intent/actions/workflows/build.yml/badge.svg)](https://github.com/toothman/vent-intent/actions/workflows/build.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![ESP-IDF 5.5](https://img.shields.io/badge/ESP--IDF-5.5-red.svg)](https://docs.espressif.com/projects/esp-idf/en/v5.5.2/esp32/)
[![Home Assistant: MQTT discovery](https://img.shields.io/badge/Home%20Assistant-MQTT%20discovery-41BDF5.svg)](#home-assistant)

**Open-source firmware and hardware for dew point controlled ventilation with ESP32 boards and
ordinary 4-pin PC fans.** One device, the *captain*, compares the air inside with the air
outside and decides when and how hard to ventilate. Any number of further fans, the *crew*,
follow it over Wi-Fi. No cloud, no hub, and Home Assistant is optional.

Opening a cellar window on a warm, humid day makes the cellar wetter: the warm air cools down
on the cold walls and leaves its water there. Vent Intent only moves air when the outside air
carries less water than the air inside, which is what the dew point tells you.

<p align="center">
  <img src="docs/screenshot-desktop.png" alt="Vent Intent web UI: fan state, dew point comparison inside and outside, all fans of the crew and the last 24 hours" width="100%">
</p>

```
                         Wi-Fi
  Captain (ESP32 + fan) ───────► Crew (ESP32 + fan)   "run at 62 %"
     │  decides                  Crew (ESP32 + fan)   ...
     │
     ├─ inside climate   ◄── Home Assistant entity or MQTT topic
     ├─ outside climate  ◄── weather service (Open-Meteo), Home Assistant or MQTT
     ├─ web UI (port 80)     live view, settings, firmware update
     └─ MQTT ──► Home Assistant (discovery: mode, speed, boost, all readings)
```

**Contents:** [Features](#features) · [How it decides](#how-it-decides) · [Hardware](#hardware) ·
[Build and flash](#build-and-flash) · [First start](#first-start) · [Captain and crew](#captain-and-crew) ·
[Climate sources](#climate-sources) · [Home Assistant](#home-assistant) · [MQTT](#mqtt-topics) ·
[HTTP API](#http-api) · [Developing the web UI](#developing-the-web-ui) · [Limits](#limits)

> **Status:** the firmware builds with ESP-IDF 5.5 and the web UI has been tested in a browser
> against the mock server in `tools/`. It has **not run on real hardware yet**: Wi-Fi setup,
> fan control, the captain/crew link and MQTT still need their first test on an ESP32.

## Features

- **One firmware for every device.** Whether a board is the captain or a crew member is a
  setting in the web UI.
- **Dew point control.** Ventilates while the room is above the target humidity and the outside
  air is drier by a configurable margin, faster the drier it is. Frost guard, minimum room
  temperature, quiet hours, a boost button and a manual mode are included.
- **Choose where the readings come from.** Inside and outside separately: a Home Assistant
  entity, an MQTT topic, or (outside) the free Open-Meteo weather service by location.
- **A crew of fans.** The captain finds other devices in the network, sends them their speed
  every few seconds and shows each one's RPM. A crew fan stops by itself when its captain goes
  silent.
- **Web UI.** Phone-friendly single page app (German), embedded in the firmware: live state with
  the reason for every decision, 24 hour history, all settings, firmware update.
- **Home Assistant out of the box.** MQTT discovery creates a device with mode, manual speed,
  target humidity, boost and all sensors.
- **Easy setup.** A fresh device opens its own Wi-Fi with a captive portal to join your network.
- **OTA updates** from the web UI with automatic rollback.

<p align="center">
  <img src="docs/screenshot-mobile.png" alt="Vent Intent web UI on a phone" width="320">
</p>

More screenshots are in [docs/screenshots](docs/screenshots).

## How it decides

The dew point is the temperature at which air starts to drop its water; the higher it is, the
more water the air carries. In *Auto* mode the captain ventilates when all of this is true:

| Condition | Setting (default) |
|---|---|
| Inside humidity is above the target | Target humidity (60 %), switching gap (3 %) |
| Outside dew point is lower than inside by a margin | On above (3 K), off below (1.5 K) |
| The room is not too cold | Minimum room temperature (8 °C) |
| It is not freezing outside | Minimum outside temperature (-5 °C) |
| Both readings are fresh | Maximum age (45 min) |

The speed rises linearly from the minimum speed (30 %) at the switch-on margin to the maximum
speed (100 %) at the "full speed" margin (8 K). During quiet hours the speed is capped.
The fans never toggle more often than every 3 minutes; missing data stops them at once. The
live view always says which rule is currently in charge.

## Hardware

An ordinary 4-pin PC fan needs **no extra components**. Per fan:

| Part | Notes |
|---|---|
| ESP32 dev board | Classic ESP32 (ESP32-WROOM-32, DOIT "DevKit V1", 30 pins), 4 MB flash |
| 12 V 4-pin PWM fan | Any PC fan, e.g. 120 mm |
| 12 V power supply | Sized for the fan, plus about 0.2 A for the ESP32 |
| Buck converter 12 V to 5 V | Mini360 / MP1584 module. Set it to 5.0 V with a meter **before** connecting the ESP32 |
| Connectors | 2-pin screw terminal for 12 V, 4-pin fan header (2.54 mm) |

The wiring is five connections:

| From | To |
|---|---|
| 12 V supply + | fan pin 2 and buck converter IN+ |
| 12 V supply - | fan pin 1, buck converter IN- / OUT-, ESP32 GND |
| Buck converter OUT+ (5 V) | ESP32 VIN |
| GPIO 25 | fan pin 4 (PWM, 25 kHz) |
| GPIO 27 | fan pin 3 (tacho; the firmware enables the internal pull-up) |

The pins are the defaults and can be changed in the web UI under *System*.

<p align="center">
  <img src="docs/wiring.svg" alt="Wiring diagram of the minimal build: ESP32, 12 V supply, buck converter and 4-pin fan header" width="100%">
</p>

### Perfboard

A layout for a plain 5 × 7 cm perfboard (18 × 24 holes, 2.54 mm). Components sit on top, the
connections are bare tinned wire on the solder side. Nothing sits underneath the ESP32, its
antenna points over the board edge.

<p align="center">
  <img src="docs/perfboard.svg" alt="Perfboard layout of the minimal build" width="100%">
</p>

Before you solder, check the pin row spacing of your ESP32 board. The layout assumes 25.4 mm
(10 holes). Some clones have 22.86 mm: set `ESP_ROW_SPACING = 9` in `hardware/layout.py` and
regenerate.

### If the fan does not stop at 0 %

Most PC fans stop when the PWM signal goes to 0 %. Some keep turning slowly. For those there is
a variant with a switch that cuts the fan's supply: a P-channel MOSFET (IRF9540N or FQP27P06),
a BC547 and four resistors (2 × 1 kΩ, 10 kΩ, 100 kΩ), driven by GPIO 32. Set *System → fan
connection → switch* to 32.

The MOSFET sits in the +12 V line on purpose. Switching the ground side would lift the fan's
tacho and PWM lines to 12 V and endanger the ESP32.

<p align="center">
  <img src="docs/wiring-switch.svg" alt="Wiring diagram with the high-side fan power switch" width="100%">
</p>
<p align="center">
  <img src="docs/perfboard-switch.svg" alt="Perfboard layout with the fan power switch" width="100%">
</p>

Both variants use the same board and the same positions for the ESP32, the buck converter and
the connectors. To upgrade a minimal board, remove the wire link W1 and add the switch parts and
their traces; every existing trace stays. The positions assume a Mini360 sized buck module
(17 × 11 mm).

### Optional hardening

Not needed for a normal build, but cheap if you see problems:

- RPM reading jumps or shows nonsense, typically with long fan cables: add a 10 kΩ pull-up from
  the tacho line to 3V3 and 10 nF from the tacho line to GND.
- A 330 Ω resistor in the PWM line protects the GPIO against wiring mistakes.
- Measure the fan's tacho pin against ground while it runs. More than 3.3 V means the fan has
  its own pull-up to 12 V; such a fan must not be connected directly.

All drawings are generated: `python3 hardware/wiring.py` and `python3 hardware/perfboard.py`.
The perfboard generator checks on every run that the drawn traces connect exactly what the net
list says.

## Build and flash

You need [ESP-IDF](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/get-started/)
5.3 or newer (developed with 5.5.6).

```sh
. ~/esp/esp-idf/export.sh
idf.py set-target esp32      # first time only
idf.py build
idf.py -p /dev/cu.usbserial-XXXX flash monitor
```

The web UI is already built and committed in `main/www/`. Later updates can be uploaded in the
web UI (*System → Firmware*, file `build/vent_intent.bin`).

## First start

1. A freshly flashed device opens the Wi-Fi **`Vent-Intent-XXXX`** (no password).
2. Join it with your phone. The setup page opens by itself; otherwise go to `http://192.168.4.1`.
3. Pick your Wi-Fi, enter the password, give the device a name and choose its role.
4. The device restarts and joins your network. Open `http://<hostname>.local`
   (default `vent-intent-xxxx.local`).

If the device cannot reach its Wi-Fi for 30 seconds it opens the setup network again, so a wrong
password or a new router never locks you out.

## Captain and crew

- Flash every board with the same firmware. Set exactly one to **Captain**, the others to **Crew**.
- On the captain open *Crew → Search the network*. Found devices can be added with one tap;
  alternatively enter `name.local` or an IP address.
- For every fan you set the direction (supply or exhaust, shown in the UI) and a share of the
  commanded speed, to balance fans of different strength.
- The captain sends each member its speed every 5 seconds (`POST /api/crew/command`). A crew
  device that hears nothing for 2 minutes (configurable) stops its fan.
- Every device keeps its own web UI for its pins, a test run and updates.

## Climate sources

Set on the captain under *Quellen* (sources), separately for inside and outside:

| Source | What to enter |
|---|---|
| **Home Assistant** | Entity IDs for temperature and humidity, e.g. `sensor.keller_temperature`. An attribute works with `#`: `weather.home#temperature`. Needs the Home Assistant URL and a long-lived access token (HA profile → Security). Polled every 60 s. |
| **MQTT** | Topics that carry the plain number, e.g. `zigbee2mqtt/keller/temperature`. Needs MQTT enabled under *System*. |
| **Weather service** (outside only) | A location. Search by name in the UI or enter latitude and longitude. Uses [Open-Meteo](https://open-meteo.com), no account or key, polled every 10 min. |

A sensor near the air inlet is more accurate than a weather service, which describes the wider
area. The weather service is a good start and a good fallback.

## Home Assistant

Enable MQTT under *System* and enter your broker. The device appears in Home Assistant by itself.

Captain: `select` Mode (off / auto / manual), `number` Manual speed and Target humidity,
`switch` Boost, sensors for inside and outside temperature, humidity and dew point, the dew
point difference, ventilation speed, state (the reason token), crew online, and a
`binary_sensor` Ventilating. Every device: fan speed, fan RPM, fan running, IP address, a
restart button.

## MQTT topics

Below the base topic (default: the hostname):

| Topic | Content |
|---|---|
| `status` | `online` / `offline` (availability, retained) |
| `fan_speed`, `fan_rpm`, `fan_running`, `reason`, `ip` | every device |
| `target_speed`, `ventilating`, `inside_temp`, `inside_rh`, `inside_dp`, `outside_temp`, `outside_rh`, `outside_dp`, `dp_diff`, `crew_online` | captain |
| `mode`, `manual_speed`, `target_rh`, `boost` | captain, state; write to `<topic>/set` to change |
| `restart/set` | payload `PRESS` restarts the device |

`reason` is one of `off`, `manual`, `boost`, `vent`, `no_data`, `cold_in`, `cold_out`, `dry`,
`humid_out`, `hold`, `quiet` (captain) or `waiting`, `failsafe`, `remote` (crew).

## HTTP API

| Method and path | Purpose |
|---|---|
| `GET /api/status` | Live state |
| `GET /api/settings` | All settings (secrets are returned empty with `<key>_set`) |
| `PATCH /api/settings` | Partial update in the same layout, e.g. `{"control":{"mode":"manual","manual_speed":40}}` |
| `GET /api/history` | Last 24 h in 5 minute steps (captain) |
| `POST /api/boost` | `{"on": true}` |
| `POST /api/test` | `{"speed": 50, "seconds": 60}` runs this device's own fan |
| `GET /api/wifi/scan`, `GET /api/discover` | Networks in range, other Vent Intent devices |
| `POST /api/crew/command` | `{"speed": 62, "captain": "name"}`, captain to crew |
| `POST /api/restart`, `POST /api/factory_reset`, `POST /api/ota` | Maintenance |

```sh
curl -X PATCH http://vent-intent-a1b2.local/api/settings \
     -H 'Content-Type: application/json' -d '{"control":{"mode":"auto"}}'
```

## Developing the web UI

The UI lives in `web/` (Vue 3 from a single file, Tailwind CSS, no Node.js needed).

```sh
./tools/build_web.sh                 # builds main/www/*.gz, run after every change
python3 tools/mock_server.py         # http://localhost:8080 with a simulated device
python3 tools/mock_server.py --role crew
python3 tools/mock_server.py --setup # a fresh device in setup mode
```

The mock server implements the whole API and simulates a cellar, so the UI can be developed
without hardware.

## Project layout

```
main/            firmware (ESP-IDF, C)
  control.c      the decision: auto / manual / boost / quiet hours, crew failsafe
  climate.c      dew point maths and the sources (Home Assistant, Open-Meteo, MQTT)
  crew.c         captain -> crew link and mDNS discovery
  fan.c          PWM, tacho, power switch
  settings.c     settings as one JSON document in NVS
  wifi.c         Wi-Fi, setup access point with captive portal, mDNS, SNTP
  web_server.c   web UI and JSON API, OTA
  mqtt_ha.c      MQTT and Home Assistant discovery
web/             web UI sources
hardware/        generators for the wiring diagram and the perfboard layout
tools/           web build script, mock server
```

## Limits

- **No authentication.** Anyone in your network can open the web UI and the API, like most
  devices of this kind. Do not expose it to the internet.
- The history is kept in RAM and starts again after a restart.
- Quiet hours need the time from the internet (NTP).
- The captain itself needs working Wi-Fi to reach its sources and its crew. Without fresh
  readings it stops ventilating rather than guess.

## License

MIT, see [LICENSE](LICENSE).
