# Athena-4 - IVSS ESP32 firmware

Athena-4 is the current IVSS Controller firmware for ESP32-WROOM and the Waveshare
TTL TO RS485 (C) converter. The default PlatformIO environment is `athena-4` and
the firmware identifies itself as `Athena-4`. It adds support for multi-channel
units (several ESP32 boards on one carrier) and sensor-fault fixes. Release
notes for Athena-4, Athena-3 and Athena are in [docs/CHANGELOG.md](docs/CHANGELOG.md).

## Repository layout

| Path | Contents |
| --- | --- |
| `platformio.ini` | Build environments; `athena-4` is the default |
| `backups/Achilles/` | Hash-verified base source; every production build starts from it |
| `scripts/` | Build overlays, serial provisioning, flash erase hook and the unit flasher |
| `include/` | Headers copied into the build (status LED, live status page, unit sync) |
| `src/main.cpp` | Maintained source, built by `achilles_current` and `achilles_invert` |
| `sensor_profiles/` | Schema-3 sensor profiles and their JSON schema |
| `assets/` | Embedded font and its licence |
| `test/` | Host checks; see [test/README.md](test/README.md) |
| `docs/` | Changelog and sensor-profile guides |
| `Flash VibScope Unit.bat` | Opens the VibScope Unit Flasher window |

## Multi-channel units

Double-click `Flash VibScope Unit.bat` to open the VibScope Unit Flasher.
Type a unit name, pick a sensor profile for each slot, choose the COM port and
press **Flash all slots**. The window asks you to move the cable for each slot.

The same can be done from the command line, moving the cable slot by slot:

```sh
python scripts/flash_unit.py --unit VS4-001 --port COM5 --profiles witmotion_wtvb01 bx2601a_wz01m witmotion_wtvb01 banner_qm30vt3
```

Set WiFi and MQTT in the window's network section and the boards connect by
themselves. Without it, power the unit, join one board's setup AP and save WiFi
and MQTT there; the other boards copy the settings. Keep the `units/` folder
backed up, private and out of git: it holds each unit's key, slot names,
profiles and network passwords.

## Hardware

| ESP32 connection | Function |
| --- | --- |
| GPIO17 TX | Connect to Waveshare RXD |
| GPIO16 RX | Connect to Waveshare TXD |
| GPIO25 | External status LED Vin, active HIGH (3.3 V) |
| GPIO0 | BOOT button; hold for setup access |
| GPIO1 / GPIO3 | USB/serial console at 115200 baud |

The converter handles RS485 direction automatically; no DE/RE GPIO is used.
The LED ground and converter TTL-side ground connect to ESP32 GND. The setup
portal is at `http://192.168.4.1` while connected to the device's setup Wi-Fi.

## Build and upload

Install PlatformIO Core, clone the repository, then run from this directory:

```sh
pio run -e athena-4
```

The board platform and libraries are pinned in `platformio.ini`. The production
build uses the verified files in `backups/Achilles` plus the scripts that apply
Athena's wiring, status LED, live setup page, receive diagnostics, Modbus retry
policy and unit sync. Keep that archive, its `MANIFEST.json`, all overlay
scripts, and the embedded font in `assets/`; they are required build inputs.
`src/main.cpp` is also preserved as the maintained source and can be built with
`pio run -e achilles_current`.

To program a device, select its actual serial port:

```sh
pio run -e athena-4 -t upload --upload-port COM5
```

The upload hooks **erase the full flash and allocate a new serial**. Saved
Wi-Fi/MQTT settings and uploaded sensor profiles must then be configured again.
Ordinary builds reuse the existing build identity. The `athena`, `achilles` and
`esp32dev` environment names remain available and build the same firmware. The `achilles_invert*` targets
are for older GPIO1/GPIO3 wiring and are not the GPIO17/GPIO16 production build.

## Sensor profiles and MQTT

Schema-3 profiles, their schema, and examples are in `sensor_profiles/`, including
`witmotion_wtvb01.json`. How to write a profile is explained in
[docs/SENSOR_PROFILES.md](docs/SENSOR_PROFILES.md) and, step by step, in
[docs/SENSOR_PROFILE_BEGINNER_GUIDE.md](docs/SENSOR_PROFILE_BEGINNER_GUIDE.md). Upload the correct profile through the setup portal;
opening or editing a JSON file in an editor does not apply it to a device.
The WTVB01 example uses 9600 baud, 8N1, slave address 80 (`0x50`), function 3,
and a bulk read of registers `0x0034` through `0x0046`.

Configure Wi-Fi and broker credentials on the device. Firmware publishes to
`sensors/<device-id>/measurements` and subscribes to `ivss/server/heartbeat`.
The IVSS Node.js dashboard must publish live heartbeats on that broker; the
firmware timeout is 45 seconds. Broker connectivity alone does not mean the
dashboard or physical sensor is healthy. A missing server heartbeat slows normal
polling to at least 2 seconds. A failed Modbus transaction is retried once at
once, and the 2 second fault cadence starts only after 3 acquisitions fail in a
row. Modbus recovery can add pauses.

`/status` reports sensor success/failure and retry counters, the last Modbus error, bounded
raw RX traces, current network health, and the independently timed GPIO25 LED.

## Status LED

Each pulse below is 500 ms ON. The pause follows the last pulse in the group.
Network faults take priority in the order shown.

| State | Pattern |
| --- | --- |
| Wi-Fi disconnected | ON 500 ms, OFF 2000 ms, ON 500 ms, OFF 1000 ms |
| MQTT disconnected | Two pulses separated by 500 ms, then OFF 2500 ms |
| Dashboard heartbeat missing | Three pulses separated by 500 ms, then OFF 2500 ms |
| Sensor communication fault | Four pulses separated by 500 ms, then OFF 2500 ms |
| All links and latest sensor acquisition healthy | ON 500 ms, OFF 500 ms continuously |

A failed acquisition switches the LED out of healthy mode even if cached sensor
values exist. A subsequent successful acquisition restores normal blinking.
The timer runs independently of the main loop. Physical LED and sensor behavior
still require verification on the installed device.

## Checks

```sh
node test/generic_modbus_decoder_test.js
node test/mqtt_long_outage_recovery_test.js
node test/reliability_contract_test.js
node test/live_status_page_test.js
g++ -std=c++11 -Wall -Wextra -I include test/status_led_pattern_test.cpp -o led-pattern-test
g++ -std=c++11 -Wall -Wextra -I test/status_led_stubs -I include test/status_led_service_test.cpp -o led-service-test
g++ -std=c++11 -Wall -Wextra -I include test/host/unit_sync_protocol_test.cpp -o unit-sync-test
```

Run the three compiled test executables as well. Device-stored credentials,
settings and uploaded profiles are not part of the source tree; the `units/`
folder holds what is needed to flash a unit again.

The archived Achilles documentation describes the original base. This README
describes Athena-4; older pin assignments in archived documents are historical.
