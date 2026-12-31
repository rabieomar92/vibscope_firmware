"""Drive the real window with a fake board (needs a display; skipped otherwise)."""

import os
import time

import pytest

tk = pytest.importorskip("tkinter")

from vibscope_flasher import board, gui, units  # noqa: E402

from test_core import BOOT_LOG, FakeBoard  # noqa: E402


@pytest.fixture
def app(tmp_path, monkeypatch):
    if not os.environ.get("DISPLAY") and os.name != "nt":
        pytest.skip("no display")
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(units.paths, "repo_dir", lambda: None)
    monkeypatch.setattr(gui.paths.Preferences, "data_dir", lambda self: tmp_path / "data")
    monkeypatch.setattr(board, "list_serial_ports", lambda: [("COM5", "Silicon Labs CP210x USB to UART Bridge")])
    answers = {"connect": [], "on_connect": lambda: None}

    class Connect:
        def __init__(self, parent, slot, name, position, total):
            answers["connect"].append(slot)
            answers["on_connect"]()  # the next board is plugged in
            self.answer = "flash"

    def unexpected(*args, **kwargs):
        raise AssertionError(f"unexpected question: {args}")

    monkeypatch.setattr(gui.messagebox, "askyesno", unexpected)
    monkeypatch.setattr(gui.messagebox, "askretrycancel", unexpected)

    class Summary:
        def __init__(self, *args):
            answers["summary"] = args[1]

    monkeypatch.setattr(gui, "ConnectDialog", Connect)
    monkeypatch.setattr(gui, "SummaryDialog", Summary)
    root = tk.Tk()
    root.geometry("1120x780")
    application = gui.FlasherApp(root)
    application.answers = answers
    yield application
    root.destroy()


def pump(app, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.root.update()
        if not app.busy():
            return
        time.sleep(0.01)
    raise AssertionError("flash run did not finish")


def test_window_flashes_a_whole_unit(app, monkeypatch, tmp_path):
    assert app.firmware is not None, app.firmware_problem
    fake = FakeBoard(monkeypatch, after=BOOT_LOG)
    written = []
    original = fake.write

    def write(port, fw, image, on_line, on_progress, baud=board.FAST_BAUD):
        original(port, fw, image, on_line, on_progress, baud)
        written.append(fake.written)
        slot = fake.written[2][0]
        name = fake.written[4].decode()
        fake.after = (f"[Identity] Firmware serial/device ID: TR-2607-12-246F28AABBCC\n"
                      f"[Unit] Settings: unit VS4-001 slot {slot} of 2, name '{name}', profile yes, network yes.\n"
                      f"[Profile] Loaded 'witmotion_wtvb01' from the unit file.\n")

    fake.write = write
    monkeypatch.setattr(board, "write", write)

    def fresh_board():
        fake.written = None  # a blank board: nothing to compare before flashing

    app.answers["on_connect"] = fresh_board
    app.unit.set("VS4-001")
    app.slot_count.set(2)
    app.on_slot_count()
    for row in app.visible_rows():
        row.profile.set("witmotion_wtvb01")
    app.rows[1].name.set("Pump B drive end")
    app.net_enabled.set(True)
    app._update_network_state()
    app.net["ssid"].set("Plant WiFi")
    app.net["password"].set("supersecret")
    app.net["broker"].set("192.168.1.20")
    app.ap_password.set("Plant#2026")
    app.flash_all()
    pump(app)
    assert app.answers["connect"] == [1, 2]
    assert all(image[8] == b"Plant#2026" for image in written)
    assert app.store.read_ap_password("VS4-001") == "Plant#2026"
    assert [row.status.get() for row in app.visible_rows()] == ["flashed and checked"] * 2
    assert app.rows[0].serial.get() == "TR-2607-12-246F28AABBCC"
    assert len(written) == 2 and written[1][4] == b"Pump B drive end" and 7 in written[0]
    store = app.store
    assert store.read_unit("VS4-001")[1][2]["name"] == "Pump B drive end"
    assert store.read_network("VS4-001")["ssid"] == "Plant WiFi"
    assert len(store.last_flashes("VS4-001")) == 2 and store.read_key("VS4-001") is not None
    # Editing is unlocked again.
    assert str(app.flash_all_button.cget("state")) == "normal"


def test_window_rejects_bad_input_before_touching_a_board(app, monkeypatch):
    fake = FakeBoard(monkeypatch)
    errors = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda title, text, **k: errors.append(text))
    app.unit.set("bad name!")
    app.flash_all()
    assert errors and "Unit names" in errors[-1] and not app.busy() and fake.written is None
    app.unit.set("VS4-002")
    app.net_enabled.set(True)
    app.net["ssid"].set("x")
    app.net["password"].set("short")
    app.net["broker"].set("b")
    app.flash_all()
    assert "8-63" in errors[-1] and fake.written is None


def test_window_new_unit_names_follow(app):
    app.new_unit()
    app.unit.set("LINE-7")
    assert app.rows[0].name.get() == "LINE-7-CH1"
    app.rows[1].name.set("Custom")
    app.unit.set("LINE-8")
    assert app.rows[0].name.get() == "LINE-8-CH1" and app.rows[1].name.get() == "Custom"


def test_window_failure_dialog_retry_then_skip(app, monkeypatch):
    FakeBoard(monkeypatch, connect_fails=4)
    choices = iter(["retry", "skip"])
    monkeypatch.setattr(gui, "FailureDialog", lambda *a: type("D", (), {"answer": next(choices)})())
    app.unit.set("VS4-003")
    app.slot_count.set(1)
    app.on_slot_count()
    app.rows[0].profile.set("witmotion_wtvb01")
    app.flash_all()
    pump(app)
    assert app.rows[0].status.get() == "failed" and app.answers["connect"] == [1]


def test_window_confirm_overwrite_does_not_ask_to_reconnect(app, monkeypatch):
    other = BOOT_LOG.replace("banner_qm30vt3", "banner_qm30vt3").replace("VS4-001", "VS4-009")
    fake = FakeBoard(monkeypatch, before=other, after=BOOT_LOG.replace("slot 2 of 4", "slot 1 of 1")
                     .replace("Pump B", "VS4-004-CH1").replace("VS4-001", "VS4-004")
                     .replace("banner_qm30vt3", "witmotion_wtvb01"))
    questions = []
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: questions.append(a[1]) or True)
    app.unit.set("VS4-004")
    app.slot_count.set(1)
    app.on_slot_count()
    app.rows[0].profile.set("witmotion_wtvb01")
    app.flash_all()
    pump(app)
    assert len(questions) == 1 and "VS4-009" in questions[0]
    assert app.answers["connect"] == [1]  # asked to connect once, not again after the answer
    assert fake.written is not None and app.rows[0].status.get() == "flashed and checked"



def test_window_rejects_short_setup_password(app, monkeypatch):
    fake = FakeBoard(monkeypatch)
    errors = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda title, text, **k: errors.append(text))
    app.unit.set("VS4-005")
    app.slot_count.set(1)
    app.on_slot_count()
    app.rows[0].profile.set("witmotion_wtvb01")
    app.ap_password.set("short")
    app.flash_all()
    assert errors and "setup WiFi password" in errors[-1] and fake.written is None and not app.busy()
