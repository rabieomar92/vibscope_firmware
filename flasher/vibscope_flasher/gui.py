"""The VibScope Unit Flasher window (Tkinter, no extra packages).

Threading rule: only the Tk main thread touches widgets. A flash runs on one
worker thread at a time and reports through a queue that the main thread
drains every 50 ms. Settings are checked and saved before any board is
touched; editing is locked while a board is being flashed.
"""

import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, APP_VERSION, board, firmware as firmware_mod, job as job_mod, paths, theme, units

MAX_SLOTS = units.MAX_SLOTS
POLL_MS = 50

STATUS_STYLES = {
    "idle": "Idle.Status.TLabel",
    "busy": "Busy.Status.TLabel",
    "ok": "Ok.Status.TLabel",
    "warn": "Warn.Status.TLabel",
    "fail": "Fail.Status.TLabel",
}


# --- small widgets ----------------------------------------------------------------

class SecretEntry(ttk.Frame):
    """A password entry with a Show toggle."""

    def __init__(self, parent, variable, width=24):
        super().__init__(parent)
        self.entry = ttk.Entry(self, textvariable=variable, show="\u2022", width=width)
        self.entry.grid(row=0, column=0, sticky="ew")
        self.shown = tk.BooleanVar(value=False)
        self.toggle = ttk.Checkbutton(self, text="Show", variable=self.shown, command=self._update,
                                      style="Small.TCheckbutton")
        self.toggle.grid(row=0, column=1, padx=(8, 0))
        self.columnconfigure(0, weight=1)

    def _update(self):
        self.entry.configure(show="" if self.shown.get() else "\u2022")

    def set_state(self, enabled):
        state = "normal" if enabled else "disabled"
        self.entry.configure(state=state)
        self.toggle.configure(state=state)


class ScrollArea(ttk.Frame):
    """A vertically scrolling area: the page scrolls when the window is shorter
    than its content (small laptop screens), and fills the width otherwise."""

    def __init__(self, parent):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, background=theme.WHITE, highlightthickness=0, borderwidth=0)
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas)
        self.window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.bar.grid(row=0, column=1, sticky="ns")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.inner.bind("<Configure>", lambda _e: self._layout())
        self.canvas.bind("<Configure>", lambda _e: self._layout())
        self.bind_all("<MouseWheel>", self._wheel, add="+")
        self.bind_all("<Button-4>", lambda e: self._wheel(e, -1), add="+")
        self.bind_all("<Button-5>", lambda e: self._wheel(e, 1), add="+")

    def _layout(self):
        width = self.canvas.winfo_width()
        needed = self.inner.winfo_reqheight()
        height = max(needed, self.canvas.winfo_height())
        self.canvas.itemconfigure(self.window, width=width, height=height)
        self.canvas.configure(scrollregion=(0, 0, width, needed))
        if needed <= self.canvas.winfo_height():
            self.bar.grid_remove()
            self.canvas.yview_moveto(0)
        else:
            self.bar.grid()

    def _wheel(self, event, direction=None):
        widget = event.widget
        if not isinstance(widget, tk.Misc) or isinstance(widget, (tk.Text, tk.Listbox)):
            return  # the log and drop-down lists scroll themselves
        if not str(widget).startswith(str(self.canvas)):
            return
        if self.inner.winfo_reqheight() <= self.canvas.winfo_height():
            return
        if direction is None:
            direction = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(direction * 2, "units")


def rule(parent, **grid):
    line = ttk.Frame(parent, height=1, style="Rule.TFrame")
    line.grid(sticky="ew", **grid)
    return line


def section(parent, number, title, note=""):
    """A section heading in the vibscope.tech style: blue number, navy title, rule."""
    head = ttk.Frame(parent)
    head.columnconfigure(2, weight=1)
    ttk.Label(head, text=number, style="Kicker.TLabel").grid(row=0, column=0, sticky="sw", padx=(0, 8))
    ttk.Label(head, text=title, style="H2.TLabel").grid(row=0, column=1, sticky="sw")
    if note:
        ttk.Label(head, text=note, style="Muted.TLabel").grid(row=0, column=2, sticky="se", padx=(12, 0))
    rule(head, row=1, column=0, columnspan=3, pady=(4, 10))
    return head


class SlotRow:
    def __init__(self, app, parent, slot, row):
        self.slot = slot
        self.name = tk.StringVar()
        self.profile = tk.StringVar()
        self.status = tk.StringVar(value="")
        self.serial = tk.StringVar(value="")
        self.number = ttk.Label(parent, text=f"CH{slot}", width=4, anchor="w", style="Slot.TLabel")
        self.name_entry = ttk.Entry(parent, textvariable=self.name, width=22)
        self.profile_box = ttk.Combobox(parent, textvariable=self.profile, state="readonly", width=24)
        self.status_label = ttk.Label(parent, textvariable=self.status, width=22, style=STATUS_STYLES["idle"])
        self.serial_entry = ttk.Entry(parent, textvariable=self.serial, width=24, state="readonly",
                                      font=app.fonts.mono)
        self.button = ttk.Button(parent, text="FLASH", style="Small.TButton",
                                 command=lambda: app.flash_slots([slot]))
        pad = dict(padx=(0, 10), pady=3)
        self.number.grid(row=row, column=0, sticky="w", **pad)
        self.name_entry.grid(row=row, column=1, sticky="ew", **pad)
        self.profile_box.grid(row=row, column=2, sticky="ew", **pad)
        self.status_label.grid(row=row, column=3, sticky="w", **pad)
        self.serial_entry.grid(row=row, column=4, sticky="ew", **pad)
        self.button.grid(row=row, column=5, sticky="e", pady=3)
        self.widgets = (self.number, self.name_entry, self.profile_box, self.status_label,
                        self.serial_entry, self.button)

    def show(self, visible):
        for widget in self.widgets:
            if visible:
                widget.grid()
            else:
                widget.grid_remove()

    def set_status(self, text, kind="idle"):
        self.status.set(text)
        self.status_label.configure(style=STATUS_STYLES[kind])

    def set_editable(self, enabled, can_flash):
        self.name_entry.configure(state="normal" if enabled else "disabled")
        self.profile_box.configure(state="readonly" if enabled else "disabled")
        self.button.configure(state="normal" if enabled and can_flash else "disabled")


# --- the application ----------------------------------------------------------------

class FlasherApp:
    def __init__(self, root):
        self.root = root
        self.prefs = paths.Preferences()
        self.store = units.Store(self.prefs.data_dir())
        self.events = queue.Queue()
        self.cancel = threading.Event()
        self.worker = None
        self.run_state = None  # dict while a flash run is in progress
        self.loaded_unit = None
        self.firmware = None
        self.firmware_problem = ""
        self.log_file = None

        self.fonts = theme.apply(root)
        self.mono = self.fonts.mono
        self._build()
        self._load_firmware()
        self._open_log_file()
        self.refresh_units()
        self.refresh_ports()
        last = self.prefs.get("lastUnit")
        if last and last in self.store.list_units():
            self.unit.set(last)
            self.load_unit()
        else:
            self.new_unit()
        self.set_busy(False)
        self.root.after(POLL_MS, self._poll_events)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    # --- layout ------------------------------------------------------------------

    def _build(self):
        root = self.root
        root.title(f"{APP_NAME} {APP_VERSION}")
        root.minsize(1040, 560)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(3, weight=1)
        pad_x = 28

        # Header bar: logo left, data folder right (as the site's top bar)
        header = ttk.Frame(root, padding=(pad_x, 12, pad_x, 12))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(2, weight=1)
        ttk.Label(header, text="VibScope", style="Logo.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(header, text="UNIT FLASHER", style="Product.TLabel").grid(row=0, column=1, sticky="w",
                                                                         padx=(14, 0), pady=(4, 0))
        folder = ttk.Frame(header)
        folder.grid(row=0, column=2, sticky="e")
        ttk.Label(folder, text="Data folder", style="Muted.TLabel").grid(row=0, column=0, padx=(0, 6))
        self.data_label = ttk.Label(folder, text="", style="Muted.TLabel")
        self.data_label.grid(row=0, column=1, padx=(0, 6))
        ttk.Button(folder, text="Open", style="Link.TButton", width=5,
                   command=self.open_data_folder).grid(row=0, column=2)
        ttk.Button(folder, text="Change\u2026", style="Link.TButton", width=8,
                   command=self.change_data_folder).grid(row=0, column=3)

        # Navy band: what this does, and the facts that matter right now
        band = ttk.Frame(root, style="Navy.TFrame", padding=(pad_x, 18, pad_x, 16))
        band.grid(row=1, column=0, sticky="ew")
        band.columnconfigure(0, weight=1)
        ttk.Label(band, text="HOW TO FLASH A UNIT", style="NavyKicker.TLabel").grid(row=0, column=0, sticky="w")
        steps = ttk.Frame(band, style="Navy.TFrame")
        steps.grid(row=1, column=0, sticky="w", pady=(6, 0))
        for index, text in enumerate((
                "Type a unit name. Give each board a name and its sensor profile.",
                "Optional: enter the site WiFi and MQTT, so the boards connect by themselves.",
                "Plug board CH1 into USB and press FLASH ALL BOARDS. The window tells you when to move the cable.")):
            ttk.Label(steps, text=str(index + 1), style="StepNumber.TLabel").grid(row=index, column=0, sticky="nw",
                                                                                 padx=(0, 10), pady=1)
            ttk.Label(steps, text=text, style="NavyText.TLabel").grid(row=index, column=1, sticky="w", pady=1)
        stats = ttk.Frame(band, style="Navy.TFrame")
        stats.grid(row=0, column=1, rowspan=2, sticky="se", padx=(24, 0))
        self.stat_values = {}
        for column, (key, label) in enumerate((("firmware", "firmware"), ("boards", "boards in this unit"),
                                               ("port", "USB port"), ("network", "WiFi and MQTT"))):
            cell = ttk.Frame(stats, style="Navy.TFrame")
            cell.grid(row=0, column=column, sticky="w", padx=(28 if column else 0, 0))
            value = ttk.Label(cell, text="\u2013", style="StatValue.TLabel")
            value.grid(row=0, column=0, sticky="w")
            ttk.Label(cell, text=label, style="StatLabel.TLabel").grid(row=1, column=0, sticky="w")
            self.stat_values[key] = value

        self.banner = ttk.Label(root, text="", style="Banner.TLabel", wraplength=980)
        self.banner.grid(row=2, column=0, sticky="ew", padx=pad_x, pady=(12, 0))
        self.banner.grid_remove()

        scroll_area = ScrollArea(root)
        scroll_area.grid(row=3, column=0, sticky="nsew")
        body = scroll_area.inner
        body.configure(padding=(pad_x, 16, pad_x, 18))
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)

        # 01 Unit and boards
        unit_box = ttk.Frame(body)
        unit_box.grid(row=0, column=0, sticky="ew")
        unit_box.columnconfigure(0, weight=1)
        section(unit_box, "01", "Unit and boards").grid(row=0, column=0, sticky="ew")
        top = ttk.Frame(unit_box)
        top.grid(row=1, column=0, sticky="ew")
        self.unit = tk.StringVar()
        self.customer = tk.StringVar()
        self.slot_count = tk.IntVar(value=4)
        ttk.Label(top, text="Unit").grid(row=0, column=0, sticky="w")
        self.unit_box = ttk.Combobox(top, textvariable=self.unit, width=18)
        self.unit_box.grid(row=0, column=1, sticky="w", padx=(8, 6))
        self.unit_box.bind("<<ComboboxSelected>>", lambda _e: self.load_unit())
        self.unit_box.bind("<Return>", lambda _e: self.load_unit())
        self.new_button = ttk.Button(top, text="NEW UNIT", style="Small.TButton", command=self.new_unit)
        self.new_button.grid(row=0, column=2)
        ttk.Label(top, text="Customer").grid(row=0, column=3, sticky="w", padx=(24, 0))
        self.customer_entry = ttk.Entry(top, textvariable=self.customer, width=24)
        self.customer_entry.grid(row=0, column=4, sticky="w", padx=(8, 0))
        ttk.Label(top, text="Boards").grid(row=0, column=5, sticky="w", padx=(24, 0))
        self.count_box = ttk.Spinbox(top, from_=1, to=MAX_SLOTS, textvariable=self.slot_count, width=4,
                                     state="readonly", command=self.on_slot_count)
        self.count_box.grid(row=0, column=6, sticky="w", padx=(8, 0))
        top.columnconfigure(7, weight=1)
        self.save_button = ttk.Button(top, text="SAVE", style="Small.TButton", command=self.save_clicked)
        self.save_button.grid(row=0, column=8, sticky="e")
        self.ap_password = tk.StringVar()
        password_row = ttk.Frame(unit_box)
        password_row.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        ttk.Label(password_row, text="Setup WiFi password").grid(row=0, column=0, sticky="w")
        self.ap_password_entry = SecretEntry(password_row, self.ap_password, width=24)
        self.ap_password_entry.grid(row=0, column=1, sticky="w", padx=(8, 14))
        ttk.Label(password_row, text="The same for every board, 8-63 characters. Empty: each board's serial "
                                     "(last 12 characters).", style="Muted.TLabel").grid(row=0, column=2, sticky="w")

        table = ttk.Frame(unit_box)
        table.grid(row=3, column=0, sticky="ew", pady=(14, 0))
        for column, weight in ((1, 3), (2, 3), (3, 2), (4, 2)):
            table.columnconfigure(column, weight=weight)
        head = ttk.Frame(table, style="Pale.TFrame")
        head.grid(row=0, column=0, columnspan=6, sticky="nsew")
        for column, text in enumerate(("SLOT", "NAME  (SETUP WIFI AND DASHBOARD)", "SENSOR PROFILE",
                                       "STATUS", "SERIAL NUMBER", "")):
            ttk.Label(table, text=text, style="Head.TLabel").grid(row=0, column=column, sticky="w",
                                                                 padx=(8 if column == 0 else 0, 10), pady=6)
        self.rows = [SlotRow(self, table, slot, slot) for slot in range(1, MAX_SLOTS + 1)]
        self._previous_unit = ""
        self.unit.trace_add("write", lambda *_a: self._unit_renamed())

        # 02 WiFi and MQTT | 03 Flash
        middle = ttk.Frame(body)
        middle.grid(row=1, column=0, sticky="ew", pady=(22, 0))
        middle.columnconfigure(0, weight=1, uniform="half")
        middle.columnconfigure(1, weight=1, uniform="half")
        self._build_network(middle)
        self._build_flash(middle)

        # Log
        log_box = ttk.Frame(body)
        log_box.grid(row=2, column=0, sticky="nsew", pady=(18, 0))
        log_box.columnconfigure(0, weight=1)
        log_box.rowconfigure(1, weight=1)
        log_head = ttk.Frame(log_box)
        log_head.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        log_head.columnconfigure(0, weight=1)
        ttk.Label(log_head, text="LOG", style="Product.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Button(log_head, text="Copy", style="Link.TButton", width=5,
                   command=self.copy_log).grid(row=0, column=1)
        ttk.Button(log_head, text="Clear", style="Link.TButton", width=5,
                   command=self.clear_log).grid(row=0, column=2)
        self.log_text = tk.Text(log_box, height=7, wrap="word", font=self.fonts.mono, state="disabled",
                                relief="flat", borderwidth=0, background=theme.PALE, foreground=theme.INK,
                                padx=12, pady=8, highlightthickness=0, insertbackground=theme.INK,
                                selectbackground=theme.BLUE, selectforeground=theme.WHITE)
        scroll = ttk.Scrollbar(log_box, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.grid(row=1, column=0, sticky="nsew")
        scroll.grid(row=1, column=1, sticky="ns")
        self.log_text.tag_configure("error", foreground=theme.FAIL)
        self.log_text.tag_configure("ok", foreground=theme.OK)
        self.log_text.tag_configure("dim", foreground=theme.MUTED)

    def _build_network(self, parent):
        box = ttk.Frame(parent)
        box.grid(row=0, column=0, sticky="nsew", padx=(0, 18))
        box.columnconfigure(1, weight=1)
        section(box, "02", "WiFi and MQTT", "optional").grid(row=0, column=0, columnspan=2, sticky="ew")
        self.net_enabled = tk.BooleanVar(value=False)
        self.net = {field: tk.StringVar() for field in units.NETWORK_FIELDS}
        self.net["port"].set("1883")
        self.net_check = ttk.Checkbutton(box, text="Give every board these settings now (no phone setup)",
                                         variable=self.net_enabled, command=self._update_network_state)
        self.net_check.grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.net_widgets = []

        def add(row, label, widget):
            ttk.Label(box, text=label).grid(row=row, column=0, sticky="w", pady=2)
            widget.grid(row=row, column=1, sticky="ew", pady=2, padx=(12, 0))
            self.net_widgets.append(widget)

        add(2, "WiFi name", ttk.Entry(box, textvariable=self.net["ssid"]))
        add(3, "WiFi password", SecretEntry(box, self.net["password"]))
        add(4, "Enterprise user", ttk.Entry(box, textvariable=self.net["enterpriseUser"]))
        broker = ttk.Frame(box)
        broker.columnconfigure(0, weight=1)
        ttk.Entry(broker, textvariable=self.net["broker"]).grid(row=0, column=0, sticky="ew")
        ttk.Label(broker, text="Port").grid(row=0, column=1, padx=(10, 6))
        ttk.Entry(broker, textvariable=self.net["port"], width=7).grid(row=0, column=2)
        add(5, "MQTT broker", broker)
        add(6, "MQTT user", ttk.Entry(box, textvariable=self.net["mqttUser"]))
        add(7, "MQTT password", SecretEntry(box, self.net["mqttPassword"]))
        ttk.Label(box, text="Leave Enterprise user empty for a normal home or office WiFi.",
                  style="Muted.TLabel").grid(row=8, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.net_enabled.trace_add("write", lambda *_a: self._update_stats())

    def _build_flash(self, parent):
        box = ttk.Frame(parent)
        box.grid(row=0, column=1, sticky="nsew", padx=(18, 0))
        box.columnconfigure(1, weight=1)
        section(box, "03", "Flash").grid(row=0, column=0, columnspan=3, sticky="ew")
        self.port = tk.StringVar()
        ttk.Label(box, text="USB port").grid(row=1, column=0, sticky="w")
        self.port_box = ttk.Combobox(box, textvariable=self.port, state="readonly")
        self.port_box.grid(row=1, column=1, sticky="ew", padx=(12, 8))
        self.port_box.bind("<<ComboboxSelected>>", lambda _e: self._update_stats())
        self.refresh_button = ttk.Button(box, text="REFRESH", style="Small.TButton", command=self.refresh_ports)
        self.refresh_button.grid(row=1, column=2)
        self.port_hint = ttk.Label(box, text="", style="Muted.TLabel")
        self.port_hint.grid(row=2, column=1, columnspan=2, sticky="w", padx=(12, 0), pady=(2, 0))

        self.check_current = tk.BooleanVar(value=bool(self.prefs.get("checkCurrent", True)))
        self.auto_port = tk.BooleanVar(value=bool(self.prefs.get("autoPort", True)))
        ttk.Checkbutton(box, text="Check what each board runs before overwriting it",
                        variable=self.check_current).grid(row=3, column=0, columnspan=3, sticky="w", pady=(10, 2))
        ttk.Checkbutton(box, text="Follow the board if its USB port changes",
                        variable=self.auto_port).grid(row=4, column=0, columnspan=3, sticky="w")

        buttons = ttk.Frame(box)
        buttons.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(14, 0))
        buttons.columnconfigure(0, weight=1)
        self.flash_all_button = ttk.Button(buttons, text="FLASH ALL BOARDS", style="Primary.TButton",
                                           command=self.flash_all)
        self.flash_all_button.grid(row=0, column=0, sticky="ew")
        self.stop_button = ttk.Button(buttons, text="STOP", command=self.stop_clicked, state="disabled")
        self.stop_button.grid(row=0, column=1, padx=(10, 0), sticky="ns")

        self.stage = tk.StringVar(value="Ready.")
        ttk.Label(box, textvariable=self.stage, style="Stage.TLabel").grid(row=6, column=0, columnspan=3,
                                                                           sticky="w", pady=(12, 4))
        self.progress = ttk.Progressbar(box, mode="determinate", maximum=100)
        self.progress.grid(row=7, column=0, columnspan=3, sticky="ew")
        ttk.Label(box, text="Flash all asks you to move the USB cable to each board in turn.",
                  style="Muted.TLabel", wraplength=440).grid(row=8, column=0, columnspan=3, sticky="w", pady=(8, 0))

    def _update_stats(self):
        """Keep the navy band's facts current."""
        if not hasattr(self, "stat_values"):
            return
        values = {
            "firmware": self.firmware.name if self.firmware else "missing",
            "boards": str(self._count()) if hasattr(self, "slot_count") else "\u2013",
            "port": self.selected_port() or "none",
            "network": "set now" if getattr(self, "net_enabled", None) and self.net_enabled.get() else "phone setup",
        }
        for key, value in values.items():
            self.stat_values[key].configure(text=value)

    # --- startup -------------------------------------------------------------------

    def _load_firmware(self):
        try:
            self.firmware = firmware_mod.load()
            self.log(f"Firmware {self.firmware.label}" + (f", built {self.firmware.built}" if self.firmware.built else "")
                     + ".", "dim")
        except firmware_mod.FirmwareError as error:
            self.firmware = None
            self.firmware_problem = str(error)
            self.show_banner(str(error))
        self.data_label.configure(text=self._short_path(self.store.data_dir))
        self._update_stats()

    @staticmethod
    def _short_path(path, limit=52):
        text = str(path)
        return text if len(text) <= limit else "\u2026" + text[-(limit - 1):]

    def _open_log_file(self):
        try:
            folder = self.store.data_dir / "logs"
            folder.mkdir(parents=True, exist_ok=True)
            self.log_file = open(folder / f"flasher-{datetime.now():%Y-%m-%d}.log", "a", encoding="utf-8")
            self.log_file.write(f"\n===== {APP_NAME} {APP_VERSION} started {datetime.now():%Y-%m-%d %H:%M:%S} =====\n")
            self.log_file.flush()
        except OSError:
            self.log_file = None

    def show_banner(self, text):
        self.banner.configure(text=text)
        self.banner.grid()

    # --- log --------------------------------------------------------------------------

    def log(self, text, tag=None):
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"{stamp}  {text}\n"
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line, (tag,) if tag else ())
        # Keep the window responsive on long sessions.
        if int(self.log_text.index("end-1c").split(".")[0]) > 3000:
            self.log_text.delete("1.0", "1000.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")
        if self.log_file is not None:
            try:
                self.log_file.write(line)
                self.log_file.flush()
            except OSError:
                pass

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.log_text.get("1.0", "end-1c"))
        self.log("Log copied to the clipboard.", "dim")

    def clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    # --- data folder -------------------------------------------------------------------

    def open_data_folder(self):
        folder = self.store.data_dir
        folder.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "win32":
                os.startfile(folder)  # noqa: S606 - opens Explorer
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except OSError as error:
            messagebox.showerror(APP_NAME, f"Cannot open the folder: {error}", parent=self.root)

    def change_data_folder(self):
        if self.busy():
            return
        chosen = filedialog.askdirectory(parent=self.root, initialdir=str(self.store.data_dir),
                                         title="Choose the folder that holds (or will hold) the units folder")
        if not chosen:
            return
        self.prefs.set("dataDir", chosen)
        self.store = units.Store(self.prefs.data_dir())
        self.data_label.configure(text=self._short_path(self.store.data_dir))
        self.log(f"Data folder: {self.store.data_dir}")
        self.refresh_units()
        self.new_unit()

    # --- unit editing --------------------------------------------------------------------

    def _unit_renamed(self):
        """While a new unit's name is typed, default slot names follow it."""
        old, new = self._previous_unit, self.unit.get().strip()
        self._previous_unit = new
        if not old or old == new or new in self.store.list_units():
            return
        for row in self.rows:
            if row.name.get().strip() == units.default_slot_name(old, row.slot):
                row.name.set(units.default_slot_name(new, row.slot))

    def refresh_units(self):
        self.unit_box.configure(values=self.store.list_units())
        profiles = self.store.list_profiles()
        for row in self.rows:
            row.profile_box.configure(values=profiles)

    def visible_rows(self):
        return self.rows[:self._count()]

    def _count(self):
        try:
            return max(1, min(MAX_SLOTS, int(self.slot_count.get())))
        except (tk.TclError, ValueError):
            return 1

    def on_slot_count(self):
        self._update_stats()
        count = self._count()
        unit = self.unit.get().strip()
        for row in self.rows:
            visible = row.slot <= count
            row.show(visible)
            if visible and not row.name.get().strip() and unit:
                row.name.set(units.default_slot_name(unit, row.slot))

    def new_unit(self):
        if self.busy():
            return
        existing = set(self.store.list_units())
        number = 1
        while f"VS4-{number:03d}" in existing:
            number += 1
        self.loaded_unit = None
        self.unit.set(f"VS4-{number:03d}")
        self.customer.set("")
        self.ap_password.set("")
        self.slot_count.set(4)
        profiles = self.store.list_profiles()
        default_profile = "witmotion_wtvb01" if "witmotion_wtvb01" in profiles else (profiles[0] if profiles else "")
        for row in self.rows:
            row.name.set(units.default_slot_name(self.unit.get(), row.slot))
            row.profile.set(default_profile)
            row.serial.set("")
            row.set_status("new unit", "idle")
        self._set_network({}, enabled=False)
        self.on_slot_count()
        self.log(f"New unit {self.unit.get()}. Choose a sensor profile for each board.", "dim")

    def load_unit(self):
        if self.busy():
            return
        unit = self.unit.get().strip()
        if unit not in self.store.list_units():
            return  # typing a new name; it is created on Save or Flash
        try:
            customer, slots = self.store.read_unit(unit)
        except units.UnitError as error:
            messagebox.showerror(APP_NAME, str(error), parent=self.root)
            return
        self.loaded_unit = unit
        self.customer.set(customer)
        self.ap_password.set(self.store.read_ap_password(unit))
        self.slot_count.set(len(slots))
        flashes = self.store.last_flashes(unit)
        for row in self.rows:
            entry = slots.get(row.slot)
            row.name.set(entry["name"] if entry else units.default_slot_name(unit, row.slot))
            row.profile.set(entry["profile"] if entry else "")
            last = flashes.get(row.slot)
            row.serial.set(last.get("serial", "") if last else "")
            if last:
                when = str(last.get("flashedAt", ""))[:10]
                row.set_status(f"flashed {when}", "idle")
            else:
                row.set_status("not flashed yet", "idle")
        network = self.store.read_network(unit)
        self._set_network(network, enabled=bool(network) and bool(network.get("enabled", True)))
        self.on_slot_count()
        missing = [row.slot for row in self.visible_rows() if row.profile.get() not in self.store.list_profiles()]
        if missing:
            self.log(f"Slot(s) {', '.join(map(str, missing))}: the saved sensor profile is not available here.",
                     "error")
        self.prefs.set("lastUnit", unit)
        has_key = self.store.key_file(unit).exists()
        self.log(f"Loaded {unit}: {len(slots)} boards" + ("" if has_key else ", no unit key yet") + ".")

    def _set_network(self, network, enabled):
        for field in units.NETWORK_FIELDS:
            default = "1883" if field == "port" else ""
            self.net[field].set(str(network.get(field, default) or default))
        self.net_enabled.set(enabled)
        self._update_network_state()

    def _update_network_state(self):
        enabled = self.net_enabled.get() and not self.busy()
        for widget in self.net_widgets:
            self._set_widget_state(widget, enabled)

    def _set_widget_state(self, widget, enabled):
        if isinstance(widget, SecretEntry):
            widget.set_state(enabled)
            return
        children = widget.winfo_children() or [widget]
        for child in children:
            try:
                child.configure(state="normal" if enabled else "disabled")
            except tk.TclError:
                pass

    def collect(self):
        """Read and check every field. Returns (unit, customer, slots, network, enabled)."""
        unit = self.unit.get().strip()
        units.check_unit_name(unit)
        slots = {}
        for row in self.visible_rows():
            name = row.name.get().strip()
            row.name.set(name)
            slots[row.slot] = {"name": name or units.default_slot_name(unit, row.slot),
                               "profile": row.profile.get().strip()}
        self.store.check_unit(unit, slots)
        units.check_ap_password(self.ap_password.get())
        network = {field: self.net[field].get() for field in units.NETWORK_FIELDS}
        network["port"] = network["port"].strip()
        enabled = self.net_enabled.get()
        if enabled:
            units.check_network(network)
        return unit, self.customer.get().strip(), slots, network, enabled

    def save(self):
        """Check and save the unit and network files. Returns the collected values."""
        unit, customer, slots, network, enabled = self.collect()
        self.store.save_unit(unit, slots, customer, self.ap_password.get())
        saved_network = None
        if enabled or self.store.network_file(unit).exists():
            saved_network = self.store.save_network(unit, network, enabled)
        self.loaded_unit = unit
        self.prefs.set("lastUnit", unit)
        self.refresh_units()
        return unit, slots, saved_network if enabled else None

    def save_clicked(self):
        try:
            unit, _, _ = self.save()
        except units.UnitError as error:
            messagebox.showerror(APP_NAME, str(error), parent=self.root)
            return
        self.log(f"Saved {unit}.", "ok")

    # --- ports ---------------------------------------------------------------------------

    def refresh_ports(self):
        try:
            ports = board.list_serial_ports()
        except Exception as error:  # driver trouble must not stop the window
            ports = []
            self.log(f"Could not list USB ports: {error}", "error")
        self.port_choices = {f"{device} \u2013 {description}" if description != device else device: device
                             for device, description in ports}
        labels = list(self.port_choices)
        self.port_box.configure(values=labels)
        current = self.selected_port()
        remembered = self.prefs.get("port")
        wanted = current or remembered
        match = next((label for label, device in self.port_choices.items() if device == wanted), None)
        if match:
            self.port.set(match)
        elif labels:
            self.port.set(labels[0])
        else:
            self.port.set("")
        if not labels:
            self.port_hint.configure(text="No board found. Plug in the USB cable, then press Refresh.")
        else:
            self.port_hint.configure(text=f"{len(labels)} port(s) found.")
        self._update_stats()
        return ports

    def selected_port(self):
        return getattr(self, "port_choices", {}).get(self.port.get(), "")

    def resolve_port(self):
        """The port to flash now, following the board if its port changed.
        Returns "" when the user has to choose (no board, or several)."""
        before = self.selected_port()
        devices = [device for device, _ in self.refresh_ports()]
        if before and before in devices:
            return before
        if len(devices) == 1 and (self.auto_port.get() or not before):
            if before:
                self.log(f"{before} is gone; using {devices[0]}, the only board connected.")
            return devices[0]
        return ""

    # --- flashing --------------------------------------------------------------------------

    def busy(self):
        return self.run_state is not None

    def set_busy(self, busy):
        editable = not busy
        for widget in (self.unit_box, self.customer_entry, self.new_button, self.save_button,
                       self.port_box, self.refresh_button, self.flash_all_button):
            try:
                if widget is self.port_box:
                    widget.configure(state="readonly" if editable else "disabled")
                else:
                    widget.configure(state="normal" if editable else "disabled")
            except tk.TclError:
                pass
        self.count_box.configure(state="readonly" if editable else "disabled")
        self.ap_password_entry.set_state(editable)
        self.net_check.configure(state="normal" if editable else "disabled")
        for row in self.rows:
            row.set_editable(editable, self.firmware is not None)
        self.stop_button.configure(state="normal" if busy else "disabled")
        if self.firmware is None:
            self.flash_all_button.configure(state="disabled")
        self._update_network_state()

    def flash_all(self):
        self.flash_slots([row.slot for row in self.visible_rows()], ask_each=True)

    def flash_slots(self, slots, ask_each=False):
        if self.busy():
            return
        if self.firmware is None:
            messagebox.showerror(APP_NAME, self.firmware_problem, parent=self.root)
            return
        try:
            unit, all_slots, network = self.save()
        except units.UnitError as error:
            messagebox.showerror(APP_NAME, str(error), parent=self.root)
            return
        try:
            key = self.store.read_key(unit)
        except units.UnitError as error:
            messagebox.showerror(APP_NAME, str(error), parent=self.root)
            return
        if key is None:
            flashed_before = bool(self.store.last_flashes(unit))
            if len(slots) < len(all_slots) and flashed_before:
                if not messagebox.askyesno(
                        APP_NAME,
                        f"{unit} has no unit key in this data folder, but boards of it were flashed before.\n\n"
                        "A new key means the boards flashed earlier can no longer share WiFi settings with "
                        "this one, so you should flash all boards again.\n\nCreate a new key and continue?",
                        icon="warning", parent=self.root):
                    return
            key = self.store.create_key(unit)
            self.log(f"Created a new unit key for {unit}. Back up the data folder.", "ok")
        profiles = {}
        try:
            for slot in slots:
                profiles[slot] = self.store.load_profile(all_slots[slot]["profile"])
        except units.UnitError as error:
            messagebox.showerror(APP_NAME, str(error), parent=self.root)
            return
        revision = int((network or {}).get("revision", 1) or 1)
        if network:
            self.log(f"Network: WiFi '{network['ssid']}', MQTT {network['broker']}:{network['port']} "
                     f"(revision {revision}).")
        self.prefs.set("checkCurrent", bool(self.check_current.get()))
        self.prefs.set("autoPort", bool(self.auto_port.get()))
        self.run_state = {
            "unit": unit, "slots": list(slots), "index": 0, "count": len(all_slots), "key": key,
            "all_slots": all_slots, "profiles": profiles, "network": network, "revision": revision,
            "ask_each": ask_each, "results": {}, "confirmed": set(), "started": time.monotonic(),
            "ap_password": self.ap_password.get(),
        }
        self.cancel.clear()
        self.set_busy(True)
        for slot in slots:
            self.rows[slot - 1].set_status("waiting", "idle")
        self.log(f"Flashing {unit}: slot(s) {', '.join(map(str, slots))}. Firmware {self.firmware.label}.")
        self.root.after(10, self._next_slot)

    def _next_slot(self):
        state = self.run_state
        if state is None:
            return
        if self.cancel.is_set() or state["index"] >= len(state["slots"]):
            self._finish_run()
            return
        slot = state["slots"][state["index"]]
        entry = state["all_slots"][slot]
        rerun = state.pop("rerun", False)
        if state["ask_each"] and not rerun:
            answer = self._ask_connect(slot, entry["name"])
            if answer == "stop":
                self.cancel.set()
                self._finish_run()
                return
            if answer == "skip":
                self.rows[slot - 1].set_status("skipped", "idle")
                state["results"][slot] = job_mod.SlotResult(False, "skipped")
                state["index"] += 1
                self.root.after(10, self._next_slot)
                return
        port = self.resolve_port()
        if not port:
            retry = messagebox.askretrycancel(
                APP_NAME, "No board found on a USB port, or more than one is connected.\n\n"
                          "Connect the board, choose its port, then click Retry.", parent=self.root)
            if retry:
                state["rerun"] = True
                self.root.after(10, self._next_slot)
            else:
                self.cancel.set()
                self._finish_run()
            return
        self.prefs.set("port", port)
        profile_key, profile_text = state["profiles"][slot]
        work = job_mod.SlotJob(
            port=port, unit=state["unit"], slot=slot, slot_count=state["count"], name=entry["name"],
            key=state["key"], profile_name=entry["profile"], profile_key=profile_key,
            profile_text=profile_text, network=state["network"], network_revision=state["revision"],
            ap_password=state["ap_password"],
            check_current=bool(self.check_current.get()), confirmed_mismatch=slot in state["confirmed"])
        row = self.rows[slot - 1]
        row.set_status("flashing\u2026", "busy")
        self.progress.configure(value=0)
        self.stage.set(f"Slot {slot} ({entry['name']}) on {port}")
        self.log(f"--- Slot {slot} of {state['count']}: {entry['name']}, profile {profile_key}, {port} ---")
        reporter = job_mod.Reporter(
            log=lambda text: self.events.put(("log", text)),
            stage=lambda text, s=slot: self.events.put(("stage", s, text)),
            progress=lambda value: self.events.put(("progress", value)))
        self.worker = threading.Thread(target=self._work, args=(slot, work, reporter), daemon=True)
        self.worker.start()

    def _work(self, slot, work, reporter):
        try:
            result = job_mod.run(work, self.firmware, reporter, self.cancel)
        except BaseException as error:  # the job catches everything; this is a last guard
            result = job_mod.SlotResult(False, "failed", warnings=[f"{type(error).__name__}: {error}"])
        self.events.put(("done", slot, result))

    def _ask_connect(self, slot, name):
        dialog = ConnectDialog(self.root, slot, name, self.run_state["index"] + 1, len(self.run_state["slots"]))
        return dialog.answer

    def _poll_events(self):
        try:
            for _ in range(200):
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "log":
                    text = event[1]
                    if text.startswith("Writing at 0x") and "(100 %)" not in text:
                        continue  # the progress bar shows these
                    lowered = text.lower()
                    tag = "error" if any(w in lowered for w in ("error", "failed", "fatal")) else "dim"
                    self.log(text, tag)
                elif kind == "stage":
                    _, slot, text = event
                    self.stage.set(f"Slot {slot}: {text}")
                    self.log(text)
                elif kind == "progress":
                    self.progress.configure(value=max(0.0, min(100.0, float(event[1]))))
                elif kind == "done":
                    # Run outside this poll: _slot_done may open modal dialogs,
                    # and a dialog inside the poll would start a second poll loop.
                    self.root.after(0, self._slot_done, event[1], event[2])
                    break
        except queue.Empty:
            pass
        finally:
            self.root.after(POLL_MS, self._poll_events)

    def _slot_done(self, slot, result):
        state = self.run_state
        self.worker = None
        if state is None:
            return
        row = self.rows[slot - 1]
        entry = state["all_slots"][slot]
        if result.needs_confirmation:
            row.set_status("needs your answer", "warn")
            self.log(result.needs_confirmation, "error")
            if messagebox.askyesno(
                    APP_NAME, f"Slot {slot} ({entry['name']}):\n\n{result.needs_confirmation}\n\n"
                              "If the sensor was changed in the field, choose the right profile first.\n\n"
                              "Overwrite this board with the settings shown in the window?",
                    icon="warning", parent=self.root):
                state["confirmed"].add(slot)
                state["rerun"] = True
                self.root.after(10, self._next_slot)  # same board again, check skipped
            else:
                row.set_status("not flashed", "idle")
                state["results"][slot] = job_mod.SlotResult(False, "not flashed")
                state["index"] += 1
                self.root.after(10, self._next_slot)
            return

        state["results"][slot] = result
        if result.serial:
            row.serial.set(result.serial)
        if result.ok:
            kind = "ok" if result.verified else "warn"
            row.set_status(result.status, kind)
            self.log(f"Slot {slot} {result.status}: serial {result.serial}.", "ok" if result.verified else None)
            for warning in result.warnings:
                self.log("Warning: " + warning, "error")
            self.store.append_log(state["unit"], {
                "slot": slot, "name": entry["name"], "serial": result.serial, "mac": result.mac,
                "profile": state["profiles"][slot][0], "firmware": self.firmware.label,
                "verified": result.verified, "flasher": APP_VERSION})
            state["index"] += 1
            self.root.after(10, self._next_slot)
            return

        if result.status == "stopped before writing":
            row.set_status("stopped", "idle")
            self._finish_run()
            return
        row.set_status("failed", "fail")
        reason = "\n".join(result.warnings) or "Unknown error."
        self.log(f"Slot {slot} failed: {reason}", "error")
        choice = FailureDialog(self.root, slot, entry["name"], reason).answer
        if choice == "retry":
            state["rerun"] = True
            self.root.after(10, self._next_slot)
        elif choice == "skip":
            state["index"] += 1
            self.root.after(10, self._next_slot)
        else:
            self.cancel.set()
            self._finish_run()

    def _finish_run(self):
        state = self.run_state
        self.run_state = None
        self.set_busy(False)
        self.progress.configure(value=0)
        if state is None:
            return
        done = [slot for slot, result in state["results"].items() if result.ok]
        lines = []
        for slot in state["slots"]:
            entry = state["all_slots"][slot]
            result = state["results"].get(slot)
            status = result.status if result else "not flashed"
            serial = result.serial if result and result.ok else ""
            lines.append(f"Slot {slot}  {entry['name']:<20}  {serial:<24}  {status}")
            if not result:
                self.rows[slot - 1].set_status("not flashed", "idle")
        summary = "\n".join(lines)
        self.stage.set(f"Done: {len(done)} of {len(state['slots'])} board(s) flashed." if done else "Stopped.")
        self.log("Summary:\n" + summary)
        if len(state["slots"]) > 1 or not done:
            SummaryDialog(self.root, state["unit"], summary, bool(state["network"]), bool(state["ap_password"]))

    def stop_clicked(self):
        if not self.busy():
            return
        self.cancel.set()
        self.stop_button.configure(state="disabled")
        self.stage.set("Stopping after this step\u2026 (a write in progress always finishes)")
        self.log("Stop requested. A board that is being written is finished first, so it is not left blank.")
        if self.worker is None:
            self._finish_run()

    def on_close(self):
        if self.worker is not None and self.worker.is_alive():
            if not messagebox.askyesno(APP_NAME, "A board is being flashed. Closing now can leave it blank, "
                                                 "and you would need to flash it again.\n\nClose anyway?",
                                       icon="warning", parent=self.root):
                return
        if self.log_file is not None:
            try:
                self.log_file.close()
            except OSError:
                pass
        self.root.destroy()


# --- dialogs ------------------------------------------------------------------------

class _Dialog(tk.Toplevel):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        self.transient(parent)
        self.resizable(False, False)
        self.configure(background=theme.WHITE)
        self.answer = None
        ttk.Frame(self, style="Navy.TFrame", height=6).grid(row=0, column=0, sticky="ew")
        self.body = ttk.Frame(self, padding=(24, 18, 24, 20))
        self.body.grid(row=1, column=0, sticky="nsew")
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _buttons(self, specs, default):
        row = ttk.Frame(self.body)
        row.grid(row=10, column=0, sticky="e", pady=(14, 0))
        for column, (text, value) in enumerate(specs):
            button = ttk.Button(row, text=text.upper(), command=lambda v=value: self._finish(v),
                                style="Primary.TButton" if value == default else "TButton")
            button.grid(row=0, column=column, padx=(8 if column else 0, 0))
            if value == default:
                button.focus_set()
        self.bind("<Return>", lambda _e: self._finish(default))
        self.bind("<Escape>", lambda _e: self._close())

    def _show(self):
        self.update_idletasks()
        parent = self.master
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 3
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.deiconify()
        self.grab_set()
        self.wait_window()

    def _finish(self, value):
        self.answer = value
        self.grab_release()
        self.destroy()

    def _close(self):
        self._finish(self.cancel_value)

    cancel_value = None


class ConnectDialog(_Dialog):
    cancel_value = "stop"

    def __init__(self, parent, slot, name, position, total):
        super().__init__(parent, "Connect the next board")
        ttk.Label(self.body, text=f"Board {position} of {total}", style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(self.body, text=f"Slot {slot}: {name}", style="H2.TLabel").grid(row=1, column=0, sticky="w")
        ttk.Label(self.body, wraplength=380, justify="left",
                  text=f"Connect the USB cable to the board for slot {slot}, then click Flash.\n"
                       "The board's power must stay on while it is flashed.").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self._buttons([("Stop", "stop"), ("Skip", "skip"), ("Flash", "flash")], "flash")
        self._show()


class FailureDialog(_Dialog):
    cancel_value = "stop"

    def __init__(self, parent, slot, name, reason):
        super().__init__(parent, f"Slot {slot} was not flashed")
        ttk.Label(self.body, text=f"Slot {slot}: {name}", style="H2.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(self.body, text=reason, wraplength=440, justify="left").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self._buttons([("Stop", "stop"), ("Skip", "skip"), ("Try again", "retry")], "retry")
        self._show()


class SummaryDialog(_Dialog):
    cancel_value = "close"

    def __init__(self, parent, unit, summary, networked, custom_password=False):
        super().__init__(parent, f"{unit}: flashing finished")
        ttk.Label(self.body, text=f"{unit}", style="H2.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(self.body, text="Write the serial numbers on the boards' labels.",
                  style="Muted.TLabel").grid(row=1, column=0, sticky="w")
        text = tk.Text(self.body, width=78, height=min(10, summary.count("\n") + 2), wrap="none",
                       font=getattr(parent, "vs_mono", ("Consolas", 9)), relief="flat", borderwidth=0,
                       background=theme.PALE, foreground=theme.INK, padx=10, pady=8, highlightthickness=0)
        text.insert("1.0", summary)
        text.configure(state="disabled")
        text.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        next_step = ("Power the whole unit: the boards join the WiFi by themselves." if networked else
                     "Power the whole unit, join ONE board's setup WiFi and save WiFi and MQTT there; "
                     "the other boards copy the settings.")
        password = ("Setup WiFi password: the one you set in the flasher." if custom_password else
                    "Setup WiFi password: the last 12 characters of each board's serial.")
        ttk.Label(self.body, text=next_step + "\n" + password, wraplength=520,
                  justify="left").grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.summary = summary
        row = ttk.Frame(self.body)
        row.grid(row=10, column=0, sticky="e", pady=(14, 0))
        ttk.Button(row, text="COPY", command=self._copy).grid(row=0, column=0)
        close = ttk.Button(row, text="CLOSE", style="Primary.TButton", command=lambda: self._finish("close"))
        close.grid(row=0, column=1, padx=(8, 0))
        close.focus_set()
        self.bind("<Return>", lambda _e: self._finish("close"))
        self.bind("<Escape>", lambda _e: self._finish("close"))
        self._show()

    def _copy(self):
        self.clipboard_clear()
        self.clipboard_append(self.summary)


# --- entry point ------------------------------------------------------------------------

def _enable_dpi_awareness():
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on scaled displays
    except Exception:
        pass


def main():
    _enable_dpi_awareness()
    theme.load_fonts()
    root = tk.Tk()
    icon = paths.resource_dir() / "vibscope.ico"
    if sys.platform == "win32" and icon.is_file():
        try:
            root.iconbitmap(default=str(icon))
        except tk.TclError:
            pass
    height = min(880, root.winfo_screenheight() - 90)
    width = min(1180, root.winfo_screenwidth() - 40)
    root.geometry(f"{width}x{height}")

    def report(exc_type, value, tb):
        detail = "".join(traceback.format_exception(exc_type, value, tb))
        try:
            app.log("Internal error:\n" + detail, "error")
        except Exception:
            pass
        messagebox.showerror(APP_NAME, f"Something went wrong: {value}\n\nThe details are in the log.",
                             parent=root)

    root.report_callback_exception = report
    app = FlasherApp(root)
    root.mainloop()
