# Athena-4 - 30 December 2026

Athena-4 is Athena-3 with support for multi-channel units, where several
ESP32 boards share one carrier board and power supply. It also fixes three
sensor-fault weaknesses found in an audit. A single-board VibScope built
without a unit file behaves as Athena-3, apart from the audit fixes.

## Multi-channel units

### The problem

Each ESP32 of a 4-channel unit has its own setup AP. The WiFi and MQTT
settings had to be typed four times, and after every re-flash each board
came back with the built-in WTVB01 profile.

### Flashing

Double-click `Flash VibScope Unit.bat` in the project folder. It opens the
VibScope Unit Flasher window (`scripts/flash_unit_gui.py`):

1. Type a new unit name, or pick an existing unit from the list.
2. Choose the sensor profile for each slot and press **Save unit**.
3. Choose the COM port and press **Flash all slots**, or **Flash this slot**
   for one board. The window asks you to move the cable for each slot.

The launcher installs `pyserial` for the current user if it is missing; it
lists the COM ports and reads a board's current profile.

The same can be done from the command line with `scripts/flash_unit.py`,
which keeps the same files:

```sh
# First time: one profile per slot, in slot order.
python scripts/flash_unit.py --unit VS4-001 --port COM5 \
    --profiles witmotion_wtvb01 bx2601a_wz01m witmotion_wtvb01 banner_qm30vt3

# Later, all slots again (reads units/VS4-001.json).
python scripts/flash_unit.py --unit VS4-001 --port COM5

# Re-flash one board only.
python scripts/flash_unit.py --unit VS4-001 --port COM5 --slot 3
```

The first run creates two files in `units/`:

- `VS4-001.json` lists the profile of each slot. Edit it when a customer's
  sensor mix changes.
- `VS4-001.key` is the unit key. It is shared by all boards of the unit.

Back up the `units/` folder. It is in `.gitignore` and must never be pushed.
If a key file is lost, a re-flashed board cannot join the other boards of
that unit, and every board of the unit has to be flashed again.

Before flashing a board, the script reads which profile it runs now. If that
differs from the unit file, it asks before overwriting. This catches a sensor
that was changed in the field without updating the unit file.

Each board still gets its own serial, setup AP name and MQTT topic.

### Slot names

Each slot has a name, by default `<unit>-CH<slot>`, for example `VS4-001-CH1`.
You can give your own names in the flasher window (the Name column) or with
`--names` on the command line, for example `Pump 1 DE`. A name has 1 to 32
letters, digits, spaces, `-`, `_` or `.`, and every slot of a unit needs a
different name.

After flashing, a board uses its slot name as:

- its setup WiFi name, so the phone lists `VS4-001-CH1` instead of a serial;
- its identification name, which the dashboard shows, until you type
  another one on the setup page.

Both can still be changed on the board's setup page. The MQTT topic still uses
the serial, so the dashboard keeps one record per board. Older unit files
without names get the default names.

### Network settings at flashing (optional)

In the flasher window, tick **Set WiFi and MQTT at flashing** and fill in the
WiFi name and password, an Enterprise user if the site uses one, and the MQTT
broker, port, user and password. Every board flashed for the unit then starts
already configured and connects by itself, so the phone setup is not needed.

- The settings are kept in `units/<unit>.network.json`, next to the unit key.
  Keep the `units` folder private: it holds the WiFi and MQTT passwords.
- They are written only on the first boot after flashing. A board keeps any
  settings that were saved on it later.
- They carry a revision number that rises each time you change them. All
  boards flashed together agree, and a later change on any board's setup page
  still spreads to the others as before.
- The setup page still works as before, for example on site when the WiFi
  password changes.

### Setup

1. Power the whole unit.
2. Join any one board's setup AP and save the WiFi and MQTT settings.
3. That board sends them to the other boards. They save them and connect.

The Live Status section of every board's setup page lists each slot with its
profile, sensor state, WiFi and MQTT state, uptime and serial.

Only WiFi and MQTT settings are shared. The setup AP name and password,
identification name, poll interval and sensor profile stay with each board.
A profile is still changed from that board's own setup page.

### How the sharing works

- The boards talk over ESP-NOW, directly and without the router.
- Every message is encrypted and authenticated (AES-256-GCM) with the unit
  key. Two units side by side ignore each other.
- Settings carry a version number. The newest save on any board wins, and a
  board that was off or re-flashed copies the settings when it next hears
  the others.
- A board that cannot hear the others scans channels 1 to 13 for them, at most
  six times after each start. A single-slot unit never scans.

### Limits to know

- Boards hear each other reliably only while their setup APs are open, which
  is at least 10 minutes after power-up. After that the WiFi power saving
  makes reception unreliable. So commission or change a unit right after
  powering it up, and power-cycle the whole unit after replacing a board.
- The unit key sits in each board's flash. Someone with physical access and a
  programmer could read it, so treat a lost board like a lost password.
- This has been built and tested on a PC only. The radio link itself still
  needs a bench test with real boards.

## Sensor-fault audit fixes

1. **Calibration failed after a few bad frames.** After a failed read, the
   250 ms backoff made the next reads return at once without touching the
   bus, and each one counted as a calibration attempt. About 45 of the 250
   attempts could be lost to one bad frame, so a few frame errors at boot
   could fail calibration. Calibration now waits out the backoff.
2. **Rejected values looked like a wiring fault.** When the sensor answered
   but the profile rejected a value (invalidRaw, validRange or a non-finite
   number), the sample was dropped with no error text. The setup page then
   showed a communication fault with no reason. Such a value is now counted
   in `decodeRejectCount` and named in `lastError`.
3. **Slow sensors waited 60 s for calibration.** If the sensor did not answer
   the first read at boot, calibration retried only after 60 s. Sensors that
   share a supply with three other boards can start slowly, so the first
   retry is now after 10 s.

Checked and found sound: the frame parser and CRC check, the profile
validation, the UART recovery and the watchdog handling inside long reads.

Two risks remain and are not changed:

- A response that arrives after its timeout and after the 30 ms drain could
  be taken as the answer to the next request of the same length. This needs
  a sensor more than about 200 ms late and is unlikely.
- There is no detection of a sensor that answers but whose values freeze.
  The earlier stuck-sensor watchdog (Rev-A) was reverted on request.

Hardware note: four ESP32 boards and four sensors on one supply draw a large
current at power-up. A board that resets with reason 12 (brownout) points to
the supply, not the firmware. The slot overview shows each board's uptime,
so a board that keeps restarting is easy to spot.

## Build and tests

- `pio run -e athena-4` builds a plain board (flash 90.8%).
- A unit slot built by `flash_unit.py` uses 92.8% of flash.
- `achilles_current` and `achilles_invert` build with and without a unit file.
- Host tests: all node tests, the LED tests and the new
  `test/host/unit_sync_protocol_test.cpp` pass.

Athena-4 is the overlay `scripts/athena4_overlay.py`, applied after the
Athena-3 overlay to the hash-verified `backups/Achilles` archive, which is
untouched. The same overlay was applied to `src/main.cpp`.
