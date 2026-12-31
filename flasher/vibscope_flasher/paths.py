"""Where the flasher finds its bundled files and keeps the user's data."""

import json
import os
import sys
from pathlib import Path

APP_DIR_NAME = "VibScope Flasher"


def frozen():
    return bool(getattr(sys, "frozen", False))


def resource_dir():
    """Bundled firmware and sensor profiles (inside the .exe when frozen)."""
    if frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "vibscope_flasher" / "resources"
    return Path(__file__).resolve().parent / "resources"


def program_dir():
    """The folder that holds the .exe (or the flasher folder from source)."""
    if frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def repo_dir():
    """The firmware repository, when running from a source checkout."""
    if frozen():
        return None
    candidate = Path(__file__).resolve().parent.parent.parent
    return candidate if (candidate / "platformio.ini").is_file() else None


def config_dir():
    base = os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    path = Path(base) / APP_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def _writable(folder):
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def default_data_dir():
    """Portable by default: a "VibScope Flasher data" folder next to the .exe,
    so copying the folder carries the unit keys. From a source checkout, the
    repository's units/ folder is used, as before. Falls back to the user's
    profile when the program folder is read-only (for example Program Files)."""
    repo = repo_dir()
    if repo is not None:
        return repo
    portable = program_dir() / "VibScope Flasher data"
    if _writable(portable):
        return portable
    fallback = Path(os.environ.get("LOCALAPPDATA") or config_dir()) / APP_DIR_NAME
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


class Preferences:
    """Small settings file: last unit, port, chosen data folder."""

    def __init__(self):
        self.path = config_dir() / "settings.json"
        try:
            self.values = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(self.values, dict):
                self.values = {}
        except (OSError, ValueError):
            self.values = {}

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value
        try:
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.values, indent=2), encoding="utf-8")
            temp.replace(self.path)
        except OSError:
            pass  # preferences are a convenience only

    def data_dir(self):
        chosen = self.get("dataDir")
        if chosen and _writable(Path(chosen)):
            return Path(chosen)
        return default_data_dir()
