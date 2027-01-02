"""Athena-4 overlay for the maintained and staged Achilles sources.

Applied after the Athena-3 Modbus retry overlay. It adds:
  * unit sync (include/unit_sync.h): the boards of one multi-channel VibScope
    share WiFi/MQTT settings over ESP-NOW and show a read-only slot overview;
  * the unit-file sensor profile, written at flashing time per slot;
  * sensor-fault audit fixes:
      - baseline calibration no longer burns its attempt budget inside the
        Modbus failure backoff, so one bad frame cannot fail calibration;
      - a decoded value rejected by the profile (invalidRaw, validRange or a
        non-finite number) is counted and named in lastError instead of
        showing an unexplained "communication fault";
      - a failed boot probe retries calibration after 10 s, not 60 s, so
        boards on a shared supply whose sensors start slowly recover sooner.
"""

from pathlib import Path

FIRMWARE_VERSION = "Athena-4"


def _replace(source, old, new, count=1):
    if source.count(old) != count:
        raise RuntimeError("Athena-4 overlay needs review: " + old.strip()[:80])
    return source.replace(old, new)


def apply_athena4(source):
    if "unitSyncService" in source:
        return source  # already applied (maintained source)

    # Prototypes used before unit_sync.h is included.
    source = _replace(
        source,
        "bool parseSensorProfileJson(const String &json, ModbusSensorProfile &profile, String &error);\n",
        "bool parseSensorProfileJson(const String &json, ModbusSensorProfile &profile, String &error);\n"
        "void applySavedNetworkSettings();\n"
        "void unitSyncBegin();\n"
        "void unitSyncService();\n"
        "void unitSyncLocalNetworkSaved(bool networkChanged);\n"
        "String unitSyncSaveMessage(bool networkChanged);\n"
        "bool unitSyncLoadFactoryProfile(ModbusSensorProfile &profile);\n"
        "void appendUnitSyncStatus(String &json, unsigned long now);\n")

    # Unit-file profile: used when no uploaded profile is stored, which is the
    # state right after flashing (the upload erases the whole flash).
    source = _replace(
        source,
        "  } else {\n    // Empty or corrupted profile storage never prevents operation: the",
        "  } else if (unitSyncLoadFactoryProfile(ACTIVE_SENSOR_PROFILE)) {\n"
        "    // [Athena-4] Profile chosen for this slot in the unit file at flashing.\n"
        "    sensorProfileLoadedFromStorage = true;\n"
        "    useSplitModbusReads = !ACTIVE_SENSOR_PROFILE.supportsContiguousFastFrame;\n"
        "    Serial.printf(\"[Profile] Loaded '%s' from the unit file.\\n\",\n"
        "                  ACTIVE_SENSOR_PROFILE.profileKey);\n"
        "  } else {\n    // Empty or corrupted profile storage never prevents operation: the")

    # handleSave: share changed network settings with the unit.
    source = _replace(
        source,
        "  const bool setupApCredentialsChanged =\n"
        "    setupApSsid != oldSetupApSsid || setupApPass != oldSetupApPass;",
        "  // [Athena-4] Only WiFi and MQTT settings are shared with sibling boards.\n"
        "  const bool unitNetworkChanged =\n"
        "    wifiSsid != oldWifiSsid || wifiPass != oldWifiPass ||\n"
        "    wifiEnterpriseUser != oldWifiEnterpriseUser ||\n"
        "    mqttBroker != oldMqttBroker || mqttUser != oldMqttUser ||\n"
        "    mqttPass != oldMqttPass || mqttPort != oldMqttPort;\n"
        "  unitSyncLocalNetworkSaved(unitNetworkChanged);\n"
        "  const bool setupApCredentialsChanged =\n"
        "    setupApSsid != oldSetupApSsid || setupApPass != oldSetupApPass;")
    source = _replace(
        source,
        "  if (setupApCredentialsChanged) {\n    successMessage +=",
        "  successMessage += unitSyncSaveMessage(unitNetworkChanged);\n"
        "  if (setupApCredentialsChanged) {\n    successMessage +=")

    # Move the "apply saved WiFi/MQTT settings" tail of handleSave() into a
    # function, so settings received from a sibling take the same path.
    start_marker = "  mqttClient.disconnect();\n  mqttClient.setServer(mqttBroker.c_str(), mqttPort);"
    end_marker = ('    beginStaConnection("settings saved");\n  }\n}\n\n'
                  "void handleProfileUploadStream() {")
    if source.count(start_marker) != 1 or source.count(end_marker) != 1:
        raise RuntimeError("Athena-4 overlay needs review: handleSave apply block")
    start = source.index(start_marker)
    end = source.index(end_marker)
    block = source[start:end] + '    beginStaConnection("settings saved");\n  }\n'
    source = (source[:start] + "  applySavedNetworkSettings();\n}\n\n"
              "// [Athena-4] Shared by handleSave() and settings received from a sibling.\n"
              "void applySavedNetworkSettings() {\n" + block + "}\n\n"
              "void handleProfileUploadStream() {" + source[end + len(end_marker):])

    # /status: unit overview and decode rejects.
    source = _replace(
        source,
        "  statusLedService.appendStatus(json, statusNow);",
        "  statusLedService.appendStatus(json, statusNow);\n"
        "  appendUnitSyncStatus(json, statusNow);")
    source = _replace(
        source,
        '  json += "\\"retryRecoveredCount\\":" + String(modbusRetryRecoveredCount) + ",";',
        '  json += "\\"retryRecoveredCount\\":" + String(modbusRetryRecoveredCount) + ",";\n'
        '  json += "\\"decodeRejectCount\\":" + String(sensorDecodeRejectCount) + ",";')

    # Unit sync service.
    source = _replace(source, "\nvoid setup() {\n",
                      '\n#include "unit_sync.h"\n\nvoid setup() {\n')
    source = _replace(
        source,
        "  WiFi.onEvent(onWifiEvent);\n  startSetupPortal();\n",
        "  WiFi.onEvent(onWifiEvent);\n  startSetupPortal();\n"
        "  unitSyncBegin();  // [Athena-4] needs the radio started above\n")
    source = _replace(
        source,
        "  serviceWiFi();\n\n  unsigned long now = millis();",
        "  serviceWiFi();\n  unitSyncService();\n\n  unsigned long now = millis();")

    # --- Sensor-fault audit fixes ---------------------------------------------
    source = _replace(
        source,
        "uint32_t      modbusNoiseByteCount = 0;",
        "uint32_t      modbusNoiseByteCount = 0;\n"
        "uint32_t      sensorDecodeRejectCount = 0;")
    source = _replace(
        source,
        "bool decodeFieldFromBlock(const ModbusFieldProfile &field,\n",
        "// [Athena-4] The bus answered, but the profile rejected the value. Name it\n"
        "// so a technician does not chase a wiring fault that is not there.\n"
        "void noteDecodeReject(const char *label) {\n"
        "  saturatingAdd(sensorDecodeRejectCount);\n"
        "  snprintf(lastModbusErrorReason, sizeof(lastModbusErrorReason),\n"
        "           \"%s:value rejected by profile (invalidRaw/validRange/non-finite)\",\n"
        "           label ? label : \"sensor\");\n"
        "  static unsigned long lastLogMs = 0;\n"
        "  if (millis() - lastLogMs >= SENSOR_LOG_INTERVAL_MS) {\n"
        "    lastLogMs = millis();\n"
        "#if defined(CONTROLLER_LOG_PRINTF)\n"
        "    CONTROLLER_LOG_PRINTF(\"[Sensor] %s\\n\", lastModbusErrorReason);\n"
        "#else\n"
        "    Serial.printf(\"[Sensor] %s\\n\", lastModbusErrorReason);\n"
        "#endif\n"
        "  }\n"
        "}\n\n"
        "bool decodeFieldFromBlock(const ModbusFieldProfile &field,\n")
    source = _replace(
        source,
        "            data, decoded[axis])) {\n        return false;",
        "            data, decoded[axis])) {\n        noteDecodeReject(label);\n        return false;")
    source = _replace(
        source,
        "frameBase, frameCount, data, acceleration[axis])) {\n      return false;",
        "frameBase, frameCount, data, acceleration[axis])) {\n"
        "      noteDecodeReject(\"bulkRead acceleration\");\n      return false;")
    source = _replace(
        source,
        "bool calibrateSensorBaseline() {",
        "// [Athena-4] During calibration, wait out the failure backoff instead of\n"
        "// counting skipped reads as attempts. Before, one bad frame could burn about\n"
        "// 45 of the 250 attempts without touching the bus and fail calibration.\n"
        "void waitForModbusBackoff() {\n"
        "  if (lastModbusFailureMs == 0) return;\n"
        "  const unsigned long elapsed = millis() - lastModbusFailureMs;\n"
        "  if (elapsed < MODBUS_FAILURE_BACKOFF_MS) {\n"
        "    delay(MODBUS_FAILURE_BACKOFF_MS - elapsed);\n"
        "    feedWatchdog();\n"
        "  }\n"
        "}\n\n"
        "bool calibrateSensorBaseline() {")
    source = _replace(
        source,
        "    attempts++;\n    float ax = 0.0f, ay = 0.0f, az = 0.0f;\n",
        "    attempts++;\n    waitForModbusBackoff();\n    float ax = 0.0f, ay = 0.0f, az = 0.0f;\n",
        count=2)
    source = _replace(
        source,
        "    !sensorReadyForCalibration || !calibrateSensorBaseline();\n"
        "  if (baselineCalibrationPending) {\n",
        "    !sensorReadyForCalibration || !calibrateSensorBaseline();\n"
        "  if (baselineCalibrationPending) {\n"
        "    // [Athena-4] Retry after 10 s instead of 60 s. Sensors sharing one supply\n"
        "    // with other boards can need longer than the 800 ms boot settle time.\n"
        "    lastBaselineCalibrationAttemptMs =\n"
        "      millis() - (BASELINE_RETRY_INTERVAL_MS - 10000UL);\n")
    return source


def apply_slot_names(source):
    """Athena-4 slot names: a flashed unit board starts with its slot name
    (for example VS4-001-CH1) as setup AP name and identification name,
    instead of its serial. Both stay editable on the setup page."""
    if "unitSyncDefaultApSsid" in source and "String unitSyncDefaultApSsid();" in source:
        return source  # already applied (maintained source)
    source = _replace(
        source,
        "void appendUnitSyncStatus(String &json, unsigned long now);\n",
        "void appendUnitSyncStatus(String &json, unsigned long now);\n"
        "String unitSyncDefaultApSsid();\n"
        "String unitSyncDefaultName();\n")
    source = _replace(
        source,
        "  if (ssidWasFactoryDefault) setupApSsid = deviceId;",
        "  if (ssidWasFactoryDefault) setupApSsid = unitSyncDefaultApSsid();\n"
        "  // [Athena-4] A unit board without a saved name shows its slot name.\n"
        "  if (identificationName.length() == 0) identificationName = unitSyncDefaultName();")
    return source


def apply_factory_network(source):
    """Athena-4: optional WiFi/MQTT settings from the unit file, applied on the
    first boot after flashing so the unit connects without the setup page."""
    if "unitSyncApplyFactoryNetwork();" in source:
        return source  # already applied (maintained source)
    return _replace(
        source,
        "  loadPreferences();\n  // IVSS owns credentials in Preferences.",
        "  loadPreferences();\n"
        "  unitSyncApplyFactoryNetwork();  // [Athena-4] unit-file network, first boot only\n"
        "  // IVSS owns credentials in Preferences.")


def apply_version(source):
    old = 'const char         *FIRMWARE_VERSION           = "Athena-3";'
    if source.count(old) != 1:
        raise RuntimeError("Athena-3 version definition changed; review the Athena-4 overlay")
    return source.replace(old, old.replace('"Athena-3"', '"%s"' % FIRMWARE_VERSION))


def apply_chip_serial(source):
    """Athena-4 standalone flashing: the serial comes from the chip's factory
    MAC (TR-2607-12-<12 hex digits>), not from a build-time registry. One
    firmware binary then serves every board, the serial is unique without a
    shared list, and it survives re-flashing. See include/chip_identity.h."""
    if '#include "chip_identity.h"' in source:
        return source  # already applied (maintained source)
    source = _replace(
        source,
        'const char         *BUILD_SERIAL_NUMBER        = IVSS_BUILD_SERIAL;',
        '// [Athena-4] Serial from the chip MAC, the same for every flash of a board.\n'
        '#include "chip_identity.h"\n'
        '#define BUILD_SERIAL_NUMBER (vibscopeChipSerial())')
    return _replace(
        source,
        'const char *SETUP_PIN    = IVSS_BUILD_SUFFIX;',
        '#define SETUP_PIN (vibscopeChipSuffix())  // [Athena-4] factory setup AP password')


def apply_unit_ap_password(source):
    """The flasher can set each unit's setup AP password (unit settings record
    8). Without one, the factory password stays the serial's 12 digits."""
    if "unitSyncFactoryApPassword" in source:
        return source
    return _replace(
        source,
        '#define SETUP_PIN (vibscopeChipSuffix())  // [Athena-4] factory setup AP password',
        'const char *unitSyncFactoryApPassword();  // include/unit_sync.h\n'
        '#define SETUP_PIN (unitSyncFactoryApPassword())  // [Athena-4] factory setup AP password')


_SETUP_CSS = Path(__file__).with_name("setup_page_look.css")


def apply_setup_page_look(source):
    """Setup portal in the vibscope.tech look (scripts/setup_page_look.css):
    white page, navy header band, blue section numbers, square navy buttons,
    IBM Plex Sans where the phone has it. Also names the page VibScope."""
    if "--navy:#0b2a45" in source:
        return source
    start = source.index("static const char HTML_HEAD[] PROGMEM =")
    style_start = source.index('  "<style>"\n', start) + len('  "<style>"\n')
    style_end = source.index('  "</style></head><body>";', style_start)
    lines = []
    for line in _SETUP_CSS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            assert '"' not in line and "\\" not in line, line
            lines.append('  "' + line + '"\n')
    source = source[:style_start] + "".join(lines) + source[style_end:]
    source = _replace(source, "<title>IVSS Setup</title>",
                      "<meta name='theme-color' content='#0b2a45'><title>VibScope Setup</title>")
    source = _replace(source, "<h1><span class='brand-word'>IVSS</span> Setup</h1>",
                      "<h1><span class='brand-word'>VibScope</span> Setup</h1>")
    source = _replace(source, "<p class='hint' style='padding:0 16px 12px'>",
                      "<p class='hint' style='padding:0 0 12px 27px'>")
    source = _replace(source, "<p class='hint'>Default: the full TR serial number. Does not change the Device ID.</p>",
                      "<p class='hint'>Default: the slot name given by the VibScope Flasher, or the serial "
                      "number. Does not change the Device ID.</p>")
    source = _replace(source, "<p class='hint'>Default: the last 12 digits of the Device ID. 8-63 characters to change it.</p>",
                      "<p class='hint'>Default: the unit password given by the VibScope Flasher, or the last 12 "
                      "characters of the Device ID. 8-63 characters to change it.</p>")
    return source.replace("style='color:#39c1ff'", "style='color:var(--blue)'")


def apply_setup_ap_sensor_fault_close(source):
    """Heat fix. The setup AP closed only 10 min after a publish with a valid
    sensor frame, so a board without a working sensor kept its AP open for
    ever. The ESP32 cannot modem-sleep while it is a SoftAP (beacons and
    receiver stay on), so such a board ran hot in its closed casing.

    Now, once the network path is proven (telemetry accepted by MQTT and a
    fresh dashboard heartbeat), a board whose sensor is faulty closes its AP
    after 30 min. That leaves time on site to upload a corrected sensor
    profile. Valid telemetry keeps the 10 min window, and starts it afresh if
    it arrives during a 30 min one. Network or server outages reopen the AP as
    before; a power cycle or setup trigger still opens it."""
    if "SETUP_AP_SENSOR_FAULT_WINDOW_MS" in source:
        return source
    source = _replace(
        source,
        "const unsigned long SETUP_AP_HEALTHY_WINDOW_MS   = 10UL * 60UL * 1000UL; // close AP 10 min after first valid MQTT publish\n",
        "const unsigned long SETUP_AP_HEALTHY_WINDOW_MS   = 10UL * 60UL * 1000UL; // close AP 10 min after first valid MQTT publish\n"
        "// [Athena-4] Network and dashboard proven, sensor faulty: close the AP after\n"
        "// 30 min. An open SoftAP stops WiFi modem sleep and heats the board.\n"
        "const unsigned long SETUP_AP_SENSOR_FAULT_WINDOW_MS = 30UL * 60UL * 1000UL;\n")
    source = _replace(
        source,
        "unsigned long setupApHealthyPublishMs = 0;\n",
        "unsigned long setupApHealthyPublishMs = 0;\n"
        "unsigned long setupApCloseWindowMs    = SETUP_AP_HEALTHY_WINDOW_MS;\n")
    source = _replace(
        source,
        "void armSetupApLifetimeAfterHealthyPublish();\n",
        "void armSetupApLifetimeAfterHealthyPublish(bool sensorValid);\n")
    # The staged archive logs with Serial.println, the maintained source with
    # CONTROLLER_LOG_PRINTLN; keep whichever the file uses.
    log = None
    for candidate in ("CONTROLLER_LOG_PRINTLN", "Serial.println"):
        old_body = (
            "void armSetupApLifetimeAfterHealthyPublish() {\n"
            "  recoverySetupApLatched = false;\n"
            "  if (!setupApStarted || setupApExpiryArmed) return;\n"
            "  setupApHealthyPublishMs = millis();\n"
            "  setupApExpiryArmed = true;\n"
            "  " + candidate + "(\"[AP] Valid sensor telemetry published; setup AP will close in 10 minutes.\");\n"
            "}\n")
        if source.count(old_body) == 1:
            log = candidate
            break
    if log is None:
        raise RuntimeError("Athena-4 overlay needs review: armSetupApLifetimeAfterHealthyPublish")
    source = source.replace(
        old_body,
        "void armSetupApLifetimeAfterHealthyPublish(bool sensorValid) {\n"
        "  recoverySetupApLatched = false;\n"
        "  if (!setupApStarted) return;\n"
        "  if (setupApExpiryArmed) {\n"
        "    // Valid telemetry during the longer sensor-fault window: the board is\n"
        "    // now fully healthy, so use the normal 10 min from this publish.\n"
        "    if (sensorValid && setupApCloseWindowMs != SETUP_AP_HEALTHY_WINDOW_MS) {\n"
        "      setupApHealthyPublishMs = millis();\n"
        "      setupApCloseWindowMs = SETUP_AP_HEALTHY_WINDOW_MS;\n"
        "      " + log + "(\"[AP] Sensor telemetry is valid now; setup AP will close in 10 minutes.\");\n"
        "    }\n"
        "    return;\n"
        "  }\n"
        "  setupApHealthyPublishMs = millis();\n"
        "  setupApExpiryArmed = true;\n"
        "  setupApCloseWindowMs = sensorValid ? SETUP_AP_HEALTHY_WINDOW_MS\n"
        "                                     : SETUP_AP_SENSOR_FAULT_WINDOW_MS;\n"
        "  " + log + "(sensorValid\n"
        "    ? \"[AP] Valid sensor telemetry published; setup AP will close in 10 minutes.\"\n"
        "    : \"[AP] Network and dashboard work but the sensor is faulty; setup AP will close in 30 minutes.\");\n"
        "}\n")
    source = _replace(
        source,
        "      millis() - setupApHealthyPublishMs < SETUP_AP_HEALTHY_WINDOW_MS) {\n",
        "      millis() - setupApHealthyPublishMs < setupApCloseWindowMs) {\n")
    source = _replace(
        source,
        "        // Broker acceptance alone is not end-to-end recovery: Mosquitto may be\n"
        "        // alive while the Node dashboard is stopped. Only a valid sensor frame\n"
        "        // plus a fresh application heartbeat may begin the AP close window.\n"
        "        if (sensorOk && nodeServerHeartbeatFresh(lastPublishOkMs)) {\n"
        "          armSetupApLifetimeAfterHealthyPublish();\n"
        "        }\n",
        "        // Broker acceptance alone is not end-to-end recovery: Mosquitto may be\n"
        "        // alive while the Node dashboard is stopped. A fresh application\n"
        "        // heartbeat must accompany the publish. Valid sensor data starts the\n"
        "        // 10 min close window; a faulty sensor the 30 min one, so a board\n"
        "        // without a working sensor does not keep its AP (and radio) on for ever.\n"
        "        if (sensorOk && nodeServerHeartbeatFresh(lastPublishOkMs)) {\n"
        "          armSetupApLifetimeAfterHealthyPublish(true);\n"
        "        } else if (nodeServerHeartbeatFresh(lastPublishOkMs)) {\n"
        "          armSetupApLifetimeAfterHealthyPublish(false);\n"
        "        }\n")
    return source
