// Host test for the Athena-4 unit sync wire format (include/unit_sync_protocol.h).
// Build: g++ -std=c++11 -Wall -Wextra -I include test/host/unit_sync_protocol_test.cpp
#include "unit_sync_protocol.h"

#include <cassert>
#include <cstdio>

using namespace unitsync;

static NetworkConfig sampleConfig() {
  NetworkConfig c = {};
  c.version = 7;
  c.origin = 0x1234;
  strcpy(c.ssid, "PlantFloor");
  strcpy(c.password, "secret-pass");
  strcpy(c.broker, "192.168.1.20");
  strcpy(c.mqttUser, "ivss");
  strcpy(c.mqttPassword, "mq-pass");
  c.mqttPort = 1883;
  return c;
}

static void testConfigRoundTrip() {
  uint8_t buffer[MAX_PLAINTEXT_BYTES];
  NetworkConfig in = sampleConfig();
  const size_t length = encodeConfig(in, buffer, sizeof(buffer));
  assert(length > 0);
  NetworkConfig out;
  assert(decodeConfig(buffer, length, out));
  assert(sameNetwork(in, out) && out.version == 7 && out.origin == 0x1234);
  // Truncated or extended buffers are rejected.
  assert(!decodeConfig(buffer, length - 1, out));
  buffer[length] = 0;
  assert(!decodeConfig(buffer, length + 1, out));
}

static void testConfigLimits() {
  uint8_t buffer[MAX_PLAINTEXT_BYTES];
  NetworkConfig c = sampleConfig();
  memset(c.ssid, 'S', 32); c.ssid[32] = '\0';
  memset(c.password, 'P', 63); c.password[63] = '\0';
  memset(c.enterpriseUser, 'E', 127); c.enterpriseUser[127] = '\0';
  memset(c.broker, 'B', 128); c.broker[128] = '\0';
  memset(c.mqttUser, 'U', 64); c.mqttUser[64] = '\0';
  memset(c.mqttPassword, 'Q', 64); c.mqttPassword[64] = '\0';
  const size_t length = encodeConfig(c, buffer, sizeof(buffer));
  assert(length > 0 && length <= MAX_PLAINTEXT_BYTES);
  NetworkConfig out;
  assert(decodeConfig(buffer, length, out) && sameNetwork(c, out));
  // The largest config must fit the fragment budget.
  assert(fragmentCountFor(length + GCM_NONCE_BYTES + GCM_TAG_BYTES) <= MAX_FRAGMENTS);

  NetworkConfig bad = sampleConfig();
  strcpy(bad.password, "short");  // WPA2 needs 8-63 characters
  size_t badLength = encodeConfig(bad, buffer, sizeof(buffer));
  assert(!decodeConfig(buffer, badLength, out));
  strcpy(bad.enterpriseUser, "user");  // Enterprise accepts any non-blank password
  badLength = encodeConfig(bad, buffer, sizeof(buffer));
  assert(decodeConfig(buffer, badLength, out));
  bad = sampleConfig();
  bad.ssid[0] = '\0';
  badLength = encodeConfig(bad, buffer, sizeof(buffer));
  assert(!decodeConfig(buffer, badLength, out));
  bad = sampleConfig();
  bad.version = 0;
  badLength = encodeConfig(bad, buffer, sizeof(buffer));
  assert(!decodeConfig(buffer, badLength, out));
}

static void testVersionOrder() {
  assert(isNewer(2, 1, 1, 9));
  assert(!isNewer(1, 9, 2, 1));
  assert(isNewer(3, 5, 3, 4));   // same version: higher origin wins
  assert(!isNewer(3, 4, 3, 5));
  assert(!isNewer(3, 4, 3, 4));  // identical: not newer, so no loop
  assert(!isNewer(0, 99, 0, 1)); // unconfigured never wins
  assert(isNewer(1, 1, 0, 0));
}

static void testBeacon() {
  uint8_t buffer[MAX_PLAINTEXT_BYTES];
  Beacon b = {};
  b.slot = 2; b.slotCount = 4; b.flags = FLAG_SENSOR_OK | FLAG_STA_UP;
  b.version = 5; b.origin = 77; b.uptimeSeconds = 3600; b.resetReason = 1;
  strcpy(b.serial, "TR-2607-12-634318944559");
  strcpy(b.profile, "bx2601a_wz01m");
  strcpy(b.firmware, "Athena-4");
  memset(b.name, 'N', 32); b.name[32] = '\0';  // longest slot name
  const size_t length = encodeBeacon(b, buffer, sizeof(buffer));
  assert(length > 0 && length + GCM_NONCE_BYTES + GCM_TAG_BYTES <= MAX_FRAGMENT_DATA);
  Beacon out;
  assert(decodeBeacon(buffer, length, out));
  assert(out.slot == 2 && out.slotCount == 4 && out.version == 5 &&
         strcmp(out.profile, "bx2601a_wz01m") == 0 && strcmp(out.name, b.name) == 0);
  b.slot = 5;  // slot beyond the unit size
  const size_t badLength = encodeBeacon(b, buffer, sizeof(buffer));
  assert(!decodeBeacon(buffer, badLength, out));
}

static void testHeader() {
  uint8_t frame[MAX_FRAME_BYTES] = {};
  Header h = {MAGIC, PROTOCOL, TYPE_CONFIG, 0xA1B2C3D4, 42, 1, 3};
  writeHeader(frame, h);
  Header out;
  assert(readHeader(frame, HEADER_BYTES + 1, 0xA1B2C3D4, out));
  assert(out.messageId == 42 && out.fragmentIndex == 1 && out.fragmentCount == 3);
  assert(!readHeader(frame, HEADER_BYTES + 1, 0x11111111, out));  // other unit
  assert(!readHeader(frame, HEADER_BYTES, 0xA1B2C3D4, out));      // no payload
  h.fragmentIndex = 3;
  writeHeader(frame, h);
  assert(!readHeader(frame, HEADER_BYTES + 1, 0xA1B2C3D4, out));  // index out of range
}

static void sendFragments(Reassembler &r, const uint8_t mac[6], const uint8_t *blob,
                          size_t blobLength, uint32_t id, const int *order,
                          uint8_t *out, size_t &outLength, int &completions) {
  const uint8_t count = fragmentCountFor(blobLength);
  Header h = {MAGIC, PROTOCOL, TYPE_CONFIG, 7, id, 0, count};
  uint8_t aad[GCM_AAD_BYTES];
  for (uint8_t n = 0; n < count; n++) {
    const uint8_t index = (uint8_t)order[n];
    h.fragmentIndex = index;
    uint8_t frame[MAX_FRAME_BYTES];
    writeHeader(frame, h);
    const size_t offset = (size_t)index * MAX_FRAGMENT_DATA;
    const size_t length = blobLength - offset < MAX_FRAGMENT_DATA
      ? blobLength - offset : MAX_FRAGMENT_DATA;
    memcpy(frame + HEADER_BYTES, blob + offset, length);
    Header parsed;
    assert(readHeader(frame, HEADER_BYTES + length, 7, parsed));
    if (r.add(mac, frame, HEADER_BYTES + length, parsed, 100, out, outLength, aad)) {
      completions++;
      assert(memcmp(aad, frame, GCM_AAD_BYTES) == 0);
    }
  }
}

static void testReassembly() {
  uint8_t blob[MAX_BLOB_BYTES];
  for (size_t i = 0; i < sizeof(blob); i++) blob[i] = (uint8_t)(i * 7 + 3);
  const uint8_t macA[6] = {1, 2, 3, 4, 5, 6};
  const uint8_t macB[6] = {9, 9, 9, 9, 9, 9};
  static Reassembler r;
  static uint8_t out[MAX_BLOB_BYTES];
  size_t outLength = 0;
  int completions = 0;
  const int inOrder[3] = {0, 1, 2};
  const int shuffled[3] = {2, 0, 1};
  sendFragments(r, macA, blob, 500, 1, inOrder, out, outLength, completions);
  assert(completions == 1 && outLength == 500 && memcmp(out, blob, 500) == 0);
  sendFragments(r, macB, blob, 600, 2, shuffled, out, outLength, completions);
  assert(completions == 2 && outLength == 600 && memcmp(out, blob, 600) == 0);
  sendFragments(r, macB, blob, 300, 4, inOrder, out, outLength, completions);
  assert(completions == 3 && outLength == 300 && memcmp(out, blob, 300) == 0);
  sendFragments(r, macA, blob, 100, 3, inOrder, out, outLength, completions);
  assert(completions == 4 && outLength == 100);
  assert(fragmentCountFor(MAX_BLOB_BYTES + 1) == 0);
}

int main() {
  testConfigRoundTrip();
  testConfigLimits();
  testVersionOrder();
  testBeacon();
  testHeader();
  testReassembly();
  std::puts("PASS: unit sync framing, config and beacon codecs, version order and fragment reassembly");
  return 0;
}
