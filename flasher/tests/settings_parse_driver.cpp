// Host driver: parse a unit settings image with the firmware's own parser
// and print the result, so the Python tests can compare both sides.
#include <cstdio>
#include <vector>
#include "unit_settings.h"

int main(int argc, char **argv) {
  if (argc != 2) return 2;
  FILE *file = std::fopen(argv[1], "rb");
  if (!file) return 2;
  std::vector<uint8_t> data;
  int c;
  while ((c = std::fgetc(file)) != EOF) data.push_back((uint8_t)c);
  std::fclose(file);
  unitsync::UnitSettings s;
  const char *error = nullptr;
  if (!unitsync::parseSettings(data.data(), data.size(), s, &error)) {
    std::printf("ERROR %s\n", error ? error : "?");
    return 0;
  }
  std::printf("unit=%s\nslot=%u\ncount=%u\nname=%s\nkey0=%02x\nkey31=%02x\n", s.unitId,
              (unsigned)s.slot, (unsigned)s.slotCount, s.slotName, s.key[0], s.key[31]);
  if (s.apPassword[0]) std::printf("apPassword=%s\n", s.apPassword);
  if (s.profileLength) {
    std::printf("profile=");
    std::fwrite(data.data() + s.profileOffset, 1, s.profileLength, stdout);
    std::printf("\n");
  }
  if (s.hasNetwork) {
    std::printf("ssid=%s\npassword=%s\nenterprise=%s\nbroker=%s\nport=%u\nmqttUser=%s\nmqttPassword=%s\nrevision=%u\n",
                s.network.ssid, s.network.password, s.network.enterpriseUser, s.network.broker,
                (unsigned)s.network.mqttPort, s.network.mqttUser, s.network.mqttPassword,
                (unsigned)s.network.version);
  }
  return 0;
}
