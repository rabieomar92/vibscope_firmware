"""Per-board unit settings image for the firmware's "unitcfg" partition.

The layout must match include/unit_settings.h in the firmware:

    u32 magic 0x43555356, u16 format 1, u16 reserved 0,
    u32 payload length, u32 CRC-32 of the payload (zlib.crc32),
    payload: records of (u8 tag, u16 length, value).

Network settings use the same encoding as the boards' ESP-NOW messages
(unitsync::encodeConfig): u32 version, u32 origin, seven length-prefixed
strings in a fixed order, u16 MQTT port.
"""

import struct
import zlib

MAGIC = 0x43555356
FORMAT = 1
HEADER = struct.Struct("<IHHII")
PARTITION_SIZE = 0x10000
MAX_SLOTS = 8

TAG_UNIT_ID = 1
TAG_SLOT = 2
TAG_SLOT_COUNT = 3
TAG_SLOT_NAME = 4
TAG_KEY = 5
TAG_PROFILE = 6
TAG_NETWORK = 7
TAG_AP_PASSWORD = 8

# Field limits from unitsync::NetworkConfig (bytes, UTF-8).
NETWORK_LIMITS = (("ssid", 32), ("password", 64), ("enterpriseUser", 127),
                  ("broker", 128), ("mqttUser", 64), ("mqttPassword", 64))


class SettingsError(ValueError):
    pass


def _text_ok(value, max_length):
    raw = value.encode("ascii", "strict") if value.isascii() else None
    if raw is None or not 1 <= len(raw) <= max_length:
        return False
    if raw[0] == 0x20 or raw[-1] == 0x20:
        return False
    return all(0x20 <= c <= 0x7E and c not in (0x22, 0x5C) for c in raw)


def _record(tag, value):
    if len(value) > 0xFFFF:
        raise SettingsError(f"settings record {tag} is too large")
    return struct.pack("<BH", tag, len(value)) + value


def _short_text(value, max_length, label):
    raw = value.encode("utf-8")
    if len(raw) > max_length or len(raw) > 255:
        raise SettingsError(f"{label} is longer than {max_length} bytes")
    if b"\x00" in raw:
        raise SettingsError(f"{label} contains a NUL character")
    return bytes([len(raw)]) + raw


def encode_network(network, revision):
    """Bytes of unitsync::encodeConfig for the flasher's network settings."""
    if revision < 1 or revision > 0xFFFFFFFF:
        raise SettingsError("network revision must be 1 or more")
    port = int(network.get("port", 1883))
    if not 1 <= port <= 65535:
        raise SettingsError("MQTT port must be 1-65535")
    out = struct.pack("<II", revision, 0)
    for field, limit in NETWORK_LIMITS:
        out += _short_text(str(network.get(field, "")), limit, field)
    return out + struct.pack("<H", port)


def ap_password_ok(password):
    """WPA2 passphrase rule, as the board's setup page: 8-63 printable ASCII."""
    return 8 <= len(password) <= 63 and all(0x20 <= ord(c) <= 0x7E for c in password)


def build(unit_id, slot, slot_count, slot_name, key, profile_text=None,
          network=None, network_revision=1, ap_password=""):
    """Return the settings image (bytes) for one board."""
    if not _text_ok(unit_id, 32):
        raise SettingsError("unit id must be 1-32 printable ASCII characters")
    if not 1 <= slot_count <= MAX_SLOTS or not 1 <= slot <= slot_count:
        raise SettingsError("slot number is out of range")
    if slot_name and not _text_ok(slot_name, 32):
        raise SettingsError("slot name must be 1-32 printable ASCII characters")
    if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
        raise SettingsError("unit key must be 32 bytes")
    payload = _record(TAG_UNIT_ID, unit_id.encode("ascii"))
    payload += _record(TAG_SLOT, bytes([slot]))
    payload += _record(TAG_SLOT_COUNT, bytes([slot_count]))
    if slot_name:
        payload += _record(TAG_SLOT_NAME, slot_name.encode("ascii"))
    payload += _record(TAG_KEY, bytes(key))
    if profile_text:
        payload += _record(TAG_PROFILE, profile_text.encode("utf-8"))
    if network:
        payload += _record(TAG_NETWORK, encode_network(network, network_revision))
    if ap_password:
        if not ap_password_ok(ap_password):
            raise SettingsError("setup WiFi password must be 8-63 printable ASCII characters")
        payload += _record(TAG_AP_PASSWORD, ap_password.encode("ascii"))
    image = HEADER.pack(MAGIC, FORMAT, 0, len(payload), zlib.crc32(payload) & 0xFFFFFFFF) + payload
    if len(image) > PARTITION_SIZE:
        raise SettingsError(f"settings are {len(image)} bytes; the partition holds {PARTITION_SIZE}")
    return image


def parse(image):
    """Decode an image (used by tests and to show what a board was given)."""
    if len(image) < HEADER.size:
        raise SettingsError("image is shorter than its header")
    magic, fmt, _, length, crc = HEADER.unpack_from(image)
    if magic != MAGIC or fmt != FORMAT:
        raise SettingsError("not a VibScope settings image")
    payload = image[HEADER.size:HEADER.size + length]
    if len(payload) != length or zlib.crc32(payload) & 0xFFFFFFFF != crc:
        raise SettingsError("settings checksum does not match")
    records = {}
    offset = 0
    while offset < length:
        tag, size = struct.unpack_from("<BH", payload, offset)
        offset += 3
        records[tag] = payload[offset:offset + size]
        offset += size
    return records
