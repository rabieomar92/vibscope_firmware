"""One board, start to finish: check, identify, write, confirm.

Runs on a worker thread. It reports through callbacks and never touches the
window directly. Each step checks the cancel flag; a write that has started
always finishes, because stopping esptool mid-write leaves a blank board.
"""

import time
from dataclasses import dataclass, field

from . import board, settings_image


@dataclass
class SlotJob:
    port: str
    unit: str
    slot: int
    slot_count: int
    name: str
    key: bytes
    profile_name: str
    profile_key: str
    profile_text: str
    network: dict = None
    network_revision: int = 1
    ap_password: str = ""
    check_current: bool = True
    confirmed_mismatch: bool = False


@dataclass
class SlotResult:
    ok: bool
    status: str
    serial: str = ""
    mac: str = ""
    verified: bool = False
    needs_confirmation: str = ""  # a question for the user; nothing was written
    warnings: list = field(default_factory=list)


class Reporter:
    """Callbacks the window provides (all called from the worker thread)."""

    def __init__(self, log, stage, progress):
        self.log, self.stage, self.progress = log, stage, progress


def run(job, firmware, report, cancel):
    def check_cancel():
        if cancel.is_set():
            raise board.Cancelled()

    try:
        image = settings_image.build(job.unit, job.slot, job.slot_count, job.name, job.key,
                                     job.profile_text, job.network, job.network_revision,
                                     job.ap_password)

        # 1. What does this board run now? A different sensor profile usually
        #    means the sensor was swapped in the field; ask before overwriting.
        if job.check_current and not job.confirmed_mismatch:
            report.stage("Reading the board's current settings")
            current = board.read_boot_log(job.port, seconds=6.0, cancel=cancel,
                                          until=lambda info: bool(info.profile and info.serial))
            if current.empty:
                report.log("No readable boot log (blank board or another firmware). Continuing.")
            else:
                report.log(f"Board now runs: serial {current.serial or '?'}, profile {current.profile or '?'}"
                           + (f", unit {current.unit} slot {current.slot}" if current.unit else ""))
                problems = []
                if current.profile and current.profile != job.profile_key:
                    problems.append(f"it runs sensor profile '{current.profile}', but slot {job.slot} "
                                    f"is set to '{job.profile_key}'")
                if current.unit and (current.unit != job.unit or current.slot != job.slot):
                    problems.append(f"it is currently {current.unit} slot {current.slot}")
                if problems:
                    return SlotResult(False, "waiting for your answer", serial=current.serial,
                                      needs_confirmation="This board " + " and ".join(problems) + ".")
            check_cancel()

        # 2. Identify the chip: its MAC is its serial number.
        report.stage("Connecting to the board")
        try:
            chip = board.identify(job.port, report.log)
        except board.BoardError:
            report.log(f"Retrying the connection at {board.SAFE_BAUD} baud.")
            check_cancel()
            chip = board.identify(job.port, report.log, baud=board.SAFE_BAUD)
        report.log(f"{chip.chip}, MAC {chip.mac}, flash {chip.flash_size}: serial {chip.serial}")
        size = board.flash_size_bytes(chip.flash_size)
        if size is not None and size < firmware.settings_offset + firmware.settings_size:
            raise board.BoardError(f"This board has {chip.flash_size} of flash; VibScope needs 4 MB.")
        check_cancel()

        # 3. Erase and write. Not cancellable once started.
        report.stage("Erasing and writing (about 30 s)")
        try:
            board.write(job.port, firmware, image, report.log, report.progress)
        except board.BoardError as first:
            if "did not enter flashing mode" in str(first) or "in use" in str(first):
                raise
            report.log(f"Write failed ({first}). Trying once more at {board.SAFE_BAUD} baud.")
            board.write(job.port, firmware, image, report.log, report.progress, baud=board.SAFE_BAUD)

        # 4. Confirm the new firmware booted with the right settings. The board
        #    is written by now, so a problem here is a warning, never a failure.
        report.stage("Checking the board starts correctly")
        result = SlotResult(True, "flashed", serial=chip.serial, mac=chip.mac)
        booted = board.BootInfo()
        for attempt in range(2):
            try:
                time.sleep(0.4)  # let Windows release the port esptool just closed
                booted = board.read_boot_log(
                    job.port, seconds=15.0,
                    until=lambda info: bool(info.serial and info.profile and (info.unit or info.unit_problem)))
                break
            except board.BoardError as error:
                if attempt == 1:
                    report.log(f"Could not read the board after flashing: {error}")
        if booted.empty:
            result.warnings.append("Flashed, but no boot log was seen, so the result is not confirmed. "
                                   "Check the board's status LED.")
            result.status = "flashed (not confirmed)"
            return result
        if booted.serial and booted.serial != chip.serial:
            result.warnings.append(f"The board reports serial {booted.serial}, expected {chip.serial}.")
        if booted.unit_problem:
            result.warnings.append("The board did not accept its unit settings: " + booted.unit_problem)
        elif booted.unit != job.unit or booted.slot != job.slot or booted.name != job.name:
            result.warnings.append(f"The board reports {booted.unit or '?'} slot {booted.slot} "
                                   f"'{booted.name}', expected {job.unit} slot {job.slot} '{job.name}'.")
        expected_password = "custom" if job.ap_password else "serial"
        if booted.ap_password and booted.ap_password != expected_password:
            result.warnings.append(f"The board reports a {booted.ap_password} setup WiFi password, "
                                   f"expected {expected_password}.")
        if booted.profile and booted.profile != job.profile_key:
            result.warnings.append(f"The board runs profile '{booted.profile}', expected '{job.profile_key}'.")
        result.verified = not result.warnings and bool(booted.unit and booted.profile)
        result.status = "flashed and checked" if result.verified else "flashed, check the warnings"
        return result

    except board.Cancelled:
        return SlotResult(False, "stopped before writing")
    except (board.BoardError, settings_image.SettingsError) as error:
        return SlotResult(False, "failed", warnings=[str(error)])
    except Exception as error:  # never let a surprise kill the worker silently
        return SlotResult(False, "failed", warnings=[f"Unexpected error: {type(error).__name__}: {error}"])
