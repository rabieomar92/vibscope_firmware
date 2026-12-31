"""The flasher's settings image must parse identically in the firmware."""

import shutil
import struct
import subprocess
import zlib
from pathlib import Path

import pytest

from vibscope_flasher import settings_image as si

REPO = Path(__file__).resolve().parents[2]
KEY = bytes(range(32))
PROFILE = '{"schemaVersion":3,"profileKey":"witmotion_wtvb01","note":"\u00b5 sensor"}'
NETWORK = {"ssid": "Plant WiFi", "password": 'p@ss "word" \\ 9', "enterpriseUser": "",
           "broker": "192.168.1.20", "port": 1883, "mqttUser": "vib", "mqttPassword": "secret pass"}


@pytest.fixture(scope="module")
def driver(tmp_path_factory):
    compiler = shutil.which("g++")
    if not compiler:
        pytest.skip("g++ is not installed")
    out = tmp_path_factory.mktemp("driver") / "parse"
    subprocess.run([compiler, "-std=c++11", "-Wall", "-Wextra", "-Werror", "-I", str(REPO / "include"),
                    str(Path(__file__).with_name("settings_parse_driver.cpp")), "-o", str(out)], check=True)
    return out


def parse_with_firmware(driver, tmp_path, image):
    path = tmp_path / "image.bin"
    path.write_bytes(image)
    text = subprocess.run([str(driver), str(path)], capture_output=True, check=True).stdout.decode("utf-8")
    if text.startswith("ERROR "):
        return {"error": text[6:].strip()}
    return dict(line.split("=", 1) for line in text.splitlines())


def test_full_image_round_trip(driver, tmp_path):
    image = si.build("VS4-001", 3, 4, "Pump A drive end", KEY, PROFILE, NETWORK, network_revision=7)
    fields = parse_with_firmware(driver, tmp_path, image)
    assert fields["unit"] == "VS4-001" and fields["slot"] == "3" and fields["count"] == "4"
    assert fields["name"] == "Pump A drive end"
    assert fields["key0"] == "00" and fields["key31"] == "1f"
    assert fields["profile"] == PROFILE
    assert fields["ssid"] == "Plant WiFi" and fields["password"] == NETWORK["password"]
    assert fields["broker"] == "192.168.1.20" and fields["port"] == "1883"
    assert fields["mqttUser"] == "vib" and fields["mqttPassword"] == "secret pass"
    assert fields["revision"] == "7"


def test_default_name_and_no_network(driver, tmp_path):
    fields = parse_with_firmware(driver, tmp_path, si.build("VS2-010", 2, 2, "", KEY))
    assert fields["name"] == "VS2-010-CH2"
    assert "ssid" not in fields and "profile" not in fields


def test_enterprise_network(driver, tmp_path):
    network = dict(NETWORK, enterpriseUser="DOMAIN\\rabie", password="x")
    fields = parse_with_firmware(driver, tmp_path, si.build("U1", 1, 1, "U1-CH1", KEY, None, network))
    assert fields["enterprise"] == "DOMAIN\\rabie" and fields["password"] == "x"


def test_firmware_rejects_damaged_images(driver, tmp_path):
    good = bytearray(si.build("VS4-001", 1, 4, "A", KEY, PROFILE))
    flipped = bytearray(good)
    flipped[-1] ^= 0x01
    assert parse_with_firmware(driver, tmp_path, bytes(flipped)) == {"error": "settings checksum does not match"}
    assert parse_with_firmware(driver, tmp_path, bytes(good[:-5]))["error"] == "settings image is truncated"
    assert parse_with_firmware(driver, tmp_path, b"\xff" * 64)["error"] == "no unit settings"
    assert parse_with_firmware(driver, tmp_path, b"")["error"] == "no unit settings"


def _image(records):
    payload = b"".join(struct.pack("<BH", tag, len(value)) + value for tag, value in records)
    return si.HEADER.pack(si.MAGIC, si.FORMAT, 0, len(payload), zlib.crc32(payload)) + payload


def test_firmware_checks_record_contents(driver, tmp_path):
    base = [(1, b"VS4-001"), (2, b"\x02"), (3, b"\x04"), (5, KEY)]
    assert parse_with_firmware(driver, tmp_path, _image(base))["slot"] == "2"
    # Unknown records from a newer flasher are skipped.
    assert parse_with_firmware(driver, tmp_path, _image(base + [(99, b"future")]))["unit"] == "VS4-001"
    cases = {
        "slot number is out of range": [(1, b"VS4-001"), (2, b"\x05"), (3, b"\x04"), (5, KEY)],
        "settings miss the unit, slot, slot count or key": base[:3],
        "unit key has the wrong size": base[:3] + [(5, KEY[:31])],
        "slot name is not valid": base + [(4, b'bad"name')],
        "network settings are not valid": base + [(7, b"\x00" * 10)],
    }
    for expected, records in cases.items():
        assert parse_with_firmware(driver, tmp_path, _image(records))["error"] == expected, expected


def test_python_validation():
    with pytest.raises(si.SettingsError):
        si.build("VS4-001", 5, 4, "", KEY)
    with pytest.raises(si.SettingsError):
        si.build("VS4-001", 1, 4, " padded", KEY)
    with pytest.raises(si.SettingsError):
        si.build("VS4-001", 1, 4, "", KEY[:16])
    with pytest.raises(si.SettingsError):
        si.build("VS4-001", 1, 1, "", KEY, "x" * 70000)
    records = si.parse(si.build("VS4-001", 1, 1, "N", KEY, PROFILE))
    assert records[si.TAG_PROFILE].decode("utf-8") == PROFILE


def test_crc_matches_zlib():
    # Firmware unit_settings.h crc32 is checked against zlib via the round trip;
    # this pins the standard check value as well.
    assert zlib.crc32(b"123456789") == 0xCBF43926


def test_setup_ap_password(driver, tmp_path):
    image = si.build("VS4-001", 1, 4, "A", KEY, PROFILE, None, 1, ap_password="Vib Scope#2026")
    assert parse_with_firmware(driver, tmp_path, image)["apPassword"] == "Vib Scope#2026"
    assert "apPassword" not in parse_with_firmware(driver, tmp_path, si.build("VS4-001", 1, 4, "A", KEY))
    base = [(1, b"VS4-001"), (2, b"\x01"), (3, b"\x01"), (5, KEY)]
    for bad in (b"short", b"x" * 64, b"caf\xc3\xa9 latte"):
        assert parse_with_firmware(driver, tmp_path, _image(base + [(8, bad)]))["error"] == \
            "setup AP password is not valid"
    for bad in ("short", "x" * 64, "caf\u00e9 latte"):
        with pytest.raises(si.SettingsError):
            si.build("VS4-001", 1, 1, "", KEY, ap_password=bad)
