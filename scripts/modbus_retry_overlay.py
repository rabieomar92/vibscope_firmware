"""Athena-3 Modbus error policy for the maintained and staged Achilles sources.

Athena treated one corrupted or late frame like a dead sensor: the next poll
waited 2 s, three failed bulk reads forced split reads for 30 s, and a failed
transaction was never retried. On a long or slightly noisy RS485 line this
turned rare frame errors into long data gaps.

Athena-3 changes only the policy around a failed transaction:
  * a timeout, CRC or framing failure is retried once at once;
  * the 2 s fault cadence starts after 3 complete failed acquisitions;
  * the 250 ms failure backoff applies within an acquisition, not to the next;
  * the optimized bulk read is retried after 10 s of split-read fallback;
  * /status reports retry counters.
The frame parser, CRC check, timeouts and UART recovery are unchanged.
"""

FIRMWARE_VERSION = "Athena-3"


def apply_modbus_retry(source):
    if "readModbusRegistersFunctionOnce" in source:
        return source  # already applied (maintained source)

    replacements = (
        # Policy constants.
        ('const uint8_t       MODBUS_FAILURES_BEFORE_RECOVERY = 10;\n',
         'const uint8_t       MODBUS_FAILURES_BEFORE_RECOVERY = 10;\n'
         '// [Athena-3] One bad frame is normal on a long RS485 line. Retry it once\n'
         '// at once, and slow polling only after several complete acquisitions fail.\n'
         'const uint8_t       MODBUS_TRANSIENT_RETRIES = 1;\n'
         'const uint8_t       SENSOR_FAILED_ACQUISITIONS_BEFORE_SLOW_POLL = 3;\n'),
        ('const unsigned long FAST_FRAME_RETRY_INTERVAL_MS = 30000;',
         'const unsigned long FAST_FRAME_RETRY_INTERVAL_MS = 10000;'),
        # Runtime state.
        ('uint8_t       consecutiveModbusFailures = 0;\n',
         'uint8_t       consecutiveModbusFailures = 0;\n'
         'uint8_t       consecutiveFailedAcquisitions = 0;\n'
         'bool          modbusLastFailureTransient = false;\n'
         'bool          modbusImmediateRetry = false;\n'
         'uint32_t      modbusRetryCount    = 0;\n'
         'uint32_t      modbusRetryRecoveredCount = 0;\n'),
        # The failure backoff protects the rest of one acquisition (split reads,
        # calibration bursts). It must not reject the first read of the next poll.
        ('  if (lastModbusFailureMs > 0 && now - lastModbusFailureMs < MODBUS_FAILURE_BACKOFF_MS) {',
         '  const bool failureInThisAcquisition =\n'
         '    lastSensorPollStartMs == 0 ||\n'
         '    (int32_t)(lastModbusFailureMs - lastSensorPollStartMs) >= 0;\n'
         '  if (!modbusImmediateRetry && failureInThisAcquisition &&\n'
         '      lastModbusFailureMs > 0 && now - lastModbusFailureMs < MODBUS_FAILURE_BACKOFF_MS) {'),
        # Only timeouts and corrupted/incomplete frames are worth an immediate
        # retry. Exceptions and invalid local requests are answered faults.
        ('  saturatingAdd(modbusFailCount);\n  if (!sawAnyBytes) {',
         '  saturatingAdd(modbusFailCount);\n  modbusLastFailureTransient = true;\n  if (!sawAnyBytes) {'),
        # Acquisition-level failure count drives the slow fault cadence.
        ('  if (!ok) {\n    if (sensorReadFailCount < UINT8_MAX) sensorReadFailCount++;',
         '  // [Athena-3] Count complete failed acquisitions; one is not a sensor fault.\n'
         '  if (ok) {\n'
         '    consecutiveFailedAcquisitions = 0;\n'
         '  } else if (consecutiveFailedAcquisitions < UINT8_MAX) {\n'
         '    consecutiveFailedAcquisitions++;\n'
         '  }\n'
         '  if (!ok) {\n    if (sensorReadFailCount < UINT8_MAX) sensorReadFailCount++;'),
        ('    consecutiveModbusFailures = 0;\n    lastModbusFailureMs = 0;\n',
         '    consecutiveModbusFailures = 0;\n    consecutiveFailedAcquisitions = 0;\n'
         '    lastModbusFailureMs = 0;\n'),
        ('  if (consecutiveModbusFailures > 0 || modbusRecoveryActive()) {',
         '  if (consecutiveFailedAcquisitions >= SENSOR_FAILED_ACQUISITIONS_BEFORE_SLOW_POLL ||\n'
         '      modbusRecoveryActive()) {'),
        # Diagnostics.
        ('  json += "\\"echoCount\\":" + String(modbusEchoCount) + ",";',
         '  json += "\\"echoCount\\":" + String(modbusEchoCount) + ",";\n'
         '  json += "\\"retryCount\\":" + String(modbusRetryCount) + ",";\n'
         '  json += "\\"retryRecoveredCount\\":" + String(modbusRetryRecoveredCount) + ",";\n'
         '  json += "\\"consecutiveFailedAcquisitions\\":" + String(consecutiveFailedAcquisitions) + ",";'),
    )
    for old, new in replacements:
        if source.count(old) != 1:
            raise RuntimeError("Modbus retry overlay needs review: " + old.strip()[:80])
        source = source.replace(old, new)

    header = ("bool readModbusRegistersFunction(uint8_t readFunction, uint16_t startReg,\n"
              "                                 uint16_t count, uint8_t *data,\n"
              "                                 size_t dataLen, const char *label) {\n")
    if source.count(header) != 1:
        raise RuntimeError("Modbus retry overlay needs review: transaction definition")
    start = source.index(header)
    end = source.index("\nstruct DecodedProfileField {", start)
    once = source[start:end].replace(
        "bool readModbusRegistersFunction(", "bool readModbusRegistersFunctionOnce(", 1)
    wrapper = '''
bool readModbusRegistersFunction(uint8_t readFunction, uint16_t startReg,
                                 uint16_t count, uint8_t *data,
                                 size_t dataLen, const char *label) {
  // [Athena-3] Retry a timeout or corrupted frame once before the failure can
  // count toward slow polling. Every attempt still updates the counters.
  modbusLastFailureTransient = false;
  if (readModbusRegistersFunctionOnce(
        readFunction, startReg, count, data, dataLen, label)) {
    return true;
  }
  for (uint8_t attempt = 0; attempt < MODBUS_TRANSIENT_RETRIES; attempt++) {
    if (!modbusLastFailureTransient || modbusRecoveryActive()) return false;
    saturatingAdd(modbusRetryCount);
    modbusLastFailureTransient = false;
    modbusImmediateRetry = true;
    const bool ok = readModbusRegistersFunctionOnce(
      readFunction, startReg, count, data, dataLen, label);
    modbusImmediateRetry = false;
    if (ok) {
      saturatingAdd(modbusRetryRecoveredCount);
      return true;
    }
  }
  return false;
}
'''
    return source[:start] + once + wrapper + source[end:]


def apply_version(source):
    old = 'const char         *FIRMWARE_VERSION           = "Athena";'
    if source.count(old) != 1:
        raise RuntimeError("Athena version definition changed; review the Athena-3 overlay")
    return source.replace(old, old.replace('"Athena"', '"%s"' % FIRMWARE_VERSION))
