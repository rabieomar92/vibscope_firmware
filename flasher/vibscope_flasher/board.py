"""Talk to one ESP32 board: read its boot log, identify it, flash it.

Flashing uses esptool as a library (bundled in the .exe), with the same image
layout and flags as PlatformIO's upload: full erase, dio, 40 MHz, 4 MB,
bootloader at 0x1000, partition table at 0x8000, boot_app0 at 0xE000, the
application at 0x10000, plus this board's unit settings at 0x3E0000.
"""

import contextlib
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import serial
from serial.tools import list_ports

SERIAL_PREFIX = "TR-2607-12-"
FAST_BAUD = 460800
SAFE_BAUD = 115200

IDENTITY_LINE = re.compile(r"\[Identity\] Firmware serial/device ID: (\S+)")
UNIT_LINE = re.compile(r"\[Unit\] Settings: unit (\S+) slot (\d+) of (\d+), name '([^']*)'")
AP_PASSWORD_LINE = re.compile(r"\[Unit\] Settings: [^\r\n]*setup password (custom|serial)")
NO_UNIT_LINE = re.compile(r"\[Unit\] (No unit settings[^\r\n]*|Unit settings rejected: [^\r\n]*)")
PROFILE_LINE = re.compile(r"\[Profile\] (?:Loaded '([^']+)'|No validated uploaded profile; using built-in '([^']+)')")


class BoardError(Exception):
    """A flashing problem with a plain explanation for the user."""


class Cancelled(Exception):
    pass


@dataclass
class BootInfo:
    serial: str = ""
    unit: str = ""
    slot: int = 0
    slot_count: int = 0
    name: str = ""
    profile: str = ""
    ap_password: str = ""  # "custom", "serial" or "" (older firmware)
    unit_problem: str = ""
    lines: list = field(default_factory=list)

    @property
    def empty(self):
        return not (self.serial or self.unit or self.profile or self.unit_problem)


def list_serial_ports():
    """[(device, description)] with USB adapters first."""
    ports = []
    for port in list_ports.comports():
        description = port.description or port.device
        usb = port.vid is not None
        if "bluetooth" in description.lower():
            continue  # Windows' Bluetooth serial links are never a board
        ports.append((not usb, port.device, description))
    ports.sort(key=lambda item: (item[0], _natural(item[1])))
    return [(device, description) for _, device, description in ports]


def _natural(text):
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]


def serial_from_mac(mac):
    """'24:6f:28:aa:bb:cc' -> 'TR-2607-12-246F28AABBCC' (as the firmware does)."""
    digits = re.sub(r"[^0-9A-Fa-f]", "", mac).upper()
    if len(digits) != 12:
        raise BoardError(f"Unexpected MAC address '{mac}'.")
    return SERIAL_PREFIX + digits


def parse_boot_log(text, info=None):
    info = info or BootInfo()
    if (match := IDENTITY_LINE.search(text)):
        info.serial = match.group(1)
    if (match := UNIT_LINE.search(text)):
        info.unit, info.name = match.group(1), match.group(4)
        info.slot, info.slot_count = int(match.group(2)), int(match.group(3))
    if (match := AP_PASSWORD_LINE.search(text)):
        info.ap_password = match.group(1)
    if (match := NO_UNIT_LINE.search(text)):
        info.unit_problem = match.group(1).strip()
    if (match := PROFILE_LINE.search(text)):
        info.profile = match.group(1) or match.group(2)
    return info


def _open_port(port, baud=115200):
    try:
        link = serial.Serial()
        link.port = port
        link.baudrate = baud
        link.timeout = 0.1
        link.dtr = False  # keep IO0 high: normal boot, not download mode
        link.rts = False
        link.open()
        return link
    except serial.SerialException as error:
        raise BoardError(_port_problem(port, str(error))) from None


def _port_problem(port, detail):
    lowered = detail.lower()
    if "access is denied" in lowered or "permission" in lowered or "busy" in lowered:
        return (f"{port} is in use by another program. Close the Arduino IDE, PlatformIO serial "
                "monitor, PuTTY or another flasher window, then try again.")
    if "could not open" in lowered or "no such file" in lowered or "filenotfound" in lowered:
        return f"{port} is not available. Check the USB cable and press Refresh."
    return f"{port}: {detail}"


def read_boot_log(port, seconds=8.0, until=None, cancel=None):
    """Reset the board into normal boot and collect its boot log.

    until(info) -> True stops early once everything needed has been seen."""
    info = BootInfo()
    link = _open_port(port)
    buffer = b""
    try:
        link.rts = True   # EN low: hold in reset (DTR low keeps IO0 high)
        time.sleep(0.12)
        link.reset_input_buffer()
        link.rts = False  # release: normal boot
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            chunk = link.read(1024)
            if chunk:
                buffer += chunk
                text = buffer.decode("utf-8", "replace")
                parse_boot_log(text, info)
                if until is not None and until(info):
                    break
    except serial.SerialException as error:
        raise BoardError(_port_problem(port, str(error))) from None
    finally:
        with contextlib.suppress(Exception):
            link.close()
    info.lines = [line for line in buffer.decode("utf-8", "replace").splitlines() if line.strip()][-200:]
    return info


class _LineWriter:
    """File-like object that turns esptool's output into whole lines."""

    def __init__(self, on_line):
        self.on_line = on_line
        self.pending = ""
        self.lines = []

    def write(self, text):
        self.pending += text
        while True:
            cut = min((i for i in (self.pending.find("\n"), self.pending.find("\r")) if i >= 0), default=-1)
            if cut < 0:
                break
            line, self.pending = self.pending[:cut], self.pending[cut + 1:]
            if line.strip():
                self.lines.append(line)
                self.on_line(line)
        return len(text)

    def flush(self):
        pass

    def isatty(self):
        return False

    def close_line(self):
        if self.pending.strip():
            self.lines.append(self.pending)
            self.on_line(self.pending)
        self.pending = ""


_ESPTOOL_LOCK = threading.Lock()  # esptool output capture is process-wide


def run_esptool(arguments, on_line):
    """Run one esptool command in this process; return its output lines."""
    import esptool  # imported late: keeps the window quick to open

    writer = _LineWriter(on_line)
    with _ESPTOOL_LOCK, contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
        try:
            esptool.main(arguments)
        except SystemExit as stop:
            writer.close_line()
            if stop.code not in (0, None):
                raise BoardError(_esptool_problem(writer.lines, f"esptool stopped (code {stop.code})")) from None
        except Exception as error:  # esptool.FatalError, serial errors
            writer.close_line()
            raise BoardError(_esptool_problem(writer.lines, str(error))) from None
    writer.close_line()
    return writer.lines


def _esptool_problem(lines, detail):
    text = (detail + "\n" + "\n".join(lines[-15:])).lower()
    if "failed to connect" in text or "no serial data received" in text or "wrong boot mode" in text:
        return ("The board did not enter flashing mode. Hold the BOOT button, press and release EN "
                "(or RESET), release BOOT, then click Flash again. Also check the USB cable carries data.")
    if "could not open port" in text or "access is denied" in text or "permissionerror" in text:
        return ("The port is in use by another program. Close the Arduino IDE, any serial monitor "
                "or other flasher, then try again.")
    if "md5 of file does not match" in text or ("hash of data" in text and "verified" not in text):
        return "Verification after writing failed. Try a shorter or better USB cable, then flash again."
    if "timed out" in text or "serial exception" in text or "device disconnected" in text:
        return "The connection to the board broke while flashing. Check the cable and flash again."
    return "Flashing failed: " + detail


@dataclass
class ChipInfo:
    mac: str
    serial: str
    chip: str
    flash_size: str


def identify(port, on_line, baud=FAST_BAUD):
    lines = run_esptool(["--chip", "esp32", "--port", port, "--baud", str(baud),
                         "--before", "default_reset", "--after", "no_reset", "flash_id"], on_line)
    text = "\n".join(lines)
    mac = re.search(r"MAC:\s*([0-9a-fA-F:]{17})", text)
    if not mac:
        raise BoardError("The board answered but did not report its MAC address.")
    chip = re.search(r"Chip is ([^\r\n]+)", text)
    size = re.search(r"Detected flash size:\s*(\S+)", text)
    return ChipInfo(mac=mac.group(1).lower(), serial=serial_from_mac(mac.group(1)),
                    chip=chip.group(1).strip() if chip else "ESP32",
                    flash_size=size.group(1) if size else "unknown")


def flash_size_bytes(label):
    match = re.fullmatch(r"(\d+)\s*([KM])B", label.strip().upper())
    if not match:
        return None
    return int(match.group(1)) * (1024 if match.group(2) == "K" else 1024 * 1024)


def write(port, firmware, settings_image, on_line, on_progress, baud=FAST_BAUD):
    """Erase the chip and write the firmware and this board's settings."""
    with tempfile.TemporaryDirectory(prefix="vibscope-") as temp:
        settings_path = Path(temp) / "unitcfg.bin"
        settings_path.write_bytes(settings_image)
        images = list(firmware.images) + [(firmware.settings_offset, settings_path)]
        sizes = [path.stat().st_size for _, path in images]
        total = float(sum(sizes))
        done_before = [sum(sizes[:i]) for i in range(len(sizes))]
        state = {"index": -1}

        def line(text):
            if text.startswith("Compressed ") or text.startswith("Writing at 0x"):
                if text.startswith("Compressed "):
                    state["index"] = min(state["index"] + 1, len(images) - 1)
                match = re.search(r"\((\d+) ?%\)", text)
                if match and state["index"] >= 0:
                    index = state["index"]
                    part = sizes[index] * int(match.group(1)) / 100.0
                    on_progress(min(99.0, 100.0 * (done_before[index] + part) / total))
            if text.startswith("Erasing flash"):
                on_progress(0.0)
            on_line(text)

        arguments = ["--chip", "esp32", "--port", port, "--baud", str(baud),
                     "--before", "default_reset", "--after", "hard_reset",
                     "write_flash", "--erase-all", "-z",
                     "--flash_mode", firmware.flash_mode, "--flash_freq", firmware.flash_freq,
                     "--flash_size", firmware.flash_size]
        for offset, path in images:
            arguments += [f"0x{offset:X}", str(path)]
        lines = run_esptool(arguments, line)
        verified = sum(1 for text in lines if "Hash of data verified" in text)
        if verified < len(images):
            raise BoardError("esptool did not confirm every written image. Flash this board again.")
        settings_path.write_bytes(b"\0" * len(settings_image))  # holds the unit key
    on_progress(100.0)
