#!/usr/bin/env python3
"""VibScope Unit Flasher: a window for scripts/flash_unit.py.

Pick or name a unit, choose a sensor profile for each slot, then flash the
boards one by one through a single COM port. The window keeps the same files
as the command-line script: units/<UNIT>.json, .key and .flash-log.json.

Start it by double-clicking "Flash VibScope Unit.bat" in the project folder,
or run:  python scripts/flash_unit_gui.py
"""

import queue
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flash_unit as fu  # noqa: E402

MAX_SLOTS = 8
NEW_UNIT_HINT = "VS4-001"


def list_ports():
    try:
        from serial.tools import list_ports as serial_ports
    except ImportError:
        return [], "Install pyserial to list ports automatically (py -m pip install pyserial)."
    ports = []
    for port in serial_ports.comports():
        label = port.device
        if port.description and port.description != port.device:
            label = f"{port.device}  ({port.description})"
        ports.append(label)
    return ports, "" if ports else "No serial ports found. Plug in the cable and press Refresh."


class SlotRow:
    def __init__(self, app, parent, slot):
        self.slot = slot
        self.name = tk.StringVar()
        self.profile = tk.StringVar()
        self.status = tk.StringVar(value="not flashed")
        self.serial = tk.StringVar(value="")
        self.label = ttk.Label(parent, text=f"Slot {slot}", width=7)
        self.name_entry = ttk.Entry(parent, textvariable=self.name, width=20)
        self.name_entry.bind("<KeyRelease>", lambda _event: app.mark_changed())
        self.combo = ttk.Combobox(parent, textvariable=self.profile, state="readonly",
                                  values=fu.list_profiles(), width=24)
        self.combo.bind("<<ComboboxSelected>>", lambda _event: app.mark_changed())
        self.status_label = ttk.Label(parent, textvariable=self.status, width=16)
        self.serial_label = ttk.Label(parent, textvariable=self.serial, width=24)
        self.button = ttk.Button(parent, text="Flash this slot", command=lambda: app.start_flash([slot]))
        row = slot
        self.label.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        self.name_entry.grid(row=row, column=1, sticky="w", padx=4, pady=2)
        self.combo.grid(row=row, column=2, sticky="w", padx=4, pady=2)
        self.status_label.grid(row=row, column=3, sticky="w", padx=4)
        self.serial_label.grid(row=row, column=4, sticky="w", padx=4)
        self.button.grid(row=row, column=5, sticky="e", padx=4)

    def destroy(self):
        for widget in (self.label, self.name_entry, self.combo, self.status_label,
                       self.serial_label, self.button):
            widget.destroy()


class FlasherApp:
    def __init__(self, root):
        self.root = root
        root.title("VibScope Unit Flasher - Athena-4")
        root.minsize(1060, 740)
        self.names_unit = ""
        self.events = queue.Queue()
        self.rows = []
        self.busy = False
        self.unsaved = False
        self.plan = []
        self.flashed_now = []
        self.stop_requested = False

        self.unit = tk.StringVar()
        self.customer = tk.StringVar()
        self.port = tk.StringVar()
        self.check_profile = tk.BooleanVar(value=True)
        self.key_status = tk.StringVar()
        self.net_enabled = tk.BooleanVar(value=False)
        self.net = {field: tk.StringVar() for field in fu.NETWORK_FIELDS}
        self.net["port"].set("1883")
        self.show_passwords = tk.BooleanVar(value=False)
        self.network = None
        self.port_note = tk.StringVar()

        self.build()
        self.refresh_units()
        self.refresh_ports()
        units = fu.list_units()
        if units:
            self.unit.set(units[-1])
            self.load_unit()
        else:
            self.unit.set(NEW_UNIT_HINT)
            self.new_unit_rows(4)
        root.after(100, self.poll_events)

    # --- Layout -----------------------------------------------------------------

    def build(self):
        pad = {"padx": 6, "pady": 4}
        top = ttk.LabelFrame(self.root, text="1. Unit")
        top.pack(fill="x", **pad)
        ttk.Label(top, text="Unit name").grid(row=0, column=0, sticky="w", **pad)
        self.unit_combo = ttk.Combobox(top, textvariable=self.unit, width=22)
        self.unit_combo.grid(row=0, column=1, sticky="w", **pad)
        self.unit_combo.bind("<<ComboboxSelected>>", lambda _event: self.load_unit())
        self.unit_combo.bind("<KeyRelease>", lambda _event: self.unit_name_typed())
        self.unit_combo.bind("<Return>", lambda _event: self.load_unit())
        ttk.Button(top, text="Open", command=self.load_unit).grid(row=0, column=2, **pad)
        ttk.Label(top, text="Customer").grid(row=0, column=3, sticky="w", **pad)
        customer = ttk.Entry(top, textvariable=self.customer, width=30)
        customer.grid(row=0, column=4, sticky="w", **pad)
        customer.bind("<KeyRelease>", lambda _event: self.mark_changed())
        ttk.Label(top, textvariable=self.key_status, foreground="#555").grid(
            row=1, column=0, columnspan=5, sticky="w", padx=6)
        ttk.Label(top, text="Type a new name to start a new unit. Existing units are in the list.",
                  foreground="#555").grid(row=2, column=0, columnspan=5, sticky="w", padx=6, pady=(0, 4))

        slots = ttk.LabelFrame(self.root, text="2. Name and sensor profile for each slot")
        slots.pack(fill="x", **pad)
        self.slot_frame = ttk.Frame(slots)
        self.slot_frame.pack(fill="x", padx=4, pady=4)
        for column, title in enumerate(("", "Name (setup WiFi name)", "Sensor profile", "Status",
                                         "Serial", "")):
            ttk.Label(self.slot_frame, text=title, font=("TkDefaultFont", 9, "bold")).grid(
                row=0, column=column, sticky="w", padx=4)
        ttk.Label(slots, foreground="#555",
                  text="Each board shows its name in the phone's WiFi list and on the dashboard. "
                       "Names follow the unit name until you change them.").pack(anchor="w", padx=8)
        buttons = ttk.Frame(slots)
        buttons.pack(fill="x", padx=4, pady=(0, 6))
        self.add_button = ttk.Button(buttons, text="+ Add slot", command=self.add_slot)
        self.add_button.pack(side="left", padx=2)
        self.remove_button = ttk.Button(buttons, text="- Remove last slot", command=self.remove_slot)
        self.remove_button.pack(side="left", padx=2)
        self.save_button = ttk.Button(buttons, text="Save unit", command=self.save_unit)
        self.save_button.pack(side="left", padx=12)

        net = ttk.LabelFrame(self.root, text="3. Network for all slots (optional)")
        net.pack(fill="x", **pad)
        ttk.Checkbutton(net, text="Set WiFi and MQTT at flashing, so the boards connect without the setup page",
                        variable=self.net_enabled, command=self.network_toggled).grid(
            row=0, column=0, columnspan=6, sticky="w", **pad)
        self.net_widgets = []
        fields = (("WiFi name (SSID)", "ssid", 0, 0), ("WiFi password", "password", 0, 2),
                  ("Enterprise user", "enterpriseUser", 0, 4), ("MQTT broker", "broker", 1, 0),
                  ("MQTT port", "port", 1, 2), ("MQTT user", "mqttUser", 2, 0),
                  ("MQTT password", "mqttPassword", 2, 2))
        self.password_entries = []
        for label, field, row, column in fields:
            ttk.Label(net, text=label).grid(row=row + 1, column=column, sticky="w", **pad)
            entry = ttk.Entry(net, textvariable=self.net[field], width=8 if field == "port" else 20)
            entry.grid(row=row + 1, column=column + 1, sticky="w", **pad)
            entry.bind("<KeyRelease>", lambda _event: self.mark_changed())
            if "assword" in field:
                entry.configure(show="*")
                self.password_entries.append(entry)
            self.net_widgets.append(entry)
        show = ttk.Checkbutton(net, text="Show passwords", variable=self.show_passwords,
                               command=self.toggle_passwords)
        show.grid(row=3, column=4, columnspan=2, sticky="w", **pad)
        self.net_widgets.append(show)
        ttk.Label(net, foreground="#555",
                  text="Leave Enterprise user empty for a normal WiFi. Kept in units/<unit>.network.json, "
                       "next to the key: keep the units folder private.").grid(
            row=4, column=0, columnspan=6, sticky="w", padx=6, pady=(0, 4))
        self.network_toggled()

        flash = ttk.LabelFrame(self.root, text="4. Flash")
        flash.pack(fill="x", **pad)
        ttk.Label(flash, text="COM port").grid(row=0, column=0, sticky="w", **pad)
        self.port_combo = ttk.Combobox(flash, textvariable=self.port, width=40)
        self.port_combo.grid(row=0, column=1, sticky="w", **pad)
        ttk.Button(flash, text="Refresh", command=self.refresh_ports).grid(row=0, column=2, **pad)
        ttk.Checkbutton(flash, text="Check the board's current profile before flashing",
                        variable=self.check_profile).grid(row=0, column=3, sticky="w", **pad)
        ttk.Label(flash, textvariable=self.port_note, foreground="#a15c00").grid(
            row=1, column=0, columnspan=4, sticky="w", padx=6)
        self.flash_all_button = ttk.Button(flash, text="Flash all slots", command=self.flash_all)
        self.flash_all_button.grid(row=2, column=0, columnspan=2, sticky="w", **pad)
        self.stop_button = ttk.Button(flash, text="Stop after this slot", command=self.request_stop,
                                      state="disabled")
        self.stop_button.grid(row=2, column=2, columnspan=2, sticky="w", **pad)

        log_frame = ttk.LabelFrame(self.root, text="Log")
        log_frame.pack(fill="both", expand=True, **pad)
        self.log = scrolledtext.ScrolledText(log_frame, height=12, state="disabled",
                                             font=("Consolas", 9), wrap="none")
        self.log.pack(fill="both", expand=True, padx=4, pady=4)

    # --- Unit file ---------------------------------------------------------------

    def unit_name(self):
        return self.unit.get().strip()

    def refresh_units(self):
        self.unit_combo["values"] = fu.list_units()

    def refresh_ports(self):
        ports, note = list_ports()
        self.port_combo["values"] = ports
        self.port_note.set(note)
        current = self.port.get()
        if ports and not any(p.split()[0] == current.split()[0] for p in ports if current):
            self.port.set(ports[0])

    def port_device(self):
        value = self.port.get().strip()
        return value.split()[0] if value else ""

    def set_rows(self, entries):
        """entries: list of (profile, name) in slot order."""
        for row in self.rows:
            row.destroy()
        self.rows = []
        for slot, (profile, name) in enumerate(entries, start=1):
            row = SlotRow(self, self.slot_frame, slot)
            row.profile.set(profile)
            row.name.set(name)
            self.rows.append(row)
        self.names_unit = self.unit_name()
        self.update_buttons()

    def network_toggled(self):
        state = "normal" if self.net_enabled.get() else "disabled"
        for widget in self.net_widgets:
            widget.configure(state=state)
        self.mark_changed()

    def toggle_passwords(self):
        for entry in self.password_entries:
            entry.configure(show="" if self.show_passwords.get() else "*")

    def load_network_fields(self, unit):
        stored = fu.read_network_file(unit) if unit else {}
        for field in fu.NETWORK_FIELDS:
            default = "1883" if field == "port" else ""
            self.net[field].set(str(stored.get(field, default)))
        self.net_enabled.set(bool(stored) and bool(stored.get("enabled", True)))
        self.network_toggled()

    def network_values(self):
        values = {field: self.net[field].get().strip() if field != "password" and "assword" not in field
                  else self.net[field].get() for field in fu.NETWORK_FIELDS}
        return values

    def unit_name_typed(self):
        # Slot names that still follow the old unit name follow the new one.
        new_unit = self.unit_name()
        for row in self.rows:
            current = row.name.get().strip()
            if not current or current == fu.default_slot_name(self.names_unit, row.slot):
                row.name.set(fu.default_slot_name(new_unit, row.slot))
        self.names_unit = new_unit
        self.update_key_status()

    def new_unit_rows(self, count):
        profiles = fu.list_profiles()
        default = "witmotion_wtvb01" if "witmotion_wtvb01" in profiles else (profiles[0] if profiles else "")
        unit = self.unit_name()
        self.set_rows([(default, fu.default_slot_name(unit, slot)) for slot in range(1, count + 1)])
        self.customer.set("")
        self.load_network_fields("")
        self.unsaved = True
        self.update_key_status()

    def load_unit(self):
        if self.busy:
            return
        unit = self.unit_name()
        unit_file, _, log_file = fu.unit_paths(unit) if unit else (None, None, None)
        if not unit or not unit_file.exists():
            self.write_log(f"'{unit}' is a new unit. Choose a profile for each slot, then Save unit.")
            self.new_unit_rows(len(self.rows) or 4)
            return
        try:
            slots = fu.read_unit_file(unit_file)
        except (fu.FlashError, ValueError) as error:
            messagebox.showerror("Unit file", str(error))
            return
        self.set_rows([(slots[slot]["profile"], slots[slot]["name"]) for slot in sorted(slots)])
        self.customer.set(fu.read_customer(unit))
        self.load_network_fields(unit)
        try:
            import json
            history = json.loads(log_file.read_text(encoding="utf-8")) if log_file.exists() else []
        except ValueError:
            history = []
        for entry in history:
            slot = entry.get("slot")
            if isinstance(slot, int) and 1 <= slot <= len(self.rows):
                row = self.rows[slot - 1]
                row.status.set("flashed " + entry.get("flashedAt", "")[:10])
                row.serial.set(entry.get("serial", ""))
        self.unsaved = False
        self.update_key_status()
        self.write_log(f"Opened {unit}: {len(self.rows)} slots.")

    def update_key_status(self):
        unit = self.unit_name()
        if not unit or not fu.UNIT_NAME.match(unit):
            self.key_status.set("Unit key: enter a valid unit name (letters, digits, - and _).")
            return
        _, key_file, _ = fu.unit_paths(unit)
        if key_file.exists():
            self.key_status.set(f"Unit key: units/{unit}.key exists. Keep the units folder backed up.")
        else:
            self.key_status.set("Unit key: will be created on the first flash.")

    def mark_changed(self):
        self.unsaved = True

    def add_slot(self):
        if len(self.rows) >= MAX_SLOTS:
            return
        row = SlotRow(self, self.slot_frame, len(self.rows) + 1)
        row.profile.set(self.rows[-1].profile.get() if self.rows else "")
        row.name.set(fu.default_slot_name(self.unit_name(), row.slot))
        self.rows.append(row)
        self.mark_changed()
        self.update_buttons()

    def remove_slot(self):
        if len(self.rows) <= 1:
            return
        self.rows.pop().destroy()
        self.mark_changed()
        self.update_buttons()

    def save_unit(self, quiet=False):
        unit = self.unit_name()
        slots = {row.slot: {"profile": row.profile.get(), "name": row.name.get().strip()}
                 for row in self.rows}
        if any(not entry["profile"] for entry in slots.values()):
            messagebox.showerror("Save unit", "Choose a sensor profile for every slot.")
            return False
        try:
            unit_file = fu.save_unit_file(unit, slots, self.customer.get().strip())
            values = self.network_values()
            if self.net_enabled.get():
                fu.save_network(unit, values, enabled=True)
            elif fu.network_path(unit).exists() or values["ssid"]:
                fu.save_network(unit, values, enabled=False)
        except fu.FlashError as error:
            messagebox.showerror("Save unit", str(error))
            return False
        self.unsaved = False
        self.refresh_units()
        self.update_key_status()
        if not quiet:
            self.write_log(f"Saved {unit_file.relative_to(fu.PROJECT)}.")
        return True

    # --- Flashing ----------------------------------------------------------------

    def flash_all(self):
        self.start_flash([row.slot for row in self.rows])

    def request_stop(self):
        self.stop_requested = True
        self.write_log("Will stop after the current slot.")

    def start_flash(self, slots):
        if self.busy:
            return
        unit = self.unit_name()
        if not self.port_device():
            messagebox.showerror("Flash", "Choose the COM port first.")
            return
        if not self.save_unit(quiet=True):
            return
        _, key_file, log_file = fu.unit_paths(unit)
        if (not key_file.exists() and log_file.exists() and len(slots) < len(self.rows)):
            if not messagebox.askyesno(
                    "Unit key missing",
                    f"units/{unit}.key is missing, but boards of this unit were flashed before.\n\n"
                    "A new key will be made, and boards with the old key will not share settings "
                    "with this board. You should flash ALL slots again.\n\nContinue anyway?"):
                return
        try:
            self.key = fu.read_or_create_key(key_file)
            self.network = fu.load_network(unit)
        except fu.FlashError as error:
            messagebox.showerror("Unit", str(error))
            return
        if self.network:
            self.write_log(f"Network: WiFi '{self.network['ssid']}', MQTT {self.network['broker']}:"
                           f"{self.network['port']} (revision {self.network['revision']}).")
        else:
            self.write_log("No network settings: set WiFi and MQTT on one board's setup page after flashing.")
        self.update_key_status()
        self.plan = list(slots)
        self.flashed_now = []
        self.stop_requested = False
        self.set_busy(True)
        self.next_slot()

    def next_slot(self):
        if self.stop_requested or not self.plan:
            self.finish()
            return
        slot = self.plan.pop(0)
        row = self.rows[slot - 1]
        answer = messagebox.askyesnocancel(
            f"Slot {slot}",
            f"Connect the cable to slot {slot} of {self.unit_name()} "
            f"({self.port_device()}).\n\nName: {row.name.get().strip()}\n"
            f"Profile: {row.profile.get()}\n\n"
            "Yes = flash this slot\nNo = skip it\nCancel = stop")
        if answer is None:
            self.finish()
            return
        if answer is False:
            row.status.set("skipped")
            self.write_log(f"Slot {slot} skipped.")
            self.root.after(50, self.next_slot)
            return
        row.status.set("checking..." if self.check_profile.get() else "flashing...")
        worker = threading.Thread(target=self.flash_worker,
                                  args=(slot, row.profile.get(), row.name.get().strip()), daemon=True)
        worker.start()

    def flash_worker(self, slot, profile_name, slot_name):
        port = self.port_device()
        unit = self.unit_name()
        try:
            profile_key, profile_text = fu.load_profile(profile_name)
            if self.check_profile.get():
                running, problem = fu.read_running_profile(port)
                if running is None:
                    self.events.put(("log", f"Slot {slot}: could not read the current profile ({problem})."))
                elif running != profile_key:
                    reply = threading.Event()
                    holder = {}
                    self.events.put(("mismatch", slot, running, profile_key, reply, holder))
                    reply.wait()
                    if not holder.get("flash"):
                        self.events.put(("slot_done", slot, False, "not flashed (profile differs)", ""))
                        return
                else:
                    self.events.put(("log", f"Slot {slot}: board already runs '{running}'."))
            self.events.put(("status", slot, "flashing... (about 1 minute)"))
            fu.write_identity_header(unit, slot, len(self.rows), self.key, profile_text, slot_name,
                                     self.network)
            try:
                code = fu.upload(port, "athena-4", lambda line: self.events.put(("log", line)))
            finally:
                fu.remove_identity_header()
            if code != 0:
                self.events.put(("slot_done", slot, False, f"FAILED (exit {code})", ""))
                return
            serial_number = fu.staged_serial() or "unknown"
            fu.append_flash_log(unit, [{"slot": slot, "name": slot_name, "serial": serial_number,
                                        "profile": profile_key,
                                        "flashedAt": datetime.now().isoformat(timespec="seconds"),
                                        "env": "athena-4"}])
            self.events.put(("slot_done", slot, True, "flashed", serial_number))
        except Exception as error:  # keep the window alive whatever happens
            fu.remove_identity_header()
            self.events.put(("slot_done", slot, False, f"FAILED: {error}", ""))

    def poll_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "log":
                    self.write_log(event[1])
                elif kind == "status":
                    self.rows[event[1] - 1].status.set(event[2])
                elif kind == "mismatch":
                    _, slot, running, expected, reply, holder = event
                    holder["flash"] = messagebox.askyesno(
                        f"Slot {slot}: profile differs",
                        f"This board now runs '{running}'.\nThe unit file says '{expected}'.\n\n"
                        "If the sensor was changed in the field, choose No, set the right profile "
                        "for this slot and save the unit first.\n\nFlash with the unit-file profile?")
                    reply.set()
                elif kind == "slot_done":
                    _, slot, ok, status, serial_number = event
                    row = self.rows[slot - 1]
                    row.status.set(status)
                    if serial_number:
                        row.serial.set(serial_number)
                    if ok:
                        self.flashed_now.append(slot)
                    self.write_log(f"Slot {slot}: {status}" + (f", serial {serial_number}" if serial_number else ""))
                    if not ok and self.plan:
                        if not messagebox.askyesno("Flash", f"Slot {slot} was not flashed. "
                                                            "Continue with the next slot?"):
                            self.plan = []
                    self.root.after(50, self.next_slot)
        except queue.Empty:
            pass
        self.root.after(100, self.poll_events)

    def finish(self):
        self.set_busy(False)
        self.update_key_status()
        if self.flashed_now:
            slots = ", ".join(str(slot) for slot in self.flashed_now)
            self.write_log(f"Done. Flashed slot {slots}.")
            if self.network:
                next_step = (f"Next: power the whole unit. The boards connect to WiFi "
                             f"'{self.network['ssid']}' by themselves.")
            else:
                next_step = ("Next: power the whole unit, join ONE board's setup AP and save the WiFi "
                             "and MQTT settings there. The other boards copy them.")
            messagebox.showinfo(
                "Done",
                f"Flashed slot {slots} of {self.unit_name()}.\n\n{next_step}\n\n"
                "Label each board with its slot name.")
        else:
            self.write_log("Nothing was flashed.")

    # --- Helpers -----------------------------------------------------------------

    def set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        for row in self.rows:
            row.button.configure(state=state)
            row.combo.configure(state="disabled" if busy else "readonly")
            row.name_entry.configure(state=state)
        for widget in (self.flash_all_button, self.save_button, self.unit_combo, self.port_combo):
            widget.configure(state=state)
        if busy:
            for widget in self.net_widgets:
                widget.configure(state="disabled")
        else:
            self.network_toggled()
        self.stop_button.configure(state="normal" if busy else "disabled")
        self.update_buttons()

    def update_buttons(self):
        can_edit = not self.busy
        self.add_button.configure(state="normal" if can_edit and len(self.rows) < MAX_SLOTS else "disabled")
        self.remove_button.configure(state="normal" if can_edit and len(self.rows) > 1 else "disabled")

    def write_log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        lines = int(self.log.index("end-1c").split(".")[0])
        if lines > 2000:
            self.log.delete("1.0", f"{lines - 2000}.0")
        self.log.see("end")
        self.log.configure(state="disabled")


def main():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if sys.platform == "win32" else "clam")
    except tk.TclError:
        pass
    FlasherApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
