"""VibScope look for the flasher window, after vibscope.tech.

White pages, a dark navy band, a blue accent, pale panels and thin rules;
IBM Plex Sans for text, IBM Plex Sans Condensed for headings, JetBrains Mono
for the logo and logs; square, uppercase buttons. The fonts ship with the
flasher (SIL Open Font License) and are loaded privately on Windows, so the
look is the same on every PC. Without them the window falls back to Segoe UI
and Consolas.
"""

import sys
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import ttk

# vibscope.tech design tokens
NAVY = "#0b2a45"
BLUE = "#1b5e94"
INK = "#12202b"
MUTED = "#51626f"
ON_NAVY = "#c5d5e3"
PALE = "#eaf0f5"
RULE = "#cfd8e0"
WHITE = "#ffffff"
NAVY_HOVER = "#123a5e"
BLUE_PRESSED = "#164d7a"
DISABLED = "#9aa7b2"
# Status colours (dark enough on white)
OK = "#1e7a4c"
WARN = "#8a5a00"
FAIL = "#a3302a"
FAIL_BG = "#fbeceb"

FONT_FILES = ("IBMPlexSans-Regular.ttf", "IBMPlexSans-SemiBold.ttf", "IBMPlexSansCondensed-SemiBold.ttf",
              "JetBrainsMono-Regular.ttf", "JetBrainsMono-Bold.ttf")


def font_dir():
    return Path(__file__).resolve().parent / "fonts"


def load_fonts():
    """Make the bundled fonts available to this process only (Windows).
    Call before the Tk root is created."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        add = ctypes.windll.gdi32.AddFontResourceExW
        for name in FONT_FILES:
            path = font_dir() / name
            if path.is_file():
                add(str(path), 0x10, 0)  # FR_PRIVATE: not installed, gone when the program exits
    except Exception:
        pass  # fall back to system fonts


class Fonts:
    def __init__(self, root):
        families = set(tkfont.families(root))

        def pick(*names):
            return next((name for name in names if name in families), names[-1])

        sans = pick("IBM Plex Sans", "Segoe UI", "Helvetica")
        sans_semi = pick("IBM Plex Sans SemiBold", sans)
        semi_weight = "normal" if sans_semi != sans else "bold"
        cond = pick("IBM Plex Sans Condensed SemiBold", "Segoe UI Semibold", sans_semi)
        cond_weight = "normal" if cond != sans_semi or semi_weight == "normal" else "bold"
        mono = pick("JetBrains Mono", "Consolas", "Courier New", "Courier")
        self.body = (sans, 10)
        self.small = (sans, 9)
        self.label = (sans_semi, 9, semi_weight)          # uppercase table heads, kickers
        self.strong = (sans_semi, 10, semi_weight)
        self.button = (sans_semi, 9, semi_weight)
        self.h1 = (cond, 20, cond_weight)
        self.h2 = (cond, 14, cond_weight)
        self.stat = (cond, 14, cond_weight)
        self.logo = (mono, 17, "bold")
        self.mono = (mono, 9)
        self.mono_small = (mono, 8)
        self.slot = (mono, 10, "bold")


def apply(root):
    """Configure ttk styles. Returns the Fonts in use."""
    fonts = Fonts(root)
    root.vs_mono = fonts.mono  # dialogs read this
    root.configure(background=WHITE)
    # Named default fonts, not "*Font" in the option database: that would
    # override every ttk style's font.
    for name, value in (("TkDefaultFont", fonts.body), ("TkTextFont", fonts.body),
                        ("TkMenuFont", fonts.body), ("TkFixedFont", fonts.mono)):
        try:
            family, size = value[0], value[1]
            tkfont.nametofont(name, root=root).configure(family=family, size=size)
        except tk.TclError:
            pass
    root.option_add("*TCombobox*Listbox.font", fonts.body)
    root.option_add("*TCombobox*Listbox.background", WHITE)
    root.option_add("*TCombobox*Listbox.foreground", INK)
    root.option_add("*TCombobox*Listbox.selectBackground", BLUE)
    root.option_add("*TCombobox*Listbox.selectForeground", WHITE)
    style = ttk.Style(root)
    style.theme_use("clam")  # fully stylable on every platform

    style.configure(".", background=WHITE, foreground=INK, font=fonts.body, bordercolor=RULE,
                    lightcolor=WHITE, darkcolor=WHITE, troughcolor=PALE, focuscolor=BLUE,
                    selectbackground=BLUE, selectforeground=WHITE, insertcolor=INK)
    style.map(".", foreground=[("disabled", DISABLED)])

    # Frames and labels
    style.configure("TFrame", background=WHITE)
    style.configure("Pale.TFrame", background=PALE)
    style.configure("Navy.TFrame", background=NAVY)
    style.configure("Rule.TFrame", background=RULE)
    style.configure("TLabel", background=WHITE, foreground=INK, font=fonts.body)
    style.configure("Muted.TLabel", foreground=MUTED, font=fonts.small)
    style.configure("Kicker.TLabel", foreground=BLUE, font=fonts.label)
    style.configure("H2.TLabel", foreground=NAVY, font=fonts.h2)
    style.configure("Head.TLabel", background=PALE, foreground=MUTED, font=fonts.label)
    style.configure("Slot.TLabel", foreground=NAVY, font=fonts.slot)
    style.configure("Logo.TLabel", foreground=NAVY, font=fonts.logo)
    style.configure("Product.TLabel", foreground=MUTED, font=fonts.label)
    style.configure("Stage.TLabel", foreground=NAVY, font=fonts.strong)
    style.configure("Banner.TLabel", background=FAIL_BG, foreground=FAIL, font=fonts.strong, padding=(14, 8))
    for name, colour in (("Idle", MUTED), ("Busy", BLUE), ("Ok", OK), ("Warn", WARN), ("Fail", FAIL)):
        style.configure(f"{name}.Status.TLabel", foreground=colour, font=fonts.strong)
    # Navy band
    style.configure("NavyKicker.TLabel", background=NAVY, foreground=ON_NAVY, font=fonts.label)
    style.configure("NavyTitle.TLabel", background=NAVY, foreground=WHITE, font=fonts.h1)
    style.configure("NavyText.TLabel", background=NAVY, foreground=ON_NAVY, font=fonts.body)
    style.configure("StepNumber.TLabel", background=NAVY, foreground=WHITE, font=fonts.slot)
    style.configure("StatValue.TLabel", background=NAVY, foreground=WHITE, font=fonts.stat)
    style.configure("StatLabel.TLabel", background=NAVY, foreground=ON_NAVY, font=fonts.small)
    style.configure("NavyRule.TFrame", background="#24435f")

    # Inputs: white field, thin rule border, blue when focused
    for widget in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(widget, fieldbackground=WHITE, foreground=INK, bordercolor=RULE,
                        lightcolor=WHITE, darkcolor=WHITE, padding=(6, 4), arrowcolor=NAVY,
                        background=WHITE)
        style.map(widget,
                  bordercolor=[("focus", BLUE), ("hover", "#9fb3c4")],
                  lightcolor=[("focus", BLUE)],
                  fieldbackground=[("readonly", WHITE), ("disabled", PALE)],
                  foreground=[("disabled", DISABLED)],
                  arrowcolor=[("disabled", DISABLED)])
    style.configure("TCheckbutton", background=WHITE, foreground=INK, indicatorcolor=WHITE,
                    indicatorbackground=WHITE, indicatormargin=(0, 0, 6, 0), focuscolor=WHITE)
    style.map("TCheckbutton", indicatorcolor=[("selected", BLUE), ("disabled", PALE)],
              background=[("active", WHITE)], foreground=[("disabled", DISABLED)])
    style.configure("Small.TCheckbutton", font=fonts.small)

    # Buttons: square, uppercase labels (the text is upper-cased by the window)
    common = dict(font=fonts.button, borderwidth=1, focusthickness=0, padding=(14, 7), anchor="center")
    style.configure("TButton", background=WHITE, foreground=NAVY, bordercolor=RULE,
                    lightcolor=WHITE, darkcolor=WHITE, **common)
    style.map("TButton",
              background=[("disabled", WHITE), ("pressed", PALE), ("active", PALE)],
              bordercolor=[("disabled", RULE), ("active", NAVY)],
              foreground=[("disabled", DISABLED)])
    style.configure("Primary.TButton", background=NAVY, foreground=WHITE, bordercolor=NAVY,
                    lightcolor=NAVY, darkcolor=NAVY, **dict(common, padding=(18, 9)))
    style.map("Primary.TButton",
              background=[("disabled", "#8a9aa8"), ("pressed", BLUE_PRESSED), ("active", NAVY_HOVER)],
              bordercolor=[("disabled", "#8a9aa8"), ("active", NAVY_HOVER)],
              lightcolor=[("disabled", "#8a9aa8"), ("active", NAVY_HOVER)],
              darkcolor=[("disabled", "#8a9aa8"), ("active", NAVY_HOVER)],
              foreground=[("disabled", "#e6ecf1")])
    style.configure("Small.TButton", font=fonts.button, padding=(10, 4), background=WHITE,
                    foreground=NAVY, bordercolor=RULE, lightcolor=WHITE, darkcolor=WHITE)
    style.map("Small.TButton",
              background=[("disabled", WHITE), ("pressed", PALE), ("active", PALE)],
              bordercolor=[("active", NAVY)], foreground=[("disabled", DISABLED)])
    style.configure("Link.TButton", font=fonts.small, padding=(4, 1), background=WHITE, foreground=BLUE,
                    bordercolor=WHITE, lightcolor=WHITE, darkcolor=WHITE)
    style.map("Link.TButton", foreground=[("active", NAVY), ("disabled", DISABLED)],
              background=[("active", WHITE)], bordercolor=[("active", WHITE)])

    # Progress and scrollbars
    style.configure("Horizontal.TProgressbar", troughcolor=PALE, background=BLUE, bordercolor=PALE,
                    lightcolor=BLUE, darkcolor=BLUE, thickness=8)
    style.configure("Vertical.TScrollbar", background=PALE, troughcolor=WHITE, bordercolor=WHITE,
                    lightcolor=PALE, darkcolor=PALE, arrowcolor=MUTED, gripcount=0)
    style.map("Vertical.TScrollbar", background=[("active", RULE)])
    return fonts
