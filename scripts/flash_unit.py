#!/usr/bin/env python3
"""Flash every board of one multi-channel VibScope unit, one slot at a time.

All boards of a unit get the same unit key, so they can share WiFi/MQTT
settings with each other over ESP-NOW. Each board gets its own slot number and
the sensor profile listed for that slot in the unit file.

First time for a unit (creates units/<UNIT>.json and units/<UNIT>.key):
    python scripts/flash_unit.py --unit VS4-001 --port COM5 \\
        --profiles witmotion_wtvb01 bx2601a_wz01m witmotion_wtvb01 banner_qm30vt3

Later, all slots again (reads the unit file):
    python scripts/flash_unit.py --unit VS4-001 --port COM5

Re-flash one board only:
    python scripts/flash_unit.py --unit VS4-001 --port COM5 --slot 3

Optional network settings (WiFi and MQTT) are kept in units/<UNIT>.network.json,
next to the key. When present and enabled, every flashed board starts already
configured and connects without the setup page. Set them in the window.

Each slot has a name, by default <UNIT>-CH<slot> (VS4-001-CH1). A board shows
it as its setup WiFi name and as its name on the dashboard. Give your own
names with --names when creating a unit, or edit the unit file. The window
(Flash VibScope Unit.bat) does all of this with buttons.

Keep the units/ folder backed up and out of git. If a unit's .key file is
lost, a re-flashed board can no longer join the other boards of that unit and
all of them must be flashed again with a new key.
"""

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
UNITS_DIR = PROJECT / "units"
PROFILES_DIR = PROJECT / "sensor_profiles"
IDENTITY_HEADER = PROJECT / "include" / "unit_identity.h"
STAGED_BUILD_IDENTITY = PROJECT / ".pio" / "original-achilles" / "include" / "build_identity.h"
DEFAULT_ENV = "athena-4"
PROFILE_MAX_BYTES = 12288  # SENSOR_PROFILE_UPLOAD_MAX_BYTES in the firmware
UNIT_NAME = re.compile(r"^[A-Za-z0-9_-]{1,24}$")
# A slot name becomes the board's setup WiFi name (SSID): 1-32 characters.
SLOT_NAME = re.compile(r"^[A-Za-z0-9_.-](?:[A-Za-z0-9 _.-]{0,30}[A-Za-z0-9_.-])?$")
RAW_DELIMITER = ")VSPROFILE\""


class FlashError(Exception):
    pass


# --- Unit file and key ---------------------------------------------------------

def network_path(unit):
    return UNITS_DIR / f"{unit}.network.json"


NETWORK_FIELDS = ("ssid", "password", "enterpriseUser", "broker", "port", "mqttUser", "mqttPassword")


def check_network(network):
    """Same rules as the board's setup page."""
    ssid = network.get("ssid", "")
    password = network.get("password", "")
    enterprise = network.get("enterpriseUser", "")
    if not 1 <= len(ssid.encode("utf-8")) <= 32:
        raise FlashError("WiFi name (SSID) must be 1-32 characters.")
    if enterprise:
        if not password:
            raise FlashError("Enterprise WiFi needs a password.")
        if len(enterprise.encode("utf-8")) > 127:
            raise FlashError("Enterprise username is longer than 127 characters.")
    elif password and not 8 <= len(password.encode("utf-8")) <= 63:
        raise FlashError("A WiFi password must be 8-63 characters, or empty for an open network.")
    if len(password.encode("utf-8")) > 64:
        raise FlashError("WiFi password is longer than 64 characters.")
    broker = network.get("broker", "")
    if not 1 <= len(broker.encode("utf-8")) <= 128:
        raise FlashError("MQTT broker must be 1-128 characters.")
    try:
        port = int(network.get("port", 1883))
    except (TypeError, ValueError):
        raise FlashError("MQTT port must be a number from 1 to 65535.") from None
    if not 1 <= port <= 65535:
        raise FlashError("MQTT port must be a number from 1 to 65535.")
    for field in ("mqttUser", "mqttPassword"):
        if len(network.get(field, "").encode("utf-8")) > 64:
            raise FlashError("MQTT user and password must be 64 characters or fewer.")


def load_network(unit):
    """Return the unit's network settings, or None when not set or disabled."""
    try:
        network = json.loads(network_path(unit).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as error:
        raise FlashError(f"{unit}.network.json is not valid JSON: {error}") from None
    if not network.get("enabled", True):
        return None
    check_network(network)
    return network


def read_network_file(unit):
    """Raw file contents for the window, including disabled settings."""
    try:
        return json.loads(network_path(unit).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_network(unit, network, enabled=True):
    """Save the settings. The revision rises whenever the settings change, so a
    board flashed later with new settings is not overruled by the old ones."""
    if enabled:
        check_network(network)
    old = read_network_file(unit)
    clean = {field: (int(network.get(field, 1883)) if field == "port" else str(network.get(field, "")))
             for field in NETWORK_FIELDS}
    changed = any(old.get(field) != clean[field] for field in NETWORK_FIELDS)
    revision = int(old.get("revision", 0)) + (1 if changed or not old else 0)
    document = {"enabled": bool(enabled), "revision": max(revision, 1), **clean}
    path = network_path(unit)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return document


def c_string(text):
    """A C string literal that holds any password safely."""
    out = []
    for byte in text.encode("utf-8"):
        char = chr(byte)
        if 32 <= byte < 127 and char not in '"\\?':
            out.append(char)
        else:
            out.append(f"\\{byte:03o}")
    return '"' + "".join(out) + '"'


def unit_paths(unit):
    return UNITS_DIR / f"{unit}.json", UNITS_DIR / f"{unit}.key", UNITS_DIR / f"{unit}.flash-log.json"


def profile_path(name):
    name = name[:-5] if name.endswith(".json") else name
    path = PROFILES_DIR / f"{name}.json"
    if not path.is_file():
        available = ", ".join(sorted(p.stem for p in PROFILES_DIR.glob("*.json") if p.stem != "schema-v3"))
        raise FlashError(f"Sensor profile '{name}' not found in sensor_profiles/. Available: {available}")
    return name, path


def load_profile(name):
    name, path = profile_path(name)
    text = path.read_text(encoding="utf-8")
    if len(text.encode("utf-8")) > PROFILE_MAX_BYTES:
        raise FlashError(f"Profile '{name}' is larger than the firmware's {PROFILE_MAX_BYTES}-byte limit.")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise FlashError(f"Profile '{name}' is not valid JSON: {error}") from None
    if document.get("schemaVersion") != 3 or not document.get("profileKey"):
        raise FlashError(f"Profile '{name}' must be schemaVersion 3 with a profileKey.")
    if RAW_DELIMITER in text:
        raise FlashError(f"Profile '{name}' contains the text {RAW_DELIMITER}, which cannot be embedded.")
    return document["profileKey"], text


def list_profiles():
    return sorted(p.stem for p in PROFILES_DIR.glob("*.json") if p.stem != "schema-v3")


def list_units():
    if not UNITS_DIR.is_dir():
        return []
    return sorted(p.stem for p in UNITS_DIR.glob("*.json") if not p.name.endswith(".flash-log.json"))


def default_slot_name(unit, slot):
    return f"{unit}-CH{slot}"


def check_slot_names(unit, slots):
    seen = set()
    for slot, entry in slots.items():
        name = entry["name"]
        if not SLOT_NAME.match(name):
            raise FlashError(f"Slot {slot} name '{name}' is not valid. Use 1-32 letters, digits, "
                             "spaces, '-', '_' or '.', with no space at either end.")
        if name.lower() in seen:
            raise FlashError(f"Two slots are named '{name}'. Each board needs its own name.")
        seen.add(name.lower())


def save_unit_file(unit, slots, customer=""):
    """Write units/<unit>.json from {slot: {"profile": ..., "name": ...}}."""
    if not UNIT_NAME.match(unit):
        raise FlashError("Unit names may use letters, digits, '-' and '_' only (24 characters at most).")
    numbers = sorted(slots)
    if not numbers or numbers != list(range(1, len(numbers) + 1)) or len(numbers) > 8:
        raise FlashError("A unit needs slots 1, 2, 3 ... with no gaps, 8 at most.")
    for entry in slots.values():
        load_profile(entry["profile"])
    check_slot_names(unit, slots)
    unit_file, _, _ = unit_paths(unit)
    unit_file.parent.mkdir(parents=True, exist_ok=True)
    document = {"unit": unit, "customer": customer,
                "slots": {str(slot): {"name": slots[slot]["name"], "profile": slots[slot]["profile"]}
                          for slot in numbers}}
    unit_file.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return unit_file


def read_customer(unit):
    unit_file, _, _ = unit_paths(unit)
    try:
        return json.loads(unit_file.read_text(encoding="utf-8")).get("customer", "")
    except (FileNotFoundError, json.JSONDecodeError):
        return ""


def append_flash_log(unit, entries):
    _, _, log_file = unit_paths(unit)
    log = json.loads(log_file.read_text(encoding="utf-8")) if log_file.exists() else []
    log.extend(entries)
    log_file.write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")


def upload(port, env, on_line=None):
    """Build and upload the firmware for the identity header now in place."""
    command = find_platformio() + ["run", "-e", env, "-t", "upload", "--upload-port", port]
    if on_line is None:
        return subprocess.run(command, cwd=PROJECT).returncode
    on_line("Running: " + " ".join(command))
    process = subprocess.Popen(command, cwd=PROJECT, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, errors="replace",
                               bufsize=1)
    for line in process.stdout:
        on_line(line.rstrip())
    return process.wait()


def create_unit_file(unit, profiles, unit_file, names=None):
    if not 1 <= len(profiles) <= 8:
        raise FlashError("--profiles needs one profile per slot, 1 to 8 slots.")
    if names and len(names) != len(profiles):
        raise FlashError("--names needs one name per slot, the same number as --profiles.")
    slots = {}
    for index, name in enumerate(profiles, start=1):
        profile_name, _ = profile_path(name)
        slot_name = names[index - 1] if names else default_slot_name(unit, index)
        slots[index] = {"profile": profile_name, "name": slot_name}
    save_unit_file(unit, slots)
    print(f"Created {unit_file.relative_to(PROJECT)} with {len(slots)} slots.")


def read_unit_file(unit_file):
    document = json.loads(unit_file.read_text(encoding="utf-8"))
    slots = document.get("slots") or {}
    if not slots or any(not key.isdigit() for key in slots):
        raise FlashError(f"{unit_file.name} must have a 'slots' object such as {{\"1\": \"witmotion_wtvb01\"}}.")
    numbers = sorted(int(key) for key in slots)
    if numbers != list(range(1, len(numbers) + 1)) or len(numbers) > 8:
        raise FlashError(f"{unit_file.name}: slots must be numbered 1, 2, 3 ... with no gaps (8 at most).")
    unit = unit_file.stem
    result = {}
    for key, value in slots.items():
        slot = int(key)
        if isinstance(value, str):  # older unit files: profile only
            value = {"profile": value}
        if not isinstance(value, dict) or not value.get("profile"):
            raise FlashError(f"{unit_file.name}: slot {slot} needs a profile.")
        result[slot] = {"profile": value["profile"],
                        "name": (value.get("name") or default_slot_name(unit, slot)).strip()}
    check_slot_names(unit, result)
    return result


def read_or_create_key(key_file):
    if key_file.exists():
        key_hex = key_file.read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{64}", key_hex):
            raise FlashError(f"{key_file.name} is damaged: it must hold 64 hexadecimal characters.")
        return bytes.fromhex(key_hex)
    key = secrets.token_bytes(32)
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key_file.write_text(key.hex() + "\n", encoding="utf-8")
    print(f"Created a new unit key in {key_file.relative_to(PROJECT)}. Back up the units/ folder.")
    return key


# --- Identity header -------------------------------------------------------------

def write_identity_header(unit, slot, slot_count, key, profile_text, slot_name=None, network=None):
    slot_name = slot_name or default_slot_name(unit, slot)
    if not SLOT_NAME.match(slot_name):
        raise FlashError(f"Slot name '{slot_name}' is not valid.")
    key_bytes = ", ".join(f"0x{byte:02X}" for byte in key)
    network_lines = ""
    if network:
        check_network(network)
        network_lines = (
            "#define VIBSCOPE_UNIT_HAS_NETWORK 1\n"
            f"#define VIBSCOPE_UNIT_NETWORK_REVISION {max(int(network.get('revision', 1)), 1)}U\n"
            f"#define VIBSCOPE_UNIT_WIFI_SSID {c_string(network['ssid'])}\n"
            f"#define VIBSCOPE_UNIT_WIFI_PASSWORD {c_string(network.get('password', ''))}\n"
            f"#define VIBSCOPE_UNIT_WIFI_ENTERPRISE_USER {c_string(network.get('enterpriseUser', ''))}\n"
            f"#define VIBSCOPE_UNIT_MQTT_BROKER {c_string(network['broker'])}\n"
            f"#define VIBSCOPE_UNIT_MQTT_PORT {int(network.get('port', 1883))}\n"
            f"#define VIBSCOPE_UNIT_MQTT_USER {c_string(network.get('mqttUser', ''))}\n"
            f"#define VIBSCOPE_UNIT_MQTT_PASSWORD {c_string(network.get('mqttPassword', ''))}\n")
    IDENTITY_HEADER.write_text(
        "#pragma once\n"
        "// Generated by scripts/flash_unit.py for one slot of one unit.\n"
        "// Holds the unit key: never commit this file. It is deleted after flashing.\n"
        f'#define VIBSCOPE_UNIT_ID "{unit}"\n'
        f"#define VIBSCOPE_UNIT_SLOT {slot}\n"
        f"#define VIBSCOPE_UNIT_SLOT_COUNT {slot_count}\n"
        f'#define VIBSCOPE_UNIT_SLOT_NAME "{slot_name}"\n'
        f"#define VIBSCOPE_UNIT_KEY_BYTES {{{key_bytes}}}\n"
        + network_lines +
        "#define VIBSCOPE_UNIT_HAS_PROFILE 1\n"
        "static const char VIBSCOPE_UNIT_PROFILE_JSON[] PROGMEM = R\"VSPROFILE(" + profile_text +
        ")VSPROFILE\";\n",
        encoding="utf-8")


def remove_identity_header():
    if IDENTITY_HEADER.exists():
        IDENTITY_HEADER.unlink()


# --- Board interaction -------------------------------------------------------------

def find_platformio():
    for candidate in (os.environ.get("PIO"), shutil.which("pio"), shutil.which("platformio")):
        if candidate:
            return [candidate]
    home = Path.home() / ".platformio" / "penv"
    for candidate in (home / "Scripts" / "platformio.exe", home / "Scripts" / "pio.exe",
                      home / "bin" / "platformio", home / "bin" / "pio"):
        if candidate.exists():
            return [str(candidate)]
    return [sys.executable, "-m", "platformio"]


def read_running_profile(port, seconds=6.0):
    """Reset the board and read its boot log for the active profile key."""
    try:
        import serial  # pyserial, installed with PlatformIO
    except ImportError:
        return None, "pyserial is not installed for this Python"
    try:
        with serial.Serial(port, 115200, timeout=0.2) as link:
            link.dtr = False
            link.rts = True   # EN low: hold the board in reset
            time.sleep(0.15)
            link.rts = False  # release: normal boot
            deadline = time.time() + seconds
            log = b""
            while time.time() < deadline:
                log += link.read(512)
                match = re.search(rb"Loaded '([^']+)'|using built-in '([^']+)'", log)
                if match:
                    found = match.group(1) or match.group(2)
                    return found.decode("utf-8", "replace"), None
    except Exception as error:  # port busy, unplugged, permissions
        return None, str(error)
    return None, "no profile line in the boot log"


def staged_serial():
    try:
        text = STAGED_BUILD_IDENTITY.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    match = re.search(r'#define IVSS_BUILD_SERIAL "([^"]+)"', text)
    return match.group(1) if match else None


def ask(prompt):
    try:
        return input(prompt).strip().lower()
    except EOFError:
        return "q"


def flash_slot(args, unit, slot, slot_count, key, entry, log):
    profile_key, profile_text = load_profile(entry["profile"])
    slot_name = entry["name"]
    print()
    print(f"=== {unit}  slot {slot} of {slot_count}  {slot_name}  profile {profile_key} ===")
    answer = ask(f"Connect slot {slot} to {args.port} and press Enter (s = skip, q = quit): ")
    if answer == "q":
        raise KeyboardInterrupt
    if answer == "s":
        print(f"Slot {slot} skipped.")
        return False

    if not args.no_check:
        running, problem = read_running_profile(args.port)
        if running is None:
            print(f"Could not read the board's current profile ({problem}). Continuing.")
        elif running != profile_key:
            print(f"WARNING: this board currently runs profile '{running}', "
                  f"but {unit}.json says '{profile_key}' for slot {slot}.")
            print("If the sensor was changed in the field, update the unit file first.")
            if ask("Flash anyway with the unit-file profile? [y/N]: ") != "y":
                print(f"Slot {slot} not flashed.")
                return False
        else:
            print(f"Board currently runs '{running}', which matches the unit file.")

    write_identity_header(unit, slot, slot_count, key, profile_text, slot_name, args.network)
    command = find_platformio() + ["run", "-e", args.env, "-t", "upload", "--upload-port", args.port]
    print("Running: " + " ".join(command))
    returncode = upload(args.port, args.env)
    remove_identity_header()
    if returncode != 0:
        raise FlashError(f"Upload of slot {slot} failed (exit code {returncode}). "
                         "Check the cable and port, then run again with --slot "
                         f"{slot}.")
    serial_number = staged_serial() or "unknown"
    log.append({"slot": slot, "name": slot_name, "serial": serial_number, "profile": profile_key,
                "flashedAt": datetime.now().isoformat(timespec="seconds"), "env": args.env})
    print(f"Slot {slot} flashed: {slot_name}, serial {serial_number}, profile {profile_key}.")
    return True


def main():
    parser = argparse.ArgumentParser(description="Flash all boards of one multi-channel VibScope unit.")
    parser.add_argument("--unit", required=True, help="unit name, for example VS4-001")
    parser.add_argument("--port", required=True, help="serial port, for example COM5")
    parser.add_argument("--slot", type=int, help="flash this slot only")
    parser.add_argument("--profiles", nargs="+",
                        help="profile per slot, in slot order; only when creating a new unit")
    parser.add_argument("--names", nargs="+",
                        help="name per slot, in slot order (default <UNIT>-CH<slot>); only with --profiles")
    parser.add_argument("--env", default=DEFAULT_ENV, help=f"PlatformIO environment (default {DEFAULT_ENV})")
    parser.add_argument("--no-check", action="store_true",
                        help="do not read the board's current profile before flashing")
    args = parser.parse_args()

    if not UNIT_NAME.match(args.unit):
        raise FlashError("Unit names may use letters, digits, '-' and '_' only (24 characters at most).")
    unit_file, key_file, log_file = unit_paths(args.unit)
    if args.profiles:
        if unit_file.exists():
            raise FlashError(f"{unit_file.name} already exists. Edit it to change a slot's profile, "
                             "or leave out --profiles.")
        create_unit_file(args.unit, args.profiles, unit_file, args.names)
    elif not unit_file.exists():
        raise FlashError(f"No unit file {unit_file.relative_to(PROJECT)}. Create it with --profiles, "
                         "one profile per slot.")
    if args.names and not args.profiles:
        raise FlashError("--names works only together with --profiles. To rename slots of an existing "
                         "unit, edit the unit file or use the window.")
    slots = read_unit_file(unit_file)
    for entry in slots.values():
        load_profile(entry["profile"])  # check every profile before touching a board
    if args.slot is not None and args.slot not in slots:
        raise FlashError(f"Slot {args.slot} is not in {unit_file.name} (slots 1 to {len(slots)}).")
    if args.slot is not None and not key_file.exists():
        raise FlashError(f"{key_file.name} is missing. The other boards use the lost key, so flash "
                         "every slot again (leave out --slot); a new key will be made.")
    key = read_or_create_key(key_file)
    args.network = load_network(args.unit)
    if args.network:
        print(f"Network from {args.unit}.network.json: WiFi '{args.network['ssid']}', "
              f"MQTT {args.network['broker']}:{args.network.get('port', 1883)}. "
              "The boards connect without the setup page.")
    else:
        print("No network settings for this unit: set WiFi and MQTT on one board's setup page after flashing.")

    log = json.loads(log_file.read_text(encoding="utf-8")) if log_file.exists() else []
    targets = [args.slot] if args.slot is not None else sorted(slots)
    flashed = []
    try:
        for slot in targets:
            entries = []
            if flash_slot(args, args.unit, slot, len(slots), key, slots[slot], entries):
                flashed.extend(entries)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        remove_identity_header()
        if flashed:
            log.extend(flashed)
            log_file.write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")

    print()
    print(f"Summary for {args.unit} (label the boards):")
    for entry in flashed:
        print(f"  slot {entry['slot']}: {entry['name']}  {entry['serial']}  {entry['profile']}")
    missing = [slot for slot in targets if slot not in {entry["slot"] for entry in flashed}]
    if missing:
        print("  not flashed: slot " + ", ".join(str(slot) for slot in missing))
    if flashed:
        print("Power the whole unit, join ONE board's setup AP and save WiFi/MQTT there. "
              "The other boards copy the settings.")


if __name__ == "__main__":
    try:
        main()
    except FlashError as error:
        remove_identity_header()
        print(f"ERROR: {error}")
        sys.exit(1)
