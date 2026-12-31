# VibScope Flasher

**VibScope Flasher.exe** flashes VibScope boards, single or multi-channel. It is
one Windows program with the Athena-4 firmware and the sensor profiles inside.
Copy it to any Windows 10 or 11 PC and double-click it: no Python, PlatformIO,
drivers bundle or internet connection is needed. The PC needs the USB driver of
the board's USB chip (CP210x or CH340), which Windows normally installs by itself.

The window follows the vibscope.tech look: IBM Plex Sans and JetBrains Mono
(both under the SIL Open Font License, bundled in `vibscope_flasher/fonts/`
and loaded only while the program runs; nothing is installed), navy and blue
on white, square buttons. On a short screen the page scrolls.

## Flash a unit

1. Double-click **VibScope Flasher.exe**.
2. **Unit and boards**: type a unit name (for example `VS4-001`) or pick an
   existing one, set the number of boards, then give each board a name and a
   sensor profile. The name is the board's setup WiFi name and its name on the
   dashboard. Optionally set the **Setup WiFi password**: the password
   of every board's setup WiFi (8-63 characters). Leave it empty to use each
   board's serial (its last 12 characters) as before.
3. **WiFi and MQTT** (optional): tick the box and fill in the site WiFi and the
   MQTT broker. Every board then connects by itself after flashing. Leave it
   unticked to set WiFi and MQTT later on one board's setup page; the other
   boards copy it.
4. **Flash**: choose the USB port and click **Flash all boards**. The window asks
   you to connect each board in turn. Each board takes about 30 seconds.
5. Write the serial numbers from the summary on the boards' labels.

To re-flash one board, connect it and click **Flash** on its row.

Before it overwrites a board, the flasher reads what the board runs now. If the
board runs a different sensor profile or belongs to another unit or slot, it
asks first, so a sensor that was swapped in the field is not overwritten by
mistake. After flashing it restarts the board and checks that it reports the
right unit, slot, name and profile.

## What is written to a board

Every board gets the same firmware. The flasher erases the whole chip, writes
the firmware, and writes the board's own settings into the 64 KB `unitcfg`
flash area: unit name, slot number and count, slot name, the unit key, the
sensor profile, the optional WiFi/MQTT settings and the optional setup WiFi
password. See
`include/unit_settings.h` for the exact format.

A board's serial number is `TR-2607-12-` followed by its chip's MAC address
(12 hexadecimal digits, for example `TR-2607-12-246F28AABBCC`). It is unique,
and it stays the same when the board is flashed again, so the dashboard keeps
the device's history. Unless you set a setup WiFi password in the flasher, the
last 12 characters of the serial are the password of the board's setup WiFi.
A password changed later on a board's setup page is kept until the board is
flashed again.

## Your data: back it up

The flasher keeps its files in a folder named **VibScope Flasher data** next to
the .exe (or in your user profile if that folder cannot be written). The path
is shown at the top of the window, with **Open** and **Change...** buttons.

| File | What it holds |
| --- | --- |
| `units/<UNIT>.json` | The unit's boards: names and sensor profiles |
| `units/<UNIT>.key` | The unit key. Boards of a unit share WiFi settings only if they have the same key |
| `units/<UNIT>.network.json` | WiFi and MQTT settings, including passwords |
| `units/<UNIT>.flash-log.json` | Every board flashed: serial, MAC, profile, firmware, time |
| `logs/` | A log of each day's flashing |
| `sensor_profiles/` | Optional: your own sensor profiles; these win over the bundled ones |

Keep this folder backed up and private. If a unit's key is lost, a re-flashed
board can no longer join the other boards of that unit, and all of the unit's
boards must be flashed again. To use the flasher on another PC with the same
units, copy the .exe together with its data folder.

Unit files made with the earlier `scripts/flash_unit.py` work as they are:
point **Change...** at the folder that holds that `units/` folder (the firmware
repository).

## When something goes wrong

| Message | What to do |
| --- | --- |
| The board did not enter flashing mode | Hold **BOOT**, press and release **EN**, release **BOOT**, click **Try again**. Check that the USB cable carries data, not only power. |
| The port is in use by another program | Close the Arduino IDE, PlatformIO's serial monitor, PuTTY or a second flasher window. |
| No board found on a USB port | Plug the board in, wait for Windows to install the driver, click **Refresh**. |
| Flashed, but not confirmed | The board was written but its boot messages were not seen. Check its status LED; flash again if it does not start. |

Windows SmartScreen may warn about a new program from the internet the first
time. Choose **More info**, then **Run anyway**. The program is not code-signed.

## For developers

Build and run from source (Python 3.10 or newer, with Tk):

```sh
pip install -r flasher/requirements.txt
python flasher/prepare_firmware.py     # builds Athena-4 with PlatformIO and bundles it
python flasher/run_flasher.py
```

Tests (the settings format is checked against the firmware's own C++ parser):

```sh
cd flasher && python -m pytest -q tests
```

The .exe is built by GitHub Actions (`.github/workflows/flasher.yml`) on every
push: download it from the run's **VibScope-Flasher** artifact. Pushing a tag
named `flasher-v*` also publishes it as a release. To build it on a Windows PC:

```sh
pip install -r flasher/requirements-build.txt
python flasher/prepare_firmware.py
python flasher/build_exe.py            # writes flasher/dist/VibScope Flasher.exe
```

`VibScope Flasher.exe --self-test report.json` checks that the bundled
firmware, esptool, sensor profiles and window toolkit are all present.
