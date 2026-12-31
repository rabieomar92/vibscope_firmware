import json
import threading

import pytest

from vibscope_flasher import board, firmware, job, settings_image, units

PROFILE_TEXT = json.dumps({"schemaVersion": 3, "profileKey": "witmotion_wtvb01"})


@pytest.fixture
def store(tmp_path, monkeypatch):
    profiles = tmp_path / "data" / "sensor_profiles"
    profiles.mkdir(parents=True)
    (profiles / "witmotion_wtvb01.json").write_text(PROFILE_TEXT, encoding="utf-8")
    (profiles / "banner_qm30vt3.json").write_text(
        json.dumps({"schemaVersion": 3, "profileKey": "banner_qm30vt3"}), encoding="utf-8")
    (profiles / "broken.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(units.paths, "repo_dir", lambda: None)
    monkeypatch.setattr(units.paths, "resource_dir", lambda: tmp_path / "none")
    return units.Store(tmp_path / "data")


def slots(*profiles):
    return {i: {"name": f"VS4-001-CH{i}", "profile": p} for i, p in enumerate(profiles, start=1)}


# --- units ---------------------------------------------------------------------

def test_unit_round_trip_and_legacy_format(store):
    store.save_unit("VS4-001", slots("witmotion_wtvb01", "banner_qm30vt3"), customer="SilTerra")
    assert store.list_units() == ["VS4-001"]
    customer, read = store.read_unit("VS4-001")
    assert customer == "SilTerra" and read[2] == {"name": "VS4-001-CH2", "profile": "banner_qm30vt3"}
    # Unit files from the first Athena-4 flasher list a profile per slot only.
    store.unit_file("OLD").write_text(json.dumps({"slots": {"1": "witmotion_wtvb01"}}), encoding="utf-8")
    assert store.read_unit("OLD")[1][1]["name"] == "OLD-CH1"
    # Network and log files are not units.
    store.save_network("VS4-001", {"ssid": "x", "broker": "b"}, enabled=False)
    store.append_log("VS4-001", {"slot": 1, "serial": "TR"})
    assert store.list_units() == ["OLD", "VS4-001"]


@pytest.mark.parametrize("bad, message", [
    ({1: {"name": "A", "profile": "witmotion_wtvb01"}, 3: {"name": "B", "profile": "witmotion_wtvb01"}}, "no gaps"),
    ({1: {"name": "Same", "profile": "witmotion_wtvb01"}, 2: {"name": "same", "profile": "witmotion_wtvb01"}}, "Two slots"),
    ({1: {"name": " lead", "profile": "witmotion_wtvb01"}}, "not valid"),
    ({1: {"name": "A", "profile": ""}}, "Choose a sensor profile"),
    ({1: {"name": "A", "profile": "missing"}}, "not found"),
    ({1: {"name": "A", "profile": "broken"}}, "not valid JSON"),
])
def test_unit_validation(store, bad, message):
    with pytest.raises(units.UnitError, match=message):
        store.check_unit("VS4-001", bad)


def test_unit_name_rules():
    for good in ("VS4-001", "a_b", "X" * 24):
        units.check_unit_name(good)
    for bad in ("", "VS4 001", "VS4/001", "X" * 25):
        with pytest.raises(units.UnitError):
            units.check_unit_name(bad)


def test_network_rules_and_revision(store):
    good = {"ssid": "Plant", "password": "12345678", "enterpriseUser": "", "broker": "10.0.0.2",
            "port": "1883", "mqttUser": "", "mqttPassword": ""}
    first = store.save_network("VS4-001", good, enabled=True)
    assert first["revision"] == 1 and first["port"] == 1883
    assert store.save_network("VS4-001", good, enabled=True)["revision"] == 1  # unchanged
    assert store.save_network("VS4-001", dict(good, broker="10.0.0.3"), enabled=True)["revision"] == 2
    for bad, message in (({"password": "short"}, "8-63"), ({"ssid": ""}, "SSID"), ({"port": "0"}, "port"),
                         ({"port": "abc"}, "port"), ({"broker": ""}, "broker"),
                         ({"enterpriseUser": "u", "password": ""}, "Enterprise")):
        with pytest.raises(units.UnitError, match=message):
            units.check_network(dict(good, **bad))
    units.check_network(dict(good, password=""))  # open network
    # Disabled settings are saved without checks, so a draft is never lost.
    store.save_network("VS4-002", {"ssid": ""}, enabled=False)


def test_key_handling(store):
    assert store.read_key("VS4-001") is None
    key = store.create_key("VS4-001")
    assert len(key) == 32 and store.read_key("VS4-001") == key
    with pytest.raises(units.UnitError):
        store.create_key("VS4-001")
    store.key_file("VS4-001").write_text("zz", encoding="utf-8")
    with pytest.raises(units.UnitError, match="damaged"):
        store.read_key("VS4-001")


def test_flash_log_latest_per_slot(store):
    store.append_log("VS4-001", {"slot": 1, "serial": "A"})
    store.append_log("VS4-001", {"slot": 1, "serial": "B"})
    store.append_log("VS4-001", {"slot": 2, "serial": "C"})
    latest = store.last_flashes("VS4-001")
    assert latest[1]["serial"] == "B" and latest[2]["serial"] == "C" and "flashedAt" in latest[1]


# --- board ---------------------------------------------------------------------

BOOT_LOG = """ets Jun  8 2016 00:22:57
[Identity] Firmware serial/device ID: TR-2607-12-246F28AABBCC
[Unit] Settings: unit VS4-001 slot 2 of 4, name 'Pump B', profile yes, network no.
[Profile] Loaded 'banner_qm30vt3' from the unit file.
"""


def test_boot_log_parsing():
    info = board.parse_boot_log(BOOT_LOG)
    assert (info.serial, info.unit, info.slot, info.slot_count, info.name, info.profile) == \
        ("TR-2607-12-246F28AABBCC", "VS4-001", 2, 4, "Pump B", "banner_qm30vt3")
    single = board.parse_boot_log("[Unit] No unit settings written; running as a single board.\n"
                                  "[Profile] No validated uploaded profile; using built-in 'witmotion_wtvb01'.")
    assert single.unit == "" and single.unit_problem.startswith("No unit settings") and single.profile == "witmotion_wtvb01"
    assert board.parse_boot_log("garbage \x00\xff").empty


def test_serial_from_mac():
    assert board.serial_from_mac("24:6f:28:aa:bb:cc") == "TR-2607-12-246F28AABBCC"
    with pytest.raises(board.BoardError):
        board.serial_from_mac("24:6f")


def test_flash_size_parse():
    assert board.flash_size_bytes("4MB") == 4 * 1024 * 1024
    assert board.flash_size_bytes("512KB") == 512 * 1024
    assert board.flash_size_bytes("unknown") is None


def test_esptool_messages():
    assert "BOOT" in board._esptool_problem(["A fatal error occurred: Failed to connect to ESP32: No serial data received."], "x")
    assert "in use" in board._esptool_problem([], "could not open port 'COM5': PermissionError(13, 'Access is denied.')")


def test_line_writer_splits_carriage_returns():
    seen = []
    writer = board._LineWriter(seen.append)
    writer.write("Writing at 0x1000... (10 %)\rWriting at 0x2000... (20 %)\nDone")
    writer.close_line()
    assert seen == ["Writing at 0x1000... (10 %)", "Writing at 0x2000... (20 %)", "Done"]


# --- firmware manifest -------------------------------------------------------------

def make_bundle(folder, overlap=False):
    import hashlib
    folder.mkdir(parents=True, exist_ok=True)
    entries = []
    for offset, name, size in ((0x1000, "bootloader.bin", 100), (0x10000 if not overlap else 0x1010, "firmware.bin", 300)):
        (folder / name).write_bytes(b"\x01" * size)
        entries.append({"offset": f"0x{offset:X}", "file": name,
                        "sha256": hashlib.sha256(b"\x01" * size).hexdigest()})
    (folder / "manifest.json").write_text(json.dumps({
        "firmware": "Athena-4", "build": "abc", "flash": {"mode": "dio", "freq": "40m", "size": "4MB"},
        "images": entries, "settingsOffset": "0x3E0000", "settingsSize": 65536, "settingsFormat": 1}))
    return folder


def test_firmware_bundle_checks(tmp_path):
    loaded = firmware.load(make_bundle(tmp_path / "ok"))
    assert loaded.settings_offset == 0x3E0000 and len(loaded.images) == 2 and loaded.label == "Athena-4 (abc)"
    damaged = make_bundle(tmp_path / "bad")
    (damaged / "firmware.bin").write_bytes(b"\x02" * 300)
    with pytest.raises(firmware.FirmwareError, match="damaged"):
        firmware.load(damaged)
    with pytest.raises(firmware.FirmwareError, match="overlap"):
        firmware.load(make_bundle(tmp_path / "overlap", overlap=True))
    with pytest.raises(firmware.FirmwareError, match="No firmware"):
        firmware.load(tmp_path / "empty")


# --- the per-board job with a fake board ---------------------------------------------

class FakeBoard:
    def __init__(self, monkeypatch, before="", after=BOOT_LOG, connect_fails=0, write_fails=0):
        self.before, self.after = before, after
        self.connect_fails, self.write_fails = connect_fails, write_fails
        self.written = None
        self.boots = 0
        monkeypatch.setattr(board, "read_boot_log", self.read_boot_log)
        monkeypatch.setattr(board, "identify", self.identify)
        monkeypatch.setattr(board, "write", self.write)

    def read_boot_log(self, port, seconds=8.0, until=None, cancel=None):
        self.boots += 1
        return board.parse_boot_log(self.after if self.written else self.before)

    def identify(self, port, on_line, baud=board.FAST_BAUD):
        if self.connect_fails:
            self.connect_fails -= 1
            raise board.BoardError("The board did not enter flashing mode.")
        return board.ChipInfo("24:6f:28:aa:bb:cc", "TR-2607-12-246F28AABBCC", "ESP32-D0WD-V3", "4MB")

    def write(self, port, fw, image, on_line, on_progress, baud=board.FAST_BAUD):
        if self.write_fails:
            self.write_fails -= 1
            raise board.BoardError("The connection to the board broke while flashing.")
        on_progress(50.0)
        self.written = settings_image.parse(image)
        on_progress(100.0)


def make_job(**changes):
    values = dict(port="COM5", unit="VS4-001", slot=2, slot_count=4, name="Pump B", key=bytes(32),
                  profile_name="banner_qm30vt3", profile_key="banner_qm30vt3",
                  profile_text='{"schemaVersion":3,"profileKey":"banner_qm30vt3"}')
    values.update(changes)
    return job.SlotJob(**values)


FW = firmware.Firmware("Athena-4", "abc", "", "dio", "40m", "4MB", 0x3E0000, 0x10000, [])
REPORT = job.Reporter(lambda *_: None, lambda *_: None, lambda *_: None)


def test_job_success_is_verified(monkeypatch):
    fake = FakeBoard(monkeypatch)
    result = job.run(make_job(), FW, REPORT, threading.Event())
    assert result.ok and result.verified and result.serial == "TR-2607-12-246F28AABBCC", result
    assert fake.written[settings_image.TAG_SLOT] == b"\x02"


def test_job_asks_before_overwriting_another_profile(monkeypatch):
    fake = FakeBoard(monkeypatch, before=BOOT_LOG.replace("banner_qm30vt3", "witmotion_wtvb01"))
    result = job.run(make_job(), FW, REPORT, threading.Event())
    assert not result.ok and "witmotion_wtvb01" in result.needs_confirmation and fake.written is None
    result = job.run(make_job(confirmed_mismatch=True), FW, REPORT, threading.Event())
    assert result.ok and fake.written is not None


def test_job_asks_before_moving_a_board_to_another_slot(monkeypatch):
    FakeBoard(monkeypatch, before=BOOT_LOG.replace("slot 2 of 4", "slot 3 of 4"))
    assert "slot 3" in job.run(make_job(), FW, REPORT, threading.Event()).needs_confirmation


def test_job_warns_when_board_disagrees(monkeypatch):
    FakeBoard(monkeypatch, after=BOOT_LOG.replace("name 'Pump B'", "name 'Other'"))
    result = job.run(make_job(), FW, REPORT, threading.Event())
    assert result.ok and not result.verified and "Other" in result.warnings[0]
    FakeBoard(monkeypatch, after="[Unit] Unit settings rejected: settings checksum does not match.")
    result = job.run(make_job(), FW, REPORT, threading.Event())
    assert result.ok and not result.verified and "checksum" in " ".join(result.warnings)
    FakeBoard(monkeypatch, after="")
    assert job.run(make_job(), FW, REPORT, threading.Event()).status == "flashed (not confirmed)"


def test_job_retries_slow_connection_and_failed_write(monkeypatch):
    FakeBoard(monkeypatch, connect_fails=1, write_fails=1)
    assert job.run(make_job(), FW, REPORT, threading.Event()).ok


def test_job_reports_failure_and_cancel(monkeypatch):
    FakeBoard(monkeypatch, connect_fails=2)
    result = job.run(make_job(), FW, REPORT, threading.Event())
    assert not result.ok and result.status == "failed" and "flashing mode" in result.warnings[0]
    FakeBoard(monkeypatch)
    stop = threading.Event()
    stop.set()
    assert job.run(make_job(), FW, REPORT, stop).status == "stopped before writing"


def test_job_rejects_small_flash(monkeypatch):
    fake = FakeBoard(monkeypatch)
    monkeypatch.setattr(board, "identify", lambda *a, **k: board.ChipInfo("24:6f:28:aa:bb:cc", "TR", "ESP32", "2MB"))
    result = job.run(make_job(), FW, REPORT, threading.Event())
    assert not result.ok and "4 MB" in result.warnings[0] and fake.written is None


def test_real_esptool_output_is_captured():
    lines = board.run_esptool(["version"], lambda _line: None)
    assert any("4.8" in line for line in lines), lines


def test_real_esptool_failure_is_explained():
    with pytest.raises(board.BoardError) as error:
        board.run_esptool(["--chip", "esp32", "--port", "/dev/does-not-exist", "flash_id"], lambda _l: None)
    assert "not available" in str(error.value) or "in use" in str(error.value) or "Flashing failed" in str(error.value)


def test_job_board_unreadable_after_write_is_a_warning(monkeypatch):
    fake = FakeBoard(monkeypatch)
    calls = {"n": 0}

    def read_boot_log(port, seconds=8.0, until=None, cancel=None):
        if fake.written:
            raise board.BoardError("COM5 is in use by another program.")
        return board.parse_boot_log("")

    monkeypatch.setattr(board, "read_boot_log", read_boot_log)
    monkeypatch.setattr(job.time, "sleep", lambda _s: None)
    result = job.run(make_job(), FW, REPORT, threading.Event())
    assert result.ok and not result.verified and result.status == "flashed (not confirmed)"


# Boot logs of the real Athena-4 binary in Espressif's ESP32 emulator (the
# emulator has no factory MAC, so its serial is all zeros).
DATA = __import__("pathlib").Path(__file__).with_name("data")


def test_real_firmware_boot_logs():
    unit = board.parse_boot_log((DATA / "emulator-boot-unit.log").read_text())
    assert (unit.unit, unit.slot, unit.slot_count, unit.name, unit.profile) == \
        ("VS4-001", 2, 4, "Pump B drive end", "banner_qm30vt3")
    assert unit.serial == "TR-2607-12-000000000000" and not unit.unit_problem
    single = board.parse_boot_log((DATA / "emulator-boot-single.log").read_text())
    assert single.unit == "" and single.unit_problem.startswith("No unit settings")
    damaged = board.parse_boot_log((DATA / "emulator-boot-damaged.log").read_text())
    assert damaged.unit == "" and "checksum does not match" in damaged.unit_problem


def test_setup_ap_password_rules_and_storage(store):
    units.check_ap_password("")
    units.check_ap_password("12345678")
    for bad in ("1234567", "x" * 64, "caf\u00e9-latte"):
        with pytest.raises(units.UnitError, match="setup WiFi password"):
            units.check_ap_password(bad)
    store.save_unit("VS4-001", slots("witmotion_wtvb01"), ap_password="Plant#2026")
    assert store.read_ap_password("VS4-001") == "Plant#2026"
    assert store.read_unit("VS4-001")[1][1]["profile"] == "witmotion_wtvb01"
    with pytest.raises(units.UnitError):
        store.save_unit("VS4-001", slots("witmotion_wtvb01"), ap_password="short")


def test_job_writes_and_checks_setup_password(monkeypatch):
    fake = FakeBoard(monkeypatch, after=BOOT_LOG.replace("profile yes, network no.",
                                                         "profile yes, network no, setup password custom."))
    result = job.run(make_job(ap_password="Plant#2026"), FW, REPORT, threading.Event())
    assert result.verified and fake.written[settings_image.TAG_AP_PASSWORD] == b"Plant#2026"
    FakeBoard(monkeypatch, after=BOOT_LOG.replace("profile yes, network no.",
                                                  "profile yes, network no, setup password serial."))
    result = job.run(make_job(ap_password="Plant#2026"), FW, REPORT, threading.Event())
    assert result.ok and not result.verified and "serial setup WiFi password" in result.warnings[0]


def test_bundled_fonts_present_and_licensed():
    from vibscope_flasher import theme
    for name in theme.FONT_FILES:
        assert (theme.font_dir() / name).stat().st_size > 10000, name
    assert (theme.font_dir() / "OFL-IBM-Plex.txt").is_file()
    assert (theme.font_dir() / "OFL-JetBrains-Mono.txt").is_file()
