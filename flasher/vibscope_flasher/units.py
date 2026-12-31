"""Unit files, keys, network settings, sensor profiles and flash logs.

Same file formats as the earlier scripts/flash_unit.py, so existing units keep
working:  <data>/units/<UNIT>.json, <UNIT>.key, <UNIT>.network.json and
<UNIT>.flash-log.json.
"""

import json
import re
import secrets
from datetime import datetime
from pathlib import Path

from . import paths

PROFILE_MAX_BYTES = 12288  # SENSOR_PROFILE_UPLOAD_MAX_BYTES in the firmware
MAX_SLOTS = 8
UNIT_NAME = re.compile(r"^[A-Za-z0-9_-]{1,24}$")
# A slot name becomes the board's setup WiFi name (SSID): 1-32 characters.
SLOT_NAME = re.compile(r"^[A-Za-z0-9_.-](?:[A-Za-z0-9 _.-]{0,30}[A-Za-z0-9_.-])?$")
NETWORK_FIELDS = ("ssid", "password", "enterpriseUser", "broker", "port", "mqttUser", "mqttPassword")


class UnitError(Exception):
    """A problem the user can fix; the message is shown as it is."""


def default_slot_name(unit, slot):
    return f"{unit}-CH{slot}"


def check_unit_name(unit):
    if not UNIT_NAME.match(unit or ""):
        raise UnitError("Unit names may use letters, digits, '-' and '_' only, 24 characters at most.")


def check_slot_names(slots):
    seen = set()
    for slot in sorted(slots):
        name = slots[slot]["name"]
        if not SLOT_NAME.match(name):
            raise UnitError(f"Slot {slot} name '{name}' is not valid. Use 1-32 letters, digits, "
                            "spaces, '-', '_' or '.', with no space at either end.")
        if name.lower() in seen:
            raise UnitError(f"Two slots are named '{name}'. Each board needs its own name.")
        seen.add(name.lower())


def check_ap_password(password):
    """Empty keeps each board's factory password (its serial's last 12 characters)."""
    if password and not (8 <= len(password) <= 63 and all(0x20 <= ord(c) <= 0x7E for c in password)):
        raise UnitError("The setup WiFi password must be 8-63 characters: letters, digits, "
                        "spaces or symbols (no accented letters), or empty to use each board's serial.")


def check_network(network):
    """Same rules as the board's setup page."""
    def size(field):
        return len(str(network.get(field, "")).encode("utf-8"))

    ssid_size = size("ssid")
    password = str(network.get("password", ""))
    enterprise = str(network.get("enterpriseUser", ""))
    if not 1 <= ssid_size <= 32:
        raise UnitError("WiFi name (SSID) must be 1-32 characters.")
    if enterprise:
        if not password:
            raise UnitError("Enterprise WiFi needs a password.")
        if size("enterpriseUser") > 127:
            raise UnitError("Enterprise username is longer than 127 characters.")
        if size("password") > 64:
            raise UnitError("WiFi password is longer than 64 characters.")
    elif password and not 8 <= size("password") <= 63:
        raise UnitError("A WiFi password must be 8-63 characters, or empty for an open network.")
    if not 1 <= size("broker") <= 128:
        raise UnitError("MQTT broker must be 1-128 characters.")
    try:
        port = int(str(network.get("port", 1883)).strip())
    except ValueError:
        raise UnitError("MQTT port must be a number from 1 to 65535.") from None
    if not 1 <= port <= 65535:
        raise UnitError("MQTT port must be a number from 1 to 65535.")
    for field in ("mqttUser", "mqttPassword"):
        if size(field) > 64:
            raise UnitError("MQTT user and password must be 64 characters or fewer.")
    for field in NETWORK_FIELDS:
        if "\x00" in str(network.get(field, "")):
            raise UnitError("Network settings cannot contain NUL characters.")


class Store:
    """All files of the flasher's data folder."""

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.units_dir = self.data_dir / "units"
        self.custom_profiles_dir = self.data_dir / "sensor_profiles"

    # --- sensor profiles ---------------------------------------------------

    def _profile_dirs(self):
        dirs = [self.custom_profiles_dir]  # the user's own profiles win
        repo = paths.repo_dir()
        if repo is not None:
            dirs.append(repo / "sensor_profiles")
        dirs.append(paths.resource_dir() / "sensor_profiles")
        return dirs

    def list_profiles(self):
        names = set()
        for folder in self._profile_dirs():
            if folder.is_dir():
                names.update(p.stem for p in folder.glob("*.json") if p.stem != "schema-v3")
        return sorted(names)

    def profile_file(self, name):
        name = name[:-5] if name.endswith(".json") else name
        for folder in self._profile_dirs():
            candidate = folder / f"{name}.json"
            if candidate.is_file():
                return candidate
        raise UnitError(f"Sensor profile '{name}' was not found.")

    def load_profile(self, name):
        """Return (profileKey, text) after the firmware's own size and schema checks."""
        path = self.profile_file(name)
        raw = path.read_bytes()
        if len(raw) > PROFILE_MAX_BYTES:
            raise UnitError(f"Profile '{name}' is larger than the firmware's {PROFILE_MAX_BYTES}-byte limit.")
        try:
            text = raw.decode("utf-8")
            document = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise UnitError(f"Profile '{name}' is not valid JSON: {error}") from None
        if not isinstance(document, dict) or document.get("schemaVersion") != 3 or not document.get("profileKey"):
            raise UnitError(f"Profile '{name}' must be schemaVersion 3 with a profileKey.")
        return str(document["profileKey"]), text

    # --- units -------------------------------------------------------------

    def unit_file(self, unit):
        return self.units_dir / f"{unit}.json"

    def key_file(self, unit):
        return self.units_dir / f"{unit}.key"

    def network_file(self, unit):
        return self.units_dir / f"{unit}.network.json"

    def log_file(self, unit):
        return self.units_dir / f"{unit}.flash-log.json"

    def list_units(self):
        if not self.units_dir.is_dir():
            return []
        return sorted(p.stem for p in self.units_dir.glob("*.json")
                      if not p.name.endswith((".flash-log.json", ".network.json")))

    def read_ap_password(self, unit):
        try:
            document = json.loads(self.unit_file(unit).read_text(encoding="utf-8"))
            return str(document.get("setupApPassword", "")) if isinstance(document, dict) else ""
        except (OSError, ValueError):
            return ""

    def read_unit(self, unit):
        """Return (customer, {slot: {"name", "profile"}})."""
        path = self.unit_file(unit)
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise UnitError(f"No unit file for {unit}.") from None
        except (OSError, ValueError) as error:
            raise UnitError(f"{path.name} cannot be read: {error}") from None
        raw = document.get("slots") if isinstance(document, dict) else None
        if not isinstance(raw, dict) or not raw or any(not str(k).isdigit() for k in raw):
            raise UnitError(f"{path.name} has no valid 'slots' list.")
        numbers = sorted(int(k) for k in raw)
        if numbers != list(range(1, len(numbers) + 1)) or len(numbers) > MAX_SLOTS:
            raise UnitError(f"{path.name}: slots must be numbered 1, 2, 3 ... with no gaps, {MAX_SLOTS} at most.")
        slots = {}
        for key, value in raw.items():
            slot = int(key)
            if isinstance(value, str):  # older unit files: profile only
                value = {"profile": value}
            if not isinstance(value, dict) or not value.get("profile"):
                raise UnitError(f"{path.name}: slot {slot} needs a sensor profile.")
            slots[slot] = {"profile": str(value["profile"]),
                           "name": (str(value.get("name") or "") or default_slot_name(unit, slot)).strip()}
        return str(document.get("customer", "")), slots

    def check_unit(self, unit, slots):
        check_unit_name(unit)
        numbers = sorted(slots)
        if not numbers or numbers != list(range(1, len(numbers) + 1)) or len(numbers) > MAX_SLOTS:
            raise UnitError(f"A unit needs slots 1, 2, 3 ... with no gaps, {MAX_SLOTS} at most.")
        for slot in numbers:
            if not slots[slot].get("profile"):
                raise UnitError(f"Choose a sensor profile for slot {slot}.")
            self.load_profile(slots[slot]["profile"])
            if len(unit) + 4 > 32 and not slots[slot].get("name"):
                raise UnitError(f"Give slot {slot} a name of 32 characters at most.")
        check_slot_names(slots)

    def save_unit(self, unit, slots, customer="", ap_password=""):
        self.check_unit(unit, slots)
        check_ap_password(ap_password)
        document = {"unit": unit, "customer": customer, "setupApPassword": ap_password,
                    "slots": {str(s): {"name": slots[s]["name"], "profile": slots[s]["profile"]}
                              for s in sorted(slots)}}
        self._write_json(self.unit_file(unit), document)

    def read_key(self, unit):
        path = self.key_file(unit)
        if not path.exists():
            return None
        key_hex = path.read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{64}", key_hex):
            raise UnitError(f"{path.name} is damaged: it must hold 64 hexadecimal characters.")
        return bytes.fromhex(key_hex)

    def create_key(self, unit):
        if self.key_file(unit).exists():
            raise UnitError(f"{unit} already has a key.")
        key = secrets.token_bytes(32)
        self.units_dir.mkdir(parents=True, exist_ok=True)
        self._write_text(self.key_file(unit), key.hex() + "\n")
        return key

    def read_network(self, unit):
        """Raw network file for the window, including disabled settings."""
        try:
            document = json.loads(self.network_file(unit).read_text(encoding="utf-8"))
            return document if isinstance(document, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_network(self, unit, network, enabled):
        """Save the settings. The revision rises whenever they change, so a board
        flashed later with new settings is not overruled by older ones."""
        if enabled:
            check_network(network)
        old = self.read_network(unit)
        clean = {}
        for field in NETWORK_FIELDS:
            value = network.get(field, "")
            if field == "port":
                try:
                    value = int(str(value).strip() or 1883)
                except ValueError:
                    value = 1883
            clean[field] = value if field == "port" else str(value)
        changed = any(old.get(f) != clean[f] for f in NETWORK_FIELDS)
        revision = int(old.get("revision", 0) or 0) + (1 if changed or not old else 0)
        document = {"enabled": bool(enabled), "revision": max(revision, 1), **clean}
        self._write_json(self.network_file(unit), document)
        return document

    def append_log(self, unit, entry):
        path = self.log_file(unit)
        try:
            log = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(log, list):
                log = []
        except (OSError, ValueError):
            log = []
        entry = dict(entry, flashedAt=datetime.now().isoformat(timespec="seconds"))
        log.append(entry)
        self._write_json(path, log)

    def last_flashes(self, unit):
        """Latest log entry per slot, for the window."""
        try:
            log = json.loads(self.log_file(unit).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        latest = {}
        for entry in log if isinstance(log, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("slot"), int):
                latest[entry["slot"]] = entry
        return latest

    # --- atomic writes -------------------------------------------------------

    def _write_text(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(text, encoding="utf-8")
        temp.replace(path)

    def _write_json(self, path, document):
        self._write_text(path, json.dumps(document, indent=2) + "\n")
