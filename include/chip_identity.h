#pragma once

// Athena-4 standalone flashing: the serial comes from the chip, not the build.
// TR-2607-12-<MAC> with the factory MAC as 12 uppercase hexadecimal digits.
// Every ESP32 has its own MAC, so the serial is unique without a registry and
// stays the same when the board is flashed again. The 12 digits are also the
// factory setup AP password.

#include <Arduino.h>
#include <esp_system.h>

inline const char *vibscopeChipSuffix() {
  static char suffix[13] = "";
  if (suffix[0] == '\0') {
    uint8_t mac[6] = {0};
    if (esp_efuse_mac_get_default(mac) != ESP_OK) {
      // The base MAC is factory programmed; this should never happen.
      const uint64_t fallback = ESP.getEfuseMac();
      for (int i = 0; i < 6; i++) mac[i] = (uint8_t)(fallback >> (8 * i));
    }
    snprintf(suffix, sizeof(suffix), "%02X%02X%02X%02X%02X%02X",
             mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
  }
  return suffix;
}

inline const char *vibscopeChipSerial() {
  static char serial[24] = "";
  if (serial[0] == '\0') {
    snprintf(serial, sizeof(serial), "TR-2607-12-%s", vibscopeChipSuffix());
  }
  return serial;
}
