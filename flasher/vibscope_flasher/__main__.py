"""Start the VibScope Unit Flasher window.

    VibScope Flasher.exe                       open the window
    VibScope Flasher.exe --self-test FILE      check the bundle, write a JSON report to FILE
"""

import json
import os
import sys


def _ensure_streams():
    # A windowed .exe has no console: print() would fail. Send stray output
    # to a file instead of crashing.
    if sys.stdout is None or sys.stderr is None:
        from . import paths
        stream = open(os.path.join(paths.config_dir(), "console.log"), "a", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream


def self_test(report_path):
    """Prove the bundle is complete: firmware, esptool, profiles, Tk."""
    from . import APP_VERSION, board, firmware, paths, units

    report = {"app": APP_VERSION, "frozen": paths.frozen(), "checks": {}}
    ok = True

    def check(name, function):
        nonlocal ok
        try:
            report["checks"][name] = {"ok": True, "detail": function()}
        except Exception as error:  # report every failure, then fail
            ok = False
            report["checks"][name] = {"ok": False, "detail": f"{type(error).__name__}: {error}"}

    check("firmware", lambda: firmware.load().label)
    check("esptool", lambda: [line for line in board.run_esptool(["version"], lambda _l: None)][-1])
    check("profiles", lambda: units.Store(paths.config_dir()).list_profiles())
    check("ports", lambda: len(board.list_serial_ports()))

    def tk_check():
        import tkinter
        root = tkinter.Tk()
        root.withdraw()
        version = root.tk.call("info", "patchlevel")
        root.destroy()
        return version

    check("tk", tk_check)
    if not report["checks"]["profiles"]["ok"] or not report["checks"]["profiles"]["detail"]:
        ok = False
    report["ok"] = ok
    with open(report_path, "w", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    return 0 if ok else 1


def main():
    _ensure_streams()
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        sys.exit(self_test(sys.argv[2]))
    from .gui import main as run_window
    run_window()


if __name__ == "__main__":
    main()
