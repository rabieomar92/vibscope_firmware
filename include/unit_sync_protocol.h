#pragma once

// Athena-4 unit sync wire format. Pure C++ with no Arduino or ESP-IDF
// dependency, so the host test can check framing, encoding, fragmentation and
// version ordering. Encryption and the radio live in unit_sync.h.
//
// One logical message is: nonce(12) || AES-256-GCM ciphertext || tag(16).
// It is split into at most MAX_FRAGMENTS ESP-NOW frames. Every frame starts
// with a 14-byte header; its first 12 bytes are the GCM additional data, so a
// frame cannot be moved to another unit, message type or message id.

#include <cstddef>
#include <cstdint>
#include <cstring>

namespace unitsync {

constexpr uint16_t MAGIC = 0x5653;  // "VS"
constexpr uint8_t PROTOCOL = 2;  // 2: beacon carries the slot name
constexpr uint8_t TYPE_BEACON = 1;
constexpr uint8_t TYPE_CONFIG = 2;

constexpr size_t HEADER_BYTES = 14;
constexpr size_t GCM_AAD_BYTES = 12;
constexpr size_t GCM_NONCE_BYTES = 12;
constexpr size_t GCM_TAG_BYTES = 16;
constexpr size_t MAX_FRAME_BYTES = 250;  // ESP_NOW_MAX_DATA_LEN
constexpr size_t MAX_FRAGMENT_DATA = MAX_FRAME_BYTES - HEADER_BYTES;
constexpr uint8_t MAX_FRAGMENTS = 3;
constexpr size_t MAX_BLOB_BYTES = MAX_FRAGMENT_DATA * MAX_FRAGMENTS;
constexpr size_t MAX_PLAINTEXT_BYTES = MAX_BLOB_BYTES - GCM_NONCE_BYTES - GCM_TAG_BYTES;

constexpr uint8_t FLAG_SENSOR_OK = 0x01;
constexpr uint8_t FLAG_STA_UP = 0x02;
constexpr uint8_t FLAG_MQTT_UP = 0x04;
constexpr uint8_t FLAG_CONFIGURED = 0x08;
constexpr uint8_t FLAG_AP_OPEN = 0x10;

inline void putU16(uint8_t *out, uint16_t value) {
  out[0] = (uint8_t)value;
  out[1] = (uint8_t)(value >> 8);
}

inline void putU32(uint8_t *out, uint32_t value) {
  for (uint8_t i = 0; i < 4; i++) out[i] = (uint8_t)(value >> (8U * i));
}

inline uint16_t getU16(const uint8_t *in) {
  return (uint16_t)(in[0] | ((uint16_t)in[1] << 8));
}

inline uint32_t getU32(const uint8_t *in) {
  uint32_t value = 0;
  for (uint8_t i = 0; i < 4; i++) value |= (uint32_t)in[i] << (8U * i);
  return value;
}

struct Header {
  uint16_t magic;
  uint8_t protocol;
  uint8_t type;
  uint32_t unitTag;
  uint32_t messageId;
  uint8_t fragmentIndex;
  uint8_t fragmentCount;
};

inline void writeHeader(uint8_t *out, const Header &header) {
  putU16(out, header.magic);
  out[2] = header.protocol;
  out[3] = header.type;
  putU32(out + 4, header.unitTag);
  putU32(out + 8, header.messageId);
  out[12] = header.fragmentIndex;
  out[13] = header.fragmentCount;
}

// Accepts only this protocol, this unit and a sane fragment position.
inline bool readHeader(const uint8_t *in, size_t length, uint32_t unitTag,
                       Header &header) {
  if (in == nullptr || length <= HEADER_BYTES || length > MAX_FRAME_BYTES) {
    return false;
  }
  header.magic = getU16(in);
  header.protocol = in[2];
  header.type = in[3];
  header.unitTag = getU32(in + 4);
  header.messageId = getU32(in + 8);
  header.fragmentIndex = in[12];
  header.fragmentCount = in[13];
  return header.magic == MAGIC && header.protocol == PROTOCOL &&
         (header.type == TYPE_BEACON || header.type == TYPE_CONFIG) &&
         header.unitTag == unitTag && header.fragmentCount >= 1 &&
         header.fragmentCount <= MAX_FRAGMENTS &&
         header.fragmentIndex < header.fragmentCount;
}

inline uint8_t fragmentCountFor(size_t blobLength) {
  if (blobLength == 0 || blobLength > MAX_BLOB_BYTES) return 0;
  return (uint8_t)((blobLength + MAX_FRAGMENT_DATA - 1) / MAX_FRAGMENT_DATA);
}

// --- Length-prefixed fields ------------------------------------------------

class Writer {
 public:
  Writer(uint8_t *out, size_t capacity) : out_(out), capacity_(capacity) {}
  void u8(uint8_t value) {
    if (!room(1)) return;
    out_[length_++] = value;
  }
  void u16(uint16_t value) {
    if (!room(2)) return;
    putU16(out_ + length_, value);
    length_ += 2;
  }
  void u32(uint32_t value) {
    if (!room(4)) return;
    putU32(out_ + length_, value);
    length_ += 4;
  }
  void text(const char *value, size_t maxLength) {
    const size_t length = value == nullptr ? 0 : strnlen(value, maxLength + 1);
    if (length > maxLength || length > 255) {
      failed_ = true;
      return;
    }
    u8((uint8_t)length);
    if (!room(length)) return;
    if (length > 0) memcpy(out_ + length_, value, length);
    length_ += length;
  }
  size_t finish() const { return failed_ ? 0 : length_; }

 private:
  bool room(size_t bytes) {
    if (failed_ || capacity_ - length_ < bytes) {
      failed_ = true;
      return false;
    }
    return true;
  }
  uint8_t *out_;
  size_t capacity_;
  size_t length_ = 0;
  bool failed_ = false;
};

class Reader {
 public:
  Reader(const uint8_t *in, size_t length) : in_(in), length_(length) {}
  uint8_t u8() {
    if (!room(1)) return 0;
    return in_[offset_++];
  }
  uint16_t u16() {
    if (!room(2)) return 0;
    const uint16_t value = getU16(in_ + offset_);
    offset_ += 2;
    return value;
  }
  uint32_t u32() {
    if (!room(4)) return 0;
    const uint32_t value = getU32(in_ + offset_);
    offset_ += 4;
    return value;
  }
  // Copies into out[outSize], always NUL-terminated. Rejects embedded NULs.
  void text(char *out, size_t outSize) {
    out[0] = '\0';
    const uint8_t length = u8();
    if (failed_ || length >= outSize || !room(length)) {
      failed_ = true;
      return;
    }
    if (length > 0 && memchr(in_ + offset_, 0, length) != nullptr) {
      failed_ = true;
      return;
    }
    memcpy(out, in_ + offset_, length);
    out[length] = '\0';
    offset_ += length;
  }
  bool ok() const { return !failed_ && offset_ == length_; }

 private:
  bool room(size_t bytes) {
    if (failed_ || length_ - offset_ < bytes) {
      failed_ = true;
      return false;
    }
    return true;
  }
  const uint8_t *in_;
  size_t length_;
  size_t offset_ = 0;
  bool failed_ = false;
};

// --- Shared network settings -------------------------------------------------

struct NetworkConfig {
  uint32_t version;
  uint32_t origin;
  char ssid[33];
  char password[65];
  char enterpriseUser[128];
  char broker[129];
  char mqttUser[65];
  char mqttPassword[65];
  uint16_t mqttPort;
};

inline size_t encodeConfig(const NetworkConfig &config, uint8_t *out,
                           size_t capacity) {
  Writer writer(out, capacity);
  writer.u32(config.version);
  writer.u32(config.origin);
  writer.text(config.ssid, 32);
  writer.text(config.password, 64);
  writer.text(config.enterpriseUser, 127);
  writer.text(config.broker, 128);
  writer.text(config.mqttUser, 64);
  writer.text(config.mqttPassword, 64);
  writer.u16(config.mqttPort);
  return writer.finish();
}

// Field rules match the setup page: SSID 1-32 characters, a WPA2 passphrase
// 8-63 characters or blank (open network), an Enterprise password non-blank.
inline bool configFieldsValid(const NetworkConfig &config) {
  const size_t ssidLength = strlen(config.ssid);
  const size_t passwordLength = strlen(config.password);
  const bool enterprise = config.enterpriseUser[0] != '\0';
  if (config.version == 0 || ssidLength == 0 || ssidLength > 32) return false;
  if (config.broker[0] == '\0' || config.mqttPort == 0) return false;
  if (enterprise) return passwordLength > 0;
  return passwordLength == 0 || (passwordLength >= 8 && passwordLength <= 63);
}

inline bool decodeConfig(const uint8_t *in, size_t length,
                         NetworkConfig &config) {
  memset(&config, 0, sizeof(config));
  Reader reader(in, length);
  config.version = reader.u32();
  config.origin = reader.u32();
  reader.text(config.ssid, sizeof(config.ssid));
  reader.text(config.password, sizeof(config.password));
  reader.text(config.enterpriseUser, sizeof(config.enterpriseUser));
  reader.text(config.broker, sizeof(config.broker));
  reader.text(config.mqttUser, sizeof(config.mqttUser));
  reader.text(config.mqttPassword, sizeof(config.mqttPassword));
  config.mqttPort = reader.u16();
  return reader.ok() && configFieldsValid(config);
}

inline bool sameNetwork(const NetworkConfig &a, const NetworkConfig &b) {
  return strcmp(a.ssid, b.ssid) == 0 && strcmp(a.password, b.password) == 0 &&
         strcmp(a.enterpriseUser, b.enterpriseUser) == 0 &&
         strcmp(a.broker, b.broker) == 0 &&
         strcmp(a.mqttUser, b.mqttUser) == 0 &&
         strcmp(a.mqttPassword, b.mqttPassword) == 0 &&
         a.mqttPort == b.mqttPort;
}

// A higher version wins. At an equal version (two boards saved at the same
// moment) the higher origin wins, so every board settles on the same result.
inline bool isNewer(uint32_t version, uint32_t origin, uint32_t currentVersion,
                    uint32_t currentOrigin) {
  if (version == 0) return false;
  return version > currentVersion ||
         (version == currentVersion && origin > currentOrigin);
}

// --- Beacon -------------------------------------------------------------------

struct Beacon {
  uint8_t slot;
  uint8_t slotCount;
  uint8_t flags;
  uint8_t resetReason;
  uint32_t version;
  uint32_t origin;
  uint32_t uptimeSeconds;
  char serial[25];
  char profile[33];
  char firmware[17];
  char name[33];  // slot name, also the board's setup AP name
};

inline size_t encodeBeacon(const Beacon &beacon, uint8_t *out,
                           size_t capacity) {
  Writer writer(out, capacity);
  writer.u8(beacon.slot);
  writer.u8(beacon.slotCount);
  writer.u8(beacon.flags);
  writer.u8(beacon.resetReason);
  writer.u32(beacon.version);
  writer.u32(beacon.origin);
  writer.u32(beacon.uptimeSeconds);
  writer.text(beacon.serial, 24);
  writer.text(beacon.profile, 32);
  writer.text(beacon.firmware, 16);
  writer.text(beacon.name, 32);
  return writer.finish();
}

inline bool decodeBeacon(const uint8_t *in, size_t length, Beacon &beacon) {
  memset(&beacon, 0, sizeof(beacon));
  Reader reader(in, length);
  beacon.slot = reader.u8();
  beacon.slotCount = reader.u8();
  beacon.flags = reader.u8();
  beacon.resetReason = reader.u8();
  beacon.version = reader.u32();
  beacon.origin = reader.u32();
  beacon.uptimeSeconds = reader.u32();
  reader.text(beacon.serial, sizeof(beacon.serial));
  reader.text(beacon.profile, sizeof(beacon.profile));
  reader.text(beacon.firmware, sizeof(beacon.firmware));
  reader.text(beacon.name, sizeof(beacon.name));
  return reader.ok() && beacon.slot >= 1 && beacon.slotCount >= 1 &&
         beacon.slot <= beacon.slotCount && beacon.slotCount <= 8;
}

// --- Fragment reassembly -----------------------------------------------------

class Reassembler {
 public:
  static constexpr uint32_t TIMEOUT_MS = 2000;

  // Returns true when frame completes a message. Then blob/blobLength hold
  // nonce || ciphertext || tag and aad holds the 12 authenticated bytes.
  bool add(const uint8_t mac[6], const uint8_t *frame, size_t length,
           const Header &header, uint32_t nowMs, uint8_t *blob,
           size_t &blobLength, uint8_t aad[GCM_AAD_BYTES]) {
    const size_t dataLength = length - HEADER_BYTES;
    if (dataLength == 0 || dataLength > MAX_FRAGMENT_DATA) return false;
    if (header.fragmentCount == 1) {
      memcpy(blob, frame + HEADER_BYTES, dataLength);
      blobLength = dataLength;
      memcpy(aad, frame, GCM_AAD_BYTES);
      return true;
    }
    Slot *slot = find(mac, header.messageId, nowMs);
    if (slot->active && (slot->count != header.fragmentCount ||
                         memcmp(slot->aad, frame, GCM_AAD_BYTES) != 0)) {
      slot->active = false;
    }
    if (!slot->active) {
      memset(slot, 0, sizeof(*slot));
      slot->active = true;
      memcpy(slot->mac, mac, 6);
      slot->messageId = header.messageId;
      slot->count = header.fragmentCount;
      slot->startedMs = nowMs;
      memcpy(slot->aad, frame, GCM_AAD_BYTES);
    }
    // Every fragment but the last must be full, so offsets are fixed.
    if (header.fragmentIndex + 1 < header.fragmentCount &&
        dataLength != MAX_FRAGMENT_DATA) {
      slot->active = false;
      return false;
    }
    memcpy(slot->data + (size_t)header.fragmentIndex * MAX_FRAGMENT_DATA,
           frame + HEADER_BYTES, dataLength);
    slot->received |= (uint8_t)(1U << header.fragmentIndex);
    if (header.fragmentIndex + 1 == header.fragmentCount) {
      slot->lastLength = dataLength;
    }
    const uint8_t all = (uint8_t)((1U << slot->count) - 1U);
    if (slot->received != all) return false;
    blobLength = (size_t)(slot->count - 1) * MAX_FRAGMENT_DATA + slot->lastLength;
    memcpy(blob, slot->data, blobLength);
    memcpy(aad, slot->aad, GCM_AAD_BYTES);
    slot->active = false;
    return true;
  }

 private:
  struct Slot {
    bool active;
    uint8_t mac[6];
    uint32_t messageId;
    uint8_t count;
    uint8_t received;
    size_t lastLength;
    uint32_t startedMs;
    uint8_t aad[GCM_AAD_BYTES];
    uint8_t data[MAX_BLOB_BYTES];
  };

  Slot *find(const uint8_t mac[6], uint32_t messageId, uint32_t nowMs) {
    Slot *free = nullptr;
    Slot *oldest = &slots_[0];
    for (Slot &slot : slots_) {
      if (slot.active && nowMs - slot.startedMs > TIMEOUT_MS) {
        slot.active = false;
      }
      if (slot.active && slot.messageId == messageId &&
          memcmp(slot.mac, mac, 6) == 0) {
        return &slot;
      }
      if (!slot.active && free == nullptr) free = &slot;
      if (slot.startedMs < oldest->startedMs) oldest = &slot;
    }
    if (free != nullptr) return free;
    oldest->active = false;
    return oldest;
  }

  Slot slots_[2] = {};
};

}  // namespace unitsync
