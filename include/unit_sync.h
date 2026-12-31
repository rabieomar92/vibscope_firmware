#pragma once

// Athena-4 unit sync: the boards of one multi-channel VibScope share their
// WiFi and MQTT settings over ESP-NOW, and each board reports a read-only
// overview of every slot.
//
// This header is included into main.cpp just before setup(), so it uses the
// firmware's globals directly. One firmware binary serves every board: the
// VibScope Unit Flasher writes each board's unit settings (unit, slot, name,
// key, sensor profile and optional WiFi/MQTT) into the "unitcfg" partition,
// see unit_settings.h. A board without valid settings behaves as a single
// board (Athena-3 behaviour) and every function below does nothing.
//
// Rules:
//  * Only network settings are shared: WiFi SSID, password, Enterprise user,
//    MQTT broker, port, user and password. The setup AP name and password,
//    identification name, poll interval and sensor profile stay per board.
//  * Every message is AES-256-GCM encrypted and authenticated with the unit
//    key. A board of another unit cannot read or inject settings.
//  * Settings carry a version. A newer version always replaces an older one,
//    so the latest save on any board wins and late boards catch up.
//  * Boards hear each other reliably while their setup APs are open (at least
//    10 minutes after power-up). After that, WiFi modem sleep makes reception
//    unreliable, so commission or change a unit right after powering it up.

#include <Arduino.h>
#include "unit_sync_protocol.h"
#include "unit_settings.h"
#include "chip_identity.h"

// Builds with the sensor on the programming UART must not print to Serial.
#if defined(CONTROLLER_LOG_PRINTLN)
#define UNIT_LOG_PRINTLN(...) CONTROLLER_LOG_PRINTLN(__VA_ARGS__)
#define UNIT_LOG_PRINTF(...) CONTROLLER_LOG_PRINTF(__VA_ARGS__)
#else
#define UNIT_LOG_PRINTLN(...) Serial.println(__VA_ARGS__)
#define UNIT_LOG_PRINTF(...) Serial.printf(__VA_ARGS__)
#endif

#include <Preferences.h>
#include <esp_now.h>
#include <esp_partition.h>
#include <esp_system.h>
#include <esp_wifi.h>
#include <freertos/FreeRTOS.h>
#include <mbedtls/gcm.h>
#include <mbedtls/sha256.h>

namespace unitsync_device {

const char *const SETTINGS_PARTITION = "unitcfg";
const esp_partition_subtype_t SETTINGS_SUBTYPE = (esp_partition_subtype_t)0x40;

unitsync::UnitSettings settings = {};
bool settingsLoaded = false;
String settingsProblem = "not read yet";

// Reads and checks the unitcfg partition once. Safe to call from anywhere.
bool active() {
  if (settingsLoaded) return settings.valid;
  settingsLoaded = true;
  const esp_partition_t *partition =
    esp_partition_find_first(ESP_PARTITION_TYPE_DATA, SETTINGS_SUBTYPE, SETTINGS_PARTITION);
  if (partition == nullptr) {
    settingsProblem = "this firmware's partition table has no unitcfg partition";
    UNIT_LOG_PRINTLN("[Unit] No unit settings: " + settingsProblem + ".");
    return false;
  }
  uint8_t header[unitsync::SETTINGS_HEADER_BYTES];
  uint32_t payloadLength = 0;
  uint32_t payloadCrc = 0;
  if (esp_partition_read(partition, 0, header, sizeof(header)) != ESP_OK ||
      !unitsync::readSettingsHeader(header, sizeof(header), payloadLength, payloadCrc)) {
    settingsProblem = "none written (single board)";
    UNIT_LOG_PRINTLN("[Unit] No unit settings written; running as a single board.");
    return false;
  }
  const size_t total = unitsync::SETTINGS_HEADER_BYTES + payloadLength;
  if (total > partition->size) {
    settingsProblem = "settings are larger than the partition";
    UNIT_LOG_PRINTLN("[Unit] Unit settings rejected: " + settingsProblem + ".");
    return false;
  }
  uint8_t *image = (uint8_t *)malloc(total);
  if (image == nullptr) {
    settingsProblem = "not enough memory to read the settings";
    UNIT_LOG_PRINTLN("[Unit] Unit settings rejected: " + settingsProblem + ".");
    return false;
  }
  const char *error = nullptr;
  const bool readOk = esp_partition_read(partition, 0, image, total) == ESP_OK;
  const bool parsed = readOk && unitsync::parseSettings(image, total, settings, &error);
  memset(image, 0, total);  // holds the unit key and passwords
  free(image);
  if (!parsed) {
    settingsProblem = readOk ? String(error) : String("flash read failed");
    UNIT_LOG_PRINTLN("[Unit] Unit settings rejected: " + settingsProblem +
                     ". Flash this board again with the VibScope Unit Flasher.");
    return false;
  }
  settingsProblem = "";
  UNIT_LOG_PRINTF("[Unit] Settings: unit %s slot %u of %u, name '%s', profile %s, network %s, setup password %s.\n",
                  settings.unitId, (unsigned)settings.slot, (unsigned)settings.slotCount,
                  settings.slotName, settings.profileLength ? "yes" : "no",
                  settings.hasNetwork ? "yes" : "no", settings.apPassword[0] ? "custom" : "serial");
  return true;
}
const uint8_t BROADCAST[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
const char *const STORAGE_NAMESPACE = "vsunit";
const unsigned long BEGIN_RETRY_MS = 10000;
const unsigned long FAST_BEACON_MS = 2000;
const unsigned long SLOW_BEACON_MS = 5000;
const unsigned long FAST_BEACON_WINDOW_MS = 120000;
const unsigned long CONFIG_REPLY_MIN_GAP_MS = 1500;
const unsigned long SIBLING_STALE_MS = 20000;
const unsigned long SWEEP_DWELL_MS = 400;
const unsigned long SWEEP_FIRST_DELAY_MS = 15000;
const unsigned long SWEEP_INTERVAL_UNCONFIGURED_MS = 20000;
const unsigned long SWEEP_INTERVAL_CONFIGURED_MS = 60000;
const unsigned long SWEEP_HOLD_AFTER_CONTACT_MS = 4000;
const uint8_t MAX_SWEEPS_PER_BOOT = 6;  // a lone board must not keep moving its AP
const uint8_t MAX_SLOTS = 8;
const uint8_t RX_QUEUE = 8;

struct RxFrame {
  uint8_t mac[6];
  uint8_t length;
  uint8_t data[unitsync::MAX_FRAME_BYTES];
};

struct Sibling {
  bool seen;
  uint8_t mac[6];
  unitsync::Beacon beacon;
  unsigned long lastSeenMs;
};

bool ready = false;
unsigned long lastBeginAttemptMs = 0;
uint32_t unitTag = 0;
uint32_t ownOrigin = 0;
uint32_t configVersion = 0;
uint32_t configOrigin = 0;
uint32_t highestSeenVersion = 0;
unsigned long fastBeaconUntilMs = 0;
unsigned long lastBeaconMs = 0;
unsigned long lastConfigReplyMs = 0;
uint8_t configBurstRemaining = 0;
unsigned long nextConfigBurstMs = 0;
bool duplicateSlot = false;
Sibling siblings[MAX_SLOTS] = {};

uint32_t framesReceived = 0;
uint32_t framesDropped = 0;
uint32_t authFailures = 0;
uint32_t configsSent = 0;
uint32_t configsApplied = 0;
uint32_t configsRejected = 0;
uint32_t sendFailures = 0;
uint32_t sweepsRun = 0;
String lastEvent = "none";

// Receive callback runs in the WiFi task: copy only, process in loop().
RxFrame rxQueue[RX_QUEUE];
volatile uint8_t rxHead = 0;
volatile uint8_t rxTail = 0;
portMUX_TYPE rxLock = portMUX_INITIALIZER_UNLOCKED;

unitsync::Reassembler reassembler;
uint8_t blobBuffer[unitsync::MAX_BLOB_BYTES];
uint8_t plainBuffer[unitsync::MAX_PLAINTEXT_BYTES];

// Channel sweep, for a board that cannot hear its siblings (for example a
// re-flashed board on the setup channel while the others joined the router).
bool sweeping = false;
uint8_t sweepChannel = 0;
uint8_t sweepHomeChannel = 1;
unsigned long sweepStepMs = 0;
bool sweepSecondBeaconSent = false;
unsigned long lastSweepEndMs = 0;
unsigned long sweepContactUntilMs = 0;

void onReceive(const uint8_t *mac, const uint8_t *data, int length) {
  if (mac == nullptr || data == nullptr || length <= 0 ||
      length > (int)unitsync::MAX_FRAME_BYTES) {
    return;
  }
  // Cheap filter before copying: our magic, protocol and unit only.
  if (length <= (int)unitsync::HEADER_BYTES ||
      unitsync::getU16(data) != unitsync::MAGIC ||
      unitsync::getU32(data + 4) != unitTag) {
    return;
  }
  portENTER_CRITICAL(&rxLock);
  const uint8_t next = (uint8_t)((rxHead + 1U) % RX_QUEUE);
  if (next == rxTail) {
    framesDropped++;
  } else {
    RxFrame &slot = rxQueue[rxHead];
    memcpy(slot.mac, mac, 6);
    slot.length = (uint8_t)length;
    memcpy(slot.data, data, (size_t)length);
    rxHead = next;
  }
  portEXIT_CRITICAL(&rxLock);
}

bool popFrame(RxFrame &frame) {
  bool available = false;
  portENTER_CRITICAL(&rxLock);
  if (rxTail != rxHead) {
    frame = rxQueue[rxTail];
    rxTail = (uint8_t)((rxTail + 1U) % RX_QUEUE);
    available = true;
  }
  portEXIT_CRITICAL(&rxLock);
  return available;
}

bool radioInterface(wifi_interface_t &interfaceId) {
  wifi_mode_t mode = WIFI_MODE_NULL;
  if (esp_wifi_get_mode(&mode) != ESP_OK || mode == WIFI_MODE_NULL) {
    return false;
  }
  interfaceId = mode == WIFI_MODE_AP ? WIFI_IF_AP : WIFI_IF_STA;
  return true;
}

// The WiFi mode changes (AP only, AP+STA, STA only) during the board's life.
// Point the broadcast peer at an interface that exists right now.
bool prepareBroadcastPeer() {
  wifi_interface_t interfaceId;
  if (!radioInterface(interfaceId)) return false;
  esp_now_peer_info_t peer = {};
  memcpy(peer.peer_addr, BROADCAST, 6);
  peer.channel = 0;  // current channel
  peer.ifidx = interfaceId;
  peer.encrypt = false;
  const esp_err_t result = esp_now_is_peer_exist(BROADCAST)
    ? esp_now_mod_peer(&peer) : esp_now_add_peer(&peer);
  if (result == ESP_ERR_ESPNOW_NOT_INIT) {
    // The radio was restarted (for example the setup AP was rebuilt).
    // Initialise ESP-NOW again on the next service pass.
    ready = false;
    lastBeginAttemptMs = 0;
  }
  return result == ESP_OK;
}

bool seal(const uint8_t aad[unitsync::GCM_AAD_BYTES], const uint8_t *plain,
          size_t plainLength, uint8_t *blob, size_t &blobLength) {
  if (plainLength > unitsync::MAX_PLAINTEXT_BYTES) return false;
  uint8_t *nonce = blob;
  for (size_t i = 0; i < unitsync::GCM_NONCE_BYTES; i += 4) {
    unitsync::putU32(nonce + i, esp_random());
  }
  uint8_t *cipher = blob + unitsync::GCM_NONCE_BYTES;
  uint8_t *tag = cipher + plainLength;
  mbedtls_gcm_context gcm;
  mbedtls_gcm_init(&gcm);
  int result = mbedtls_gcm_setkey(&gcm, MBEDTLS_CIPHER_ID_AES, settings.key, 256);
  if (result == 0) {
    result = mbedtls_gcm_crypt_and_tag(
      &gcm, MBEDTLS_GCM_ENCRYPT, plainLength, nonce, unitsync::GCM_NONCE_BYTES,
      aad, unitsync::GCM_AAD_BYTES, plain, cipher, unitsync::GCM_TAG_BYTES, tag);
  }
  mbedtls_gcm_free(&gcm);
  blobLength = unitsync::GCM_NONCE_BYTES + plainLength + unitsync::GCM_TAG_BYTES;
  return result == 0;
}

bool unseal(const uint8_t aad[unitsync::GCM_AAD_BYTES], const uint8_t *blob,
            size_t blobLength, uint8_t *plain, size_t &plainLength) {
  if (blobLength < unitsync::GCM_NONCE_BYTES + unitsync::GCM_TAG_BYTES + 1) {
    return false;
  }
  plainLength = blobLength - unitsync::GCM_NONCE_BYTES - unitsync::GCM_TAG_BYTES;
  if (plainLength > unitsync::MAX_PLAINTEXT_BYTES) return false;
  const uint8_t *nonce = blob;
  const uint8_t *cipher = blob + unitsync::GCM_NONCE_BYTES;
  const uint8_t *tag = cipher + plainLength;
  mbedtls_gcm_context gcm;
  mbedtls_gcm_init(&gcm);
  int result = mbedtls_gcm_setkey(&gcm, MBEDTLS_CIPHER_ID_AES, settings.key, 256);
  if (result == 0) {
    result = mbedtls_gcm_auth_decrypt(
      &gcm, plainLength, nonce, unitsync::GCM_NONCE_BYTES, aad,
      unitsync::GCM_AAD_BYTES, tag, unitsync::GCM_TAG_BYTES, cipher, plain);
  }
  mbedtls_gcm_free(&gcm);
  return result == 0;
}

bool sendMessage(uint8_t type, const uint8_t *plain, size_t plainLength) {
  if (!ready || !prepareBroadcastPeer()) {
    sendFailures++;
    return false;
  }
  unitsync::Header header = {};
  header.magic = unitsync::MAGIC;
  header.protocol = unitsync::PROTOCOL;
  header.type = type;
  header.unitTag = unitTag;
  header.messageId = esp_random();
  uint8_t frame[unitsync::MAX_FRAME_BYTES];
  unitsync::writeHeader(frame, header);
  size_t blobLength = 0;
  if (!seal(frame, plain, plainLength, blobBuffer, blobLength)) {
    sendFailures++;
    return false;
  }
  const uint8_t count = unitsync::fragmentCountFor(blobLength);
  if (count == 0) {
    sendFailures++;
    return false;
  }
  bool allQueued = true;
  for (uint8_t index = 0; index < count; index++) {
    header.fragmentIndex = index;
    header.fragmentCount = count;
    unitsync::writeHeader(frame, header);
    const size_t offset = (size_t)index * unitsync::MAX_FRAGMENT_DATA;
    const size_t length =
      min(unitsync::MAX_FRAGMENT_DATA, blobLength - offset);
    memcpy(frame + unitsync::HEADER_BYTES, blobBuffer + offset, length);
    const esp_err_t sendResult =
      esp_now_send(BROADCAST, frame, unitsync::HEADER_BYTES + length);
    if (sendResult != ESP_OK) {
      allQueued = false;
      if (sendResult == ESP_ERR_ESPNOW_NOT_INIT) {
        ready = false;
        lastBeginAttemptMs = 0;
        break;
      }
    }
    if (index + 1 < count) delay(3);  // let the driver queue drain
  }
  if (!allQueued) sendFailures++;
  return allQueued;
}

bool configured() {
  return configVersion > 0 && wifiSsid.length() > 0;
}

void copyText(char *out, size_t outSize, const String &value) {
  strncpy(out, value.c_str(), outSize - 1);
  out[outSize - 1] = '\0';
}

unitsync::NetworkConfig currentNetwork() {
  unitsync::NetworkConfig config = {};
  config.version = configVersion;
  config.origin = configOrigin;
  copyText(config.ssid, sizeof(config.ssid), wifiSsid);
  copyText(config.password, sizeof(config.password), wifiPass);
  copyText(config.enterpriseUser, sizeof(config.enterpriseUser), wifiEnterpriseUser);
  copyText(config.broker, sizeof(config.broker), mqttBroker);
  copyText(config.mqttUser, sizeof(config.mqttUser), mqttUser);
  copyText(config.mqttPassword, sizeof(config.mqttPassword), mqttPass);
  config.mqttPort = (uint16_t)mqttPort;
  return config;
}

bool saveVersion(uint32_t version, uint32_t origin) {
  Preferences storage;
  if (!storage.begin(STORAGE_NAMESPACE, false)) return false;
  const bool written = storage.putUInt("ver", version) == sizeof(uint32_t) &&
                       storage.putUInt("org", origin) == sizeof(uint32_t);
  storage.end();
  if (written) {
    configVersion = version;
    configOrigin = origin;
  }
  return written;
}

void loadVersion() {
  Preferences storage;
  if (storage.begin(STORAGE_NAMESPACE, true)) {
    configVersion = storage.getUInt("ver", 0);
    configOrigin = storage.getUInt("org", 0);
    storage.end();
  }
  // Settings without a WiFi network are not worth sharing; such a board
  // accepts any sibling's settings.
  if (wifiSsid.length() == 0) {
    configVersion = 0;
    configOrigin = 0;
  }
}

bool sendConfig() {
  if (!configured()) return false;
  const unitsync::NetworkConfig config = currentNetwork();
  const size_t length =
    unitsync::encodeConfig(config, plainBuffer, sizeof(plainBuffer));
  if (length == 0) return false;
  const bool sent = sendMessage(unitsync::TYPE_CONFIG, plainBuffer, length);
  memset(plainBuffer, 0, sizeof(plainBuffer));
  if (sent) configsSent++;
  return sent;
}

unitsync::Beacon ownBeacon() {
  unitsync::Beacon beacon = {};
  beacon.slot = settings.slot;
  beacon.slotCount = settings.slotCount;
  const unsigned long now = millis();
  const bool sensorFresh = lastSensorAcquisitionOk && lastSensorReadOkMs != 0 &&
                           now - lastSensorReadOkMs < 10000UL;
  beacon.flags = (uint8_t)((sensorFresh ? unitsync::FLAG_SENSOR_OK : 0) |
                           (WiFi.status() == WL_CONNECTED ? unitsync::FLAG_STA_UP : 0) |
                           (mqttClient.connected() ? unitsync::FLAG_MQTT_UP : 0) |
                           (configured() ? unitsync::FLAG_CONFIGURED : 0) |
                           (setupApStarted ? unitsync::FLAG_AP_OPEN : 0));
  beacon.resetReason = (uint8_t)esp_reset_reason();
  beacon.version = configVersion;
  beacon.origin = configOrigin;
  beacon.uptimeSeconds = (uint32_t)(now / 1000UL);
  copyText(beacon.serial, sizeof(beacon.serial), deviceId);
  copyText(beacon.profile, sizeof(beacon.profile),
           String(ACTIVE_SENSOR_PROFILE.profileKey));
  copyText(beacon.firmware, sizeof(beacon.firmware), String(FIRMWARE_VERSION));
  // The name a technician sees in the phone's WiFi list for this board.
  copyText(beacon.name, sizeof(beacon.name), setupApSsid);
  return beacon;
}

bool sendBeacon() {
  const unitsync::Beacon beacon = ownBeacon();
  const size_t length =
    unitsync::encodeBeacon(beacon, plainBuffer, sizeof(plainBuffer));
  return length > 0 &&
         sendMessage(unitsync::TYPE_BEACON, plainBuffer, length);
}

void scheduleConfigBurst() {
  configBurstRemaining = 5;
  nextConfigBurstMs = millis();
}

void endSweep(bool restoreChannel) {
  if (!sweeping) return;
  sweeping = false;
  lastSweepEndMs = millis();
  if (restoreChannel) {
    esp_wifi_set_channel(sweepHomeChannel, WIFI_SECOND_CHAN_NONE);
  }
}

void applyRemoteConfig(const unitsync::NetworkConfig &incoming) {
  const unitsync::NetworkConfig current = currentNetwork();
  if (unitsync::sameNetwork(current, incoming)) {
    saveVersion(incoming.version, incoming.origin);
    lastEvent = "settings already matched version " + String(incoming.version);
    return;
  }
  const String oldSsid = wifiSsid;
  const String oldPass = wifiPass;
  const String oldEnterpriseUser = wifiEnterpriseUser;
  const String oldBroker = mqttBroker;
  const String oldMqttUser = mqttUser;
  const String oldMqttPass = mqttPass;
  const int oldPort = mqttPort;
  wifiSsid = incoming.ssid;
  wifiPass = incoming.password;
  wifiEnterpriseUser = incoming.enterpriseUser;
  mqttBroker = incoming.broker;
  mqttUser = incoming.mqttUser;
  mqttPass = incoming.mqttPassword;
  mqttPort = incoming.mqttPort;
  if (!persistCurrentConfig()) {
    wifiSsid = oldSsid;
    wifiPass = oldPass;
    wifiEnterpriseUser = oldEnterpriseUser;
    mqttBroker = oldBroker;
    mqttUser = oldMqttUser;
    mqttPass = oldMqttPass;
    mqttPort = oldPort;
    configsRejected++;
    lastEvent = "sibling settings could not be saved: " + lastConfigStorageError;
    UNIT_LOG_PRINTLN("[Unit] " + lastEvent);
    return;
  }
  saveVersion(incoming.version, incoming.origin);
  configsApplied++;
  lastEvent = "applied sibling settings version " + String(incoming.version);
  UNIT_LOG_PRINTF("[Unit] Applied network settings version %lu from a sibling (WiFi '%s').\n",
                (unsigned long)incoming.version, incoming.ssid);
  endSweep(false);
  applySavedNetworkSettings();
  // Pass the settings on once more, for siblings that missed the original.
  configBurstRemaining = 2;
  nextConfigBurstMs = millis() + 300;
}

void rememberSibling(const uint8_t mac[6], const unitsync::Beacon &beacon) {
  if (beacon.slot == settings.slot) {
    duplicateSlot = true;
    lastEvent = "another board reports slot " + String(beacon.slot);
    return;
  }
  if (beacon.slot < 1 || beacon.slot > MAX_SLOTS) return;
  Sibling &sibling = siblings[beacon.slot - 1];
  sibling.seen = true;
  memcpy(sibling.mac, mac, 6);
  sibling.beacon = beacon;
  sibling.lastSeenMs = millis();
}

void handleMessage(const uint8_t mac[6], uint8_t type, const uint8_t *plain,
                   size_t length) {
  if (type == unitsync::TYPE_BEACON) {
    unitsync::Beacon beacon;
    if (!unitsync::decodeBeacon(plain, length, beacon)) {
      configsRejected++;
      return;
    }
    rememberSibling(mac, beacon);
    if (beacon.version > highestSeenVersion) highestSeenVersion = beacon.version;
    if (sweeping) {
      // Found the unit on this channel. Stay a moment for its settings.
      endSweep(false);
      sweepContactUntilMs = millis() + SWEEP_HOLD_AFTER_CONTACT_MS;
    }
    const unsigned long now = millis();
    if (configured() &&
        unitsync::isNewer(configVersion, configOrigin, beacon.version, beacon.origin) &&
        now - lastConfigReplyMs >= CONFIG_REPLY_MIN_GAP_MS) {
      lastConfigReplyMs = now;
      sendConfig();
    } else if (unitsync::isNewer(beacon.version, beacon.origin,
                                 configVersion, configOrigin) &&
               now - lastBeaconMs >= 1000UL) {
      // Our settings are older; announce our version so the sibling replies.
      lastBeaconMs = now;
      sendBeacon();
    }
    return;
  }
  if (type == unitsync::TYPE_CONFIG) {
    unitsync::NetworkConfig config;
    const bool decoded = unitsync::decodeConfig(plain, length, config);
    if (!decoded) {
      configsRejected++;
    } else {
      if (config.version > highestSeenVersion) highestSeenVersion = config.version;
      if (unitsync::isNewer(config.version, config.origin, configVersion,
                            configOrigin)) {
        applyRemoteConfig(config);
      }
    }
    memset(&config, 0, sizeof(config));
  }
}

void drainReceived() {
  RxFrame frame;
  uint8_t aad[unitsync::GCM_AAD_BYTES];
  uint8_t processed = 0;
  while (processed < RX_QUEUE && popFrame(frame)) {
    processed++;
    framesReceived++;
    unitsync::Header header;
    if (!unitsync::readHeader(frame.data, frame.length, unitTag, header)) {
      continue;
    }
    size_t blobLength = 0;
    if (!reassembler.add(frame.mac, frame.data, frame.length, header,
                         (uint32_t)millis(), blobBuffer, blobLength, aad)) {
      continue;
    }
    size_t plainLength = 0;
    if (!unseal(aad, blobBuffer, blobLength, plainBuffer, plainLength)) {
      authFailures++;
      continue;
    }
    handleMessage(frame.mac, header.type, plainBuffer, plainLength);
    memset(plainBuffer, 0, sizeof(plainBuffer));
  }
}

bool siblingHeardRecently(unsigned long now) {
  for (const Sibling &sibling : siblings) {
    if (sibling.seen && now - sibling.lastSeenMs < SIBLING_STALE_MS) return true;
  }
  return false;
}

void serviceSweep(unsigned long now) {
  if (sweeping) {
    // Never move the channel under a phone that just joined the setup AP.
    if (WiFi.softAPgetStationNum() > 0 || staConnectInProgress ||
        WiFi.status() == WL_CONNECTED) {
      endSweep(false);
      return;
    }
    if (!sweepSecondBeaconSent && now - sweepStepMs >= SWEEP_DWELL_MS / 2) {
      sweepSecondBeaconSent = true;
      sendBeacon();
    }
    if (now - sweepStepMs < SWEEP_DWELL_MS) return;
    if (sweepChannel >= 13) {
      endSweep(true);
      return;
    }
    sweepChannel++;
    if (esp_wifi_set_channel(sweepChannel, WIFI_SECOND_CHAN_NONE) != ESP_OK) {
      endSweep(true);
      return;
    }
    sweepStepMs = now;
    sweepSecondBeaconSent = false;
    sendBeacon();
    return;
  }

  const bool unconfiguredBoard = wifiSsid.length() == 0;
  const bool staIdle = WiFi.status() != WL_CONNECTED && !staConnectInProgress &&
                       !staSettingsApplyPending;
  const unsigned long interval = unconfiguredBoard
    ? SWEEP_INTERVAL_UNCONFIGURED_MS : SWEEP_INTERVAL_CONFIGURED_MS;
  if (settings.slotCount < 2 || sweepsRun >= MAX_SWEEPS_PER_BOOT ||
      now < SWEEP_FIRST_DELAY_MS || now < sweepContactUntilMs ||
      siblingHeardRecently(now) || WiFi.softAPgetStationNum() > 0 ||
      !(unconfiguredBoard || staIdle) ||
      (lastSweepEndMs != 0 && now - lastSweepEndMs < interval)) {
    return;
  }
  wifi_second_chan_t second = WIFI_SECOND_CHAN_NONE;
  if (esp_wifi_get_channel(&sweepHomeChannel, &second) != ESP_OK) {
    lastSweepEndMs = now;
    return;
  }
  sweeping = true;
  sweepsRun++;
  sweepChannel = 0;  // first step moves to channel 1
  sweepStepMs = now - SWEEP_DWELL_MS;
  sweepSecondBeaconSent = true;
}

bool begin() {
  lastBeginAttemptMs = millis();
  wifi_interface_t interfaceId;
  if (!radioInterface(interfaceId)) return false;
  esp_now_deinit();  // harmless when not initialised; clears stale state
  if (esp_now_init() != ESP_OK) return false;
  if (esp_now_register_recv_cb(onReceive) != ESP_OK || !prepareBroadcastPeer()) {
    esp_now_deinit();
    return false;
  }
  ready = true;
  fastBeaconUntilMs = millis() + FAST_BEACON_WINDOW_MS;
  lastBeaconMs = 0;
  UNIT_LOG_PRINTF("[Unit] %s slot %u of %u: ESP-NOW sync ready (settings version %lu).\n",
                settings.unitId, (unsigned)settings.slot,
                (unsigned)settings.slotCount, (unsigned long)configVersion);
  return true;
}

}  // namespace unitsync_device

void unitSyncBegin() {
  using namespace unitsync_device;
  if (!active()) return;
  uint8_t digest[32];
  static const char label[] = "vibscope-unit-tag";
  uint8_t material[sizeof(label) - 1 + sizeof(settings.key)];
  memcpy(material, label, sizeof(label) - 1);
  memcpy(material + sizeof(label) - 1, settings.key, sizeof(settings.key));
  mbedtls_sha256_ret(material, sizeof(material), digest, 0);
  memset(material, 0, sizeof(material));
  unitTag = unitsync::getU32(digest);
  const uint64_t efuseMac = ESP.getEfuseMac();
  ownOrigin = (uint32_t)(efuseMac ^ (efuseMac >> 32));
  if (ownOrigin == 0) ownOrigin = 1;
  loadVersion();
  highestSeenVersion = configVersion;
  if (!begin()) {
    UNIT_LOG_PRINTLN("[Unit] ESP-NOW is not available yet; retrying.");
  }
}

void unitSyncService() {
  using namespace unitsync_device;
  if (!active()) return;
  const unsigned long now = millis();
  if (!ready) {
    if (lastBeginAttemptMs == 0 || now - lastBeginAttemptMs >= BEGIN_RETRY_MS) begin();
    return;
  }
  drainReceived();
  if (configBurstRemaining > 0 && (int32_t)(now - nextConfigBurstMs) >= 0) {
    configBurstRemaining--;
    sendConfig();
    nextConfigBurstMs = now + (configBurstRemaining > 2 ? 250UL : 700UL);
  }
  const unsigned long beaconInterval =
    (int32_t)(fastBeaconUntilMs - now) > 0 ? FAST_BEACON_MS : SLOW_BEACON_MS;
  if (!sweeping && now - lastBeaconMs >= beaconInterval) {
    lastBeaconMs = now;
    sendBeacon();
  }
  serviceSweep(now);
}

// Called by handleSave() after a verified local save.
void unitSyncLocalNetworkSaved(bool networkChanged) {
  using namespace unitsync_device;
  if (!active() || wifiSsid.length() == 0) return;
  if (!networkChanged && configVersion != 0) return;
  const uint32_t base = max(configVersion, highestSeenVersion);
  if (!saveVersion(base + 1U, ownOrigin)) {
    lastEvent = "local settings version could not be stored";
    UNIT_LOG_PRINTLN("[Unit] " + lastEvent);
    return;
  }
  highestSeenVersion = configVersion;
  lastEvent = "sharing local settings version " + String(configVersion);
  fastBeaconUntilMs = millis() + FAST_BEACON_WINDOW_MS;
  scheduleConfigBurst();
}

String unitSyncSaveMessage(bool networkChanged) {
  using namespace unitsync_device;
  if (!active() || wifiSsid.length() == 0 || !networkChanged) return "";
  return String(" The WiFi and MQTT settings are being shared with the other boards of unit ") +
         settings.unitId + "; check their slots in Live Status below.";
}

// The sensor profile chosen for this slot at flashing. Used only when the
// board has no profile saved on its setup page (always so right after a
// flash, because the flasher erases the whole chip).
bool unitSyncLoadFactoryProfile(ModbusSensorProfile &profile) {
  using namespace unitsync_device;
  if (!active() || settings.profileLength == 0) return false;
  const esp_partition_t *partition =
    esp_partition_find_first(ESP_PARTITION_TYPE_DATA, SETTINGS_SUBTYPE, SETTINGS_PARTITION);
  if (partition == nullptr) return false;
  char *text = (char *)malloc(settings.profileLength + 1U);
  if (text == nullptr) {
    UNIT_LOG_PRINTLN("[Unit] Not enough memory to read the unit sensor profile.");
    return false;
  }
  if (esp_partition_read(partition, settings.profileOffset, text, settings.profileLength) != ESP_OK) {
    free(text);
    UNIT_LOG_PRINTLN("[Unit] The unit sensor profile could not be read from flash.");
    return false;
  }
  text[settings.profileLength] = '\0';
  const String json(text);
  free(text);
  static ModbusSensorProfile candidate;
  candidate = {};
  String error;
  if (!parseSensorProfileJson(json, candidate, error)) {
    UNIT_LOG_PRINTLN("[Unit] Unit sensor profile rejected: " + error);
    return false;
  }
  if (!persistSensorProfile(candidate)) {
    UNIT_LOG_PRINTLN("[Unit] Unit sensor profile could not be stored: " +
                   lastProfileStorageError);
  }
  profile = candidate;
  return true;
}

// Network settings given at flashing (optional). A freshly flashed board has
// no WiFi settings; it takes these and connects without the setup page. They
// carry the unit's network revision as their version, with origin 0, so all
// boards flashed together agree, and a later save on any setup page (a higher
// version) still wins.
void unitSyncApplyFactoryNetwork() {
  using namespace unitsync_device;
  if (!active() || !settings.hasNetwork) return;
  if (wifiSsid.length() > 0) return;  // keep settings saved on this board
  unitsync::NetworkConfig config = settings.network;
  config.origin = 0;
  if (!unitsync::configFieldsValid(config)) {
    UNIT_LOG_PRINTLN("[Unit] Network settings from the flasher are invalid; use the setup page.");
    return;
  }
  wifiSsid = config.ssid;
  wifiPass = config.password;
  wifiEnterpriseUser = config.enterpriseUser;
  mqttBroker = config.broker;
  mqttUser = config.mqttUser;
  mqttPass = config.mqttPassword;
  mqttPort = config.mqttPort;
  if (!persistCurrentConfig()) {
    UNIT_LOG_PRINTLN("[Unit] Network settings from the flasher could not be saved: " +
                     lastConfigStorageError);
  }
  saveVersion(config.version, config.origin);
  lastEvent = "network settings from the flasher (revision " + String(config.version) + ")";
  UNIT_LOG_PRINTF("[Unit] Using network settings from the flasher: WiFi '%s', MQTT %s:%u.\n",
                  config.ssid, config.broker, (unsigned)config.mqttPort);
  memset(&config, 0, sizeof(config));
}

// Factory names for a freshly flashed board: the setup AP name and the
// identification name published to the dashboard. Both stay editable on the
// board's setup page; a saved custom value is kept until the next flash.
String unitSyncDefaultApSsid() {
  using namespace unitsync_device;
  return active() ? String(settings.slotName) : deviceId;
}

// Factory setup AP password: the one given at flashing, else the last 12
// characters of the serial. A password saved on the setup page is kept until
// the next flash (the flasher erases the chip).
const char *unitSyncFactoryApPassword() {
  using namespace unitsync_device;
  return active() && settings.apPassword[0] ? settings.apPassword : vibscopeChipSuffix();
}

String unitSyncDefaultName() {
  using namespace unitsync_device;
  return active() ? String(settings.slotName) : String("");
}

void appendUnitSyncStatus(String &json, unsigned long now) {
  using namespace unitsync_device;
  if (!active()) {
    json += ",\"unit\":{\"enabled\":false,\"settings\":\"" + jsonEscape(settingsProblem) + "\"}";
    return;
  }
  json += ",\"unit\":{\"enabled\":true,\"id\":\"" + jsonEscape(String(settings.unitId)) + "\",";
  json += "\"slot\":" + String(settings.slot) + ",";
  json += "\"slots\":" + String(settings.slotCount) + ",";
  json += "\"ready\":" + String(ready ? "true" : "false") + ",";
  json += "\"settingsVersion\":" + String(configVersion) + ",";
  json += "\"duplicateSlot\":" + String(duplicateSlot ? "true" : "false") + ",";
  json += "\"sweeping\":" + String(sweeping ? "true" : "false") + ",";
  json += "\"framesReceived\":" + String(framesReceived) + ",";
  json += "\"framesDropped\":" + String(framesDropped) + ",";
  json += "\"authFailures\":" + String(authFailures) + ",";
  json += "\"configsSent\":" + String(configsSent) + ",";
  json += "\"configsApplied\":" + String(configsApplied) + ",";
  json += "\"configsRejected\":" + String(configsRejected) + ",";
  json += "\"sendFailures\":" + String(sendFailures) + ",";
  json += "\"sweeps\":" + String(sweepsRun) + ",";
  json += "\"lastEvent\":\"" + jsonEscape(lastEvent) + "\",";
  json += "\"boards\":[";
  for (uint8_t slot = 1; slot <= settings.slotCount && slot <= MAX_SLOTS; slot++) {
    if (slot > 1) json += ",";
    unitsync::Beacon beacon = {};
    bool seen = false;
    unsigned long ageMs = 0;
    if (slot == settings.slot) {
      beacon = ownBeacon();
      seen = true;
    } else if (siblings[slot - 1].seen) {
      beacon = siblings[slot - 1].beacon;
      seen = true;
      ageMs = now - siblings[slot - 1].lastSeenMs;
    }
    json += "{\"slot\":" + String(slot) + ",\"self\":" +
            String(slot == settings.slot ? "true" : "false") +
            ",\"seen\":" + String(seen ? "true" : "false");
    if (seen) {
      json += ",\"ageMs\":" + String(ageMs);
      json += ",\"name\":\"" + jsonEscape(String(beacon.name)) + "\"";
      json += ",\"serial\":\"" + jsonEscape(String(beacon.serial)) + "\"";
      json += ",\"profile\":\"" + jsonEscape(String(beacon.profile)) + "\"";
      json += ",\"firmware\":\"" + jsonEscape(String(beacon.firmware)) + "\"";
      json += ",\"sensorOk\":" + String((beacon.flags & unitsync::FLAG_SENSOR_OK) ? "true" : "false");
      json += ",\"wifi\":" + String((beacon.flags & unitsync::FLAG_STA_UP) ? "true" : "false");
      json += ",\"mqtt\":" + String((beacon.flags & unitsync::FLAG_MQTT_UP) ? "true" : "false");
      json += ",\"configured\":" + String((beacon.flags & unitsync::FLAG_CONFIGURED) ? "true" : "false");
      json += ",\"settingsVersion\":" + String(beacon.version);
      json += ",\"uptimeS\":" + String(beacon.uptimeSeconds);
      json += ",\"resetReason\":" + String(beacon.resetReason);
    }
    json += "}";
  }
  json += "]}";
}
