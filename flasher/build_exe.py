#!/usr/bin/env python3
"""Build the standalone Windows program "VibScope Flasher.exe" with PyInstaller.

Run on Windows, after prepare_firmware.py:
    pip install -r flasher/requirements-build.txt
    python flasher/build_exe.py
The result is flasher/dist/VibScope Flasher.exe: one file, no Python,
PlatformIO or internet needed on the machine that runs it.
"""

import subprocess
import sys
from pathlib import Path

FLASHER = Path(__file__).resolve().parent
RESOURCES = FLASHER / "vibscope_flasher" / "resources"


def main():
    if not (RESOURCES / "firmware" / "manifest.json").is_file():
        raise SystemExit("No bundled firmware: run flasher/prepare_firmware.py first.")
    separator = ";" if sys.platform == "win32" else ":"
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", "VibScope Flasher",
        "--add-data", f"{RESOURCES}{separator}vibscope_flasher/resources",
        "--add-data", f"{FLASHER / 'vibscope_flasher' / 'fonts'}{separator}vibscope_flasher/fonts",
        "--collect-all", "esptool",          # esptool's flasher stubs are data files
        "--hidden-import", "serial.tools.list_ports",
        "--exclude-module", "matplotlib", "--exclude-module", "numpy",
        "--distpath", str(FLASHER / "dist"), "--workpath", str(FLASHER / "build"),
        "--specpath", str(FLASHER / "build"),
    ]
    icon = RESOURCES / "vibscope.ico"
    if icon.is_file():
        command += ["--icon", str(icon)]
    command.append(str(FLASHER / "run_flasher.py"))
    print("+ " + " ".join(command))
    subprocess.run(command, cwd=FLASHER, check=True)
    print(f"Built {FLASHER / 'dist' / 'VibScope Flasher.exe'}")


if __name__ == "__main__":
    main()
