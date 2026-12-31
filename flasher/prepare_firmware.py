#!/usr/bin/env python3
"""Build Athena-4 and bundle it, with the sensor profiles, into the flasher.

    python flasher/prepare_firmware.py            # build with PlatformIO, then bundle
    python flasher/prepare_firmware.py --no-build # bundle the last build

Writes flasher/vibscope_flasher/resources/firmware/ (images + manifest.json),
resources/sensor_profiles/ and resources/vibscope.ico.
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

FLASHER = Path(__file__).resolve().parent
REPO = FLASHER.parent
RESOURCES = FLASHER / "vibscope_flasher" / "resources"
ENV = "athena-4"
# Same layout and flags as PlatformIO's upload for this environment.
FLASH = {"mode": "dio", "freq": "40m", "size": "4MB"}
SETTINGS_OFFSET = 0x3E0000
SETTINGS_SIZE = 0x10000


def run(command):
    print("+ " + " ".join(command))
    subprocess.run(command, cwd=REPO, check=True)


def find_boot_app0():
    for base in (Path.home() / ".platformio" / "packages",):
        candidate = base / "framework-arduinoespressif32" / "tools" / "partitions" / "boot_app0.bin"
        if candidate.is_file():
            return candidate
    raise SystemExit("boot_app0.bin not found: build the firmware with PlatformIO first.")


def git_build():
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True,
                             text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=REPO,
                               capture_output=True, text=True, check=True).stdout.strip()
        return sha + ("-modified" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "local"


def check_partition_table(partitions_bin):
    """The bundled table must have unitcfg where the flasher writes settings."""
    data = partitions_bin.read_bytes()
    for offset in range(0, len(data), 32):
        entry = data[offset:offset + 32]
        if entry[:2] != b"\xaa\x50":
            break
        name = entry[12:28].split(b"\0", 1)[0].decode("ascii", "replace")
        start = int.from_bytes(entry[4:8], "little")
        size = int.from_bytes(entry[8:12], "little")
        if name == "unitcfg":
            if (start, size, entry[2], entry[3]) != (SETTINGS_OFFSET, SETTINGS_SIZE, 0x01, 0x40):
                raise SystemExit(f"unitcfg partition is at 0x{start:X}+0x{size:X}, expected "
                                 f"0x{SETTINGS_OFFSET:X}+0x{SETTINGS_SIZE:X}.")
            return
    raise SystemExit("The built partition table has no unitcfg partition.")


def firmware_name():
    overlay = (REPO / "scripts" / "athena4_overlay.py").read_text(encoding="utf-8")
    for line in overlay.splitlines():
        if line.startswith("FIRMWARE_VERSION"):
            return line.split("=", 1)[1].strip().strip("'\"")
    return "Athena-4"


def make_icon(path):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        if "--require-icon" in sys.argv:
            raise SystemExit("Pillow is needed for the program icon: pip install pillow")
        print("Pillow not installed: no icon (optional).")
        return
    size = 256
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((8, 8, size - 8, size - 8), radius=52, fill=(32, 36, 42, 255))
    points = []
    import math
    for x in range(36, size - 35):
        t = (x - 36) / (size - 72)
        envelope = math.sin(math.pi * t)
        points.append((x, size / 2 - 70 * envelope * math.sin(2 * math.pi * 3.5 * t)))
    draw.line(points, fill=(76, 209, 130, 255), width=14, joint="curve")
    image.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-build", action="store_true", help="use the existing PlatformIO build")
    parser.add_argument("--require-icon", action="store_true", help="fail if the icon cannot be made")
    args = parser.parse_args()
    if not args.no_build:
        run(["pio", "run", "-e", ENV])
    build = REPO / ".pio" / "build" / ENV
    images = [(0x1000, build / "bootloader.bin"), (0x8000, build / "partitions.bin"),
              (0xE000, find_boot_app0()), (0x10000, build / "firmware.bin")]
    for _, path in images:
        if not path.is_file():
            raise SystemExit(f"{path} is missing: build the firmware first.")
    check_partition_table(build / "partitions.bin")

    target = RESOURCES / "firmware"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    entries = []
    for offset, source in images:
        copy = target / source.name
        shutil.copy2(source, copy)
        entries.append({"offset": f"0x{offset:X}", "file": copy.name,
                        "sha256": hashlib.sha256(copy.read_bytes()).hexdigest()})
    manifest = {"firmware": firmware_name(), "build": git_build(), "built": date.today().isoformat(),
                "env": ENV, "flash": FLASH, "images": entries,
                "settingsOffset": f"0x{SETTINGS_OFFSET:X}", "settingsSize": SETTINGS_SIZE, "settingsFormat": 1}
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    profiles = RESOURCES / "sensor_profiles"
    if profiles.exists():
        shutil.rmtree(profiles)
    profiles.mkdir(parents=True)
    for source in sorted((REPO / "sensor_profiles").glob("*.json")):
        if source.stem != "schema-v3":
            shutil.copy2(source, profiles / source.name)
    make_icon(RESOURCES / "vibscope.ico")
    size = (build / "firmware.bin").stat().st_size
    print(f"Bundled {manifest['firmware']} build {manifest['build']} ({size} bytes) and "
          f"{len(list(profiles.glob('*.json')))} sensor profiles into {RESOURCES.relative_to(REPO)}.")


if __name__ == "__main__":
    sys.exit(main())
