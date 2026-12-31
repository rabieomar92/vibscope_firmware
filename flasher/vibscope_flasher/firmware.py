"""The firmware the flasher writes: bundled images plus a manifest."""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from . import paths


class FirmwareError(Exception):
    pass


@dataclass
class Firmware:
    name: str
    build: str
    built: str
    flash_mode: str
    flash_freq: str
    flash_size: str
    settings_offset: int
    settings_size: int
    images: list = field(default_factory=list)  # [(offset, Path)]

    @property
    def label(self):
        return f"{self.name} ({self.build})" if self.build else self.name


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(folder=None):
    """Load and verify resources/firmware/manifest.json and its images."""
    folder = Path(folder) if folder else paths.resource_dir() / "firmware"
    manifest_path = folder / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FirmwareError("No firmware is bundled with this flasher. Run "
                            "flasher/prepare_firmware.py, or download a released .exe.") from None
    except (OSError, ValueError) as error:
        raise FirmwareError(f"The firmware manifest cannot be read: {error}") from None
    try:
        images = []
        for entry in manifest["images"]:
            path = folder / entry["file"]
            if not path.is_file():
                raise FirmwareError(f"Firmware file {entry['file']} is missing.")
            if _sha256(path) != entry["sha256"]:
                raise FirmwareError(f"Firmware file {entry['file']} is damaged (checksum mismatch).")
            images.append((int(str(entry["offset"]), 16), path))
        flash = manifest["flash"]
        firmware = Firmware(
            name=str(manifest["firmware"]), build=str(manifest.get("build", "")),
            built=str(manifest.get("built", "")), flash_mode=str(flash["mode"]),
            flash_freq=str(flash["freq"]), flash_size=str(flash["size"]),
            settings_offset=int(str(manifest["settingsOffset"]), 16),
            settings_size=int(manifest["settingsSize"]), images=images)
    except (KeyError, TypeError, ValueError) as error:
        raise FirmwareError(f"The firmware manifest is incomplete: {error}") from None
    if int(manifest.get("settingsFormat", 0)) != 1:
        raise FirmwareError("This firmware expects a newer settings format; update the flasher.")
    ends = sorted((offset, offset + path.stat().st_size) for offset, path in images)
    for (_, end), (start, _) in zip(ends, ends[1:]):
        if end > start:
            raise FirmwareError("Firmware images overlap; the bundle is broken.")
    if any(end > firmware.settings_offset and start < firmware.settings_offset + firmware.settings_size
           for start, end in ends):
        raise FirmwareError("Firmware overlaps the settings partition; the bundle is broken.")
    return firmware
