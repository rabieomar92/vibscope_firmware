#pragma once

// Per-board unit settings, written by the VibScope Unit Flasher into the
// "unitcfg" flash partition. One firmware binary serves every board; this
// image tells the board which unit and slot it is, its name, the unit key,
// its sensor profile and optional WiFi/MQTT settings.
//
// Image layout (all integers little-endian):
//   offset 0   u32  magic 0x43555356 ("VSUC" in flash)
//   offset 4   u16  format (1)
//   offset 6   u16  reserved (0)
//   offset 8   u32  payload length in bytes
//   offset 12  u32  CRC-32 of the payload (zlib/IEEE, as Python zlib.crc32)
//   offset 16  payload: records of { u8 tag, u16 length, value[length] }
//
// Records: 1 unit id, 2 slot, 3 slot count, 4 slot name, 5 unit key (32 bytes),
// 6 sensor profile JSON, 7 network settings (unitsync::encodeConfig bytes),
// 8 setup AP password (optional; 8-63 printable ASCII, the WPA2 rule).
// Unknown tags are skipped so later flashers can add records.
//
// Host-testable: no Arduino or ESP-IDF headers.

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "unit_sync_protocol.h"

namespace unitsync {

constexpr uint32_t SETTINGS_MAGIC = 0x43555356;  // bytes 'V','S','U','C'
constexpr uint16_t SETTINGS_FORMAT = 1;
constexpr size_t SETTINGS_HEADER_BYTES = 16;
constexpr size_t SETTINGS_MAX_BYTES = 0x10000;  // the partition size
constexpr uint8_t SETTINGS_MAX_SLOTS = 8;

constexpr uint8_t TAG_UNIT_ID = 1;
constexpr uint8_t TAG_SLOT = 2;
constexpr uint8_t TAG_SLOT_COUNT = 3;
constexpr uint8_t TAG_SLOT_NAME = 4;
constexpr uint8_t TAG_KEY = 5;
constexpr uint8_t TAG_PROFILE = 6;
constexpr uint8_t TAG_NETWORK = 7;
constexpr uint8_t TAG_AP_PASSWORD = 8;

struct UnitSettings {
  bool valid;
  char unitId[33];
  uint8_t slot;
  uint8_t slotCount;
  char slotName[33];
  uint8_t key[32];
  char apPassword[64];  // empty: the board's factory password (serial digits)
  bool hasNetwork;
  NetworkConfig network;
  uint32_t profileOffset;  // from the start of the image; 0 = no profile
  uint32_t profileLength;
};

// Standard CRC-32 (reflected, polynomial 0xEDB88320), same as zlib.crc32.
inline uint32_t crc32(const uint8_t *data, size_t length, uint32_t crc = 0) {
  crc = ~crc;
  for (size_t i = 0; i < length; i++) {
    crc ^= data[i];
    for (int bit = 0; bit < 8; bit++) {
      crc = (crc >> 1) ^ (0xEDB88320U & (0U - (crc & 1U)));
    }
  }
  return ~crc;
}

// Reads the 16-byte header. Returns false for an erased or foreign partition.
inline bool readSettingsHeader(const uint8_t *in, size_t length,
                               uint32_t &payloadLength, uint32_t &payloadCrc) {
  if (in == nullptr || length < SETTINGS_HEADER_BYTES) return false;
  if (getU32(in) != SETTINGS_MAGIC || getU16(in + 4) != SETTINGS_FORMAT) return false;
  payloadLength = getU32(in + 8);
  payloadCrc = getU32(in + 12);
  return payloadLength > 0 && payloadLength <= SETTINGS_MAX_BYTES - SETTINGS_HEADER_BYTES;
}

// Names shown in WiFi lists and on the dashboard: printable ASCII, no quote
// or backslash, no space at either end.
inline bool settingsTextOk(const uint8_t *value, size_t length, size_t maxLength) {
  if (length == 0 || length > maxLength) return false;
  if (value[0] == ' ' || value[length - 1] == ' ') return false;
  for (size_t i = 0; i < length; i++) {
    const uint8_t c = value[i];
    if (c < 0x20 || c > 0x7E || c == '"' || c == '\\') return false;
  }
  return true;
}

// Parses a whole image (header and payload). On failure, out.valid is false
// and error (if given) names the reason in plain words.
inline bool parseSettings(const uint8_t *image, size_t length, UnitSettings &out,
                          const char **error = nullptr) {
  memset(&out, 0, sizeof(out));
  const char *problem = nullptr;
  uint32_t payloadLength = 0;
  uint32_t payloadCrc = 0;
  bool haveUnit = false, haveSlot = false, haveCount = false, haveKey = false;

  if (!readSettingsHeader(image, length, payloadLength, payloadCrc)) {
    problem = "no unit settings";
  } else if (length < SETTINGS_HEADER_BYTES + payloadLength) {
    problem = "settings image is truncated";
  } else if (crc32(image + SETTINGS_HEADER_BYTES, payloadLength) != payloadCrc) {
    problem = "settings checksum does not match";
  }

  size_t offset = SETTINGS_HEADER_BYTES;
  const size_t end = SETTINGS_HEADER_BYTES + payloadLength;
  while (problem == nullptr && offset < end) {
    if (end - offset < 3) {
      problem = "settings record header is truncated";
      break;
    }
    const uint8_t tag = image[offset];
    const uint16_t size = getU16(image + offset + 1);
    offset += 3;
    if (end - offset < size) {
      problem = "settings record is truncated";
      break;
    }
    const uint8_t *value = image + offset;
    switch (tag) {
      case TAG_UNIT_ID:
        if (!settingsTextOk(value, size, 32)) problem = "unit id is not valid";
        else { memcpy(out.unitId, value, size); out.unitId[size] = '\0'; haveUnit = true; }
        break;
      case TAG_SLOT:
        if (size != 1) problem = "slot record has the wrong size";
        else { out.slot = value[0]; haveSlot = true; }
        break;
      case TAG_SLOT_COUNT:
        if (size != 1) problem = "slot count record has the wrong size";
        else { out.slotCount = value[0]; haveCount = true; }
        break;
      case TAG_SLOT_NAME:
        if (!settingsTextOk(value, size, 32)) problem = "slot name is not valid";
        else { memcpy(out.slotName, value, size); out.slotName[size] = '\0'; }
        break;
      case TAG_KEY:
        if (size != sizeof(out.key)) problem = "unit key has the wrong size";
        else { memcpy(out.key, value, size); haveKey = true; }
        break;
      case TAG_PROFILE:
        if (size == 0) problem = "sensor profile is empty";
        else { out.profileOffset = (uint32_t)offset; out.profileLength = size; }
        break;
      case TAG_AP_PASSWORD: {
        bool printable = size >= 8 && size <= 63;
        for (size_t i = 0; printable && i < size; i++) printable = value[i] >= 0x20 && value[i] <= 0x7E;
        if (!printable) problem = "setup AP password is not valid";
        else { memcpy(out.apPassword, value, size); out.apPassword[size] = '\0'; }
        break;
      }
      case TAG_NETWORK:
        if (!decodeConfig(value, size, out.network)) problem = "network settings are not valid";
        else out.hasNetwork = true;
        break;
      default:
        break;  // a record from a newer flasher: skip
    }
    offset += size;
  }

  if (problem == nullptr) {
    if (!haveUnit || !haveSlot || !haveCount || !haveKey) {
      problem = "settings miss the unit, slot, slot count or key";
    } else if (out.slotCount < 1 || out.slotCount > SETTINGS_MAX_SLOTS ||
               out.slot < 1 || out.slot > out.slotCount) {
      problem = "slot number is out of range";
    }
  }
  if (problem == nullptr && out.slotName[0] == '\0') {
    // Default "<unit>-CH<slot>" when the flasher gave no name.
    char suffix[8];
    suffix[0] = '-'; suffix[1] = 'C'; suffix[2] = 'H';
    suffix[3] = (char)('0' + out.slot); suffix[4] = '\0';
    const size_t unitLength = strlen(out.unitId);
    if (unitLength + 4 > 32) {
      problem = "unit id is too long for a default slot name";
    } else {
      memcpy(out.slotName, out.unitId, unitLength);
      memcpy(out.slotName + unitLength, suffix, 5);
    }
  }
  if (problem != nullptr) {
    memset(&out, 0, sizeof(out));
    if (error != nullptr) *error = problem;
    return false;
  }
  out.valid = true;
  if (error != nullptr) *error = nullptr;
  return true;
}

}  // namespace unitsync
