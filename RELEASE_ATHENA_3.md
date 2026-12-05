# Athena-3 - 5 December 2026

Athena-3 is Athena with a new Modbus error policy. Wiring, sensor profiles,
MQTT, the setup AP and the status LED are unchanged.

## Why

Athena handled one bad Modbus frame as if the sensor had failed. The next poll
waited 2 s, so a single CRC error removed about 20 samples at 10 Hz. Three
failed bulk reads in a row also forced slow split reads for 30 s. On a long or
slightly noisy RS485 line this looked like an unstable link, even when more
than 99% of frames were good.

## What changed

- A timeout, CRC error or incomplete frame is retried once at once. A Modbus
  exception is an answer from the sensor and is not retried.
- The 2 s fault cadence starts only after 3 complete acquisitions fail in a row.
  A disconnected sensor still drops to slow polling within about half a second.
- The 250 ms failure backoff now applies inside one acquisition. It no longer
  rejects the first read of the next poll.
- After a fallback to split reads, the bulk read is tried again after 10 s
  (it was 30 s).
- `/status` reports `retryCount`, `retryRecoveredCount` and
  `consecutiveFailedAcquisitions` in the sensor-bus section. A rising
  `retryRecoveredCount` means the line has frame errors that the retry hides,
  so the wiring should still be checked.

The frame parser, CRC check, response timeouts, UART restart after 10 failed
transactions and the 7 s recovery pause are unchanged.

## Expected effect

These figures come from a simulation of the polling logic at 9600 baud with the
firmware's own constants. They are not hardware measurements.

| Bad frames | Athena data lost | Athena-3 data lost |
| --- | --- | --- |
| 0.1% | 2% | 0.2% |
| 1% | 17% | 2% |
| 5% | 51% | 11% |

## Build

The change is the overlay `scripts/modbus_retry_overlay.py`. The build applies
it to the hash-verified `backups/Achilles` archive after the earlier Athena
overlays; the archive itself is untouched. The same overlay was applied to the
maintained `src/main.cpp`.

```sh
pio run -e athena-3
```

`athena`, `achilles` and `esp32dev` build the same Athena-3 firmware.
Uploading still erases the flash and allocates a new serial, as before.

## Not yet verified

The firmware compiles and the host tests pass. It has not been flashed or run
against a physical sensor. `ATHENA_MANIFEST.json` and
`artifacts/Athena-20261026/` describe the earlier Athena snapshot and are kept
for reference.
