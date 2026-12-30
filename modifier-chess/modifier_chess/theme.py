"""Light and dark looks for the desktop window, and remembering the choice.

Light is the platform's own ttk theme. Dark is a recoloured "clam", because the
native Windows theme ignores custom colours. ttk widgets follow the theme by
themselves; paint() covers the plain tk ones.
"""

from __future__ import annotations

import json
import os
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

DARK_THEME = "modifier-chess-dark"
BG, FIELD, BUTTON, HOVER, LINE = "#1f2023", "#2a2c30", "#34373c", "#42464d", "#4c5057"
TEXT, DIM, OFF, SELECT = "#e8e6e3", "#a9adb4", "#777b82", "#2f6fd6"

# Label styles for text that isn't in the normal colour: (light, dark)
LABELS = {"Muted.TLabel": ("#666", DIM), "Mods.TLabel": ("#555", "#b9bdc4"),
          "Error.TLabel": ("#c0392b", "#ff8a7a"), "Info.TLabel": ("#1f5f99", "#8dbdf0")}


def settings_file() -> Path:
    if sys.platform.startswith("win") and os.environ.get("APPDATA"):
        base = Path(os.environ["APPDATA"])
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "modifier-chess" / "settings.json"


def load_dark() -> bool:
    try:
        return json.loads(settings_file().read_text("utf-8")).get("theme") == "dark"
    except (OSError, ValueError, AttributeError):
        return False


def save_dark(dark: bool) -> None:
    try:
        path = settings_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"theme": "dark" if dark else "light"}), "utf-8")
    except OSError:
        pass  # the choice just won't be remembered


class Theme:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.style = ttk.Style(root)
        self.light_theme = self.style.theme_use()
        self._create_dark()
        self.dark = load_dark()
        self.apply()

    def toggle(self) -> None:
        self.dark = not self.dark
        save_dark(self.dark)
        self.apply()

    def apply(self) -> None:
        self.style.theme_use(DARK_THEME if self.dark else self.light_theme)
        for name, colors in LABELS.items():
            self.style.configure(name, foreground=colors[self.dark])
        self.root.configure(bg=self.background())
        self.paint(self.root)
        self.root.after_idle(self._title_bar)

    def background(self) -> str:
        return self.style.lookup("TFrame", "background") or "#dcdad5"

    def paint(self, widget: tk.Misc) -> None:
        """Recolour the list boxes in `widget`, including combobox drop-downs."""
        if isinstance(widget, tk.Listbox):
            self._paint_list(str(widget))
        elif isinstance(widget, ttk.Combobox):
            popdown = widget.tk.call("ttk::combobox::PopdownWindow", str(widget))
            self._paint_list(f"{popdown}.f.l")
        for child in widget.winfo_children():
            self.paint(child)

    def _paint_list(self, path: str) -> None:
        dark = {"-background": FIELD, "-foreground": TEXT, "-selectbackground": SELECT,
                "-selectforeground": "white", "-highlightbackground": LINE,
                "-highlightcolor": SELECT}
        call = self.root.tk.call
        for option, value in dark.items():
            if not self.dark:
                value = call(path, "configure", option)[3]  # the platform's default
            call(path, "configure", option, value)

    def _title_bar(self) -> None:
        if not sys.platform.startswith("win"):
            return
        try:
            import ctypes
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            value = ctypes.c_int(int(self.dark))
            # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE; older Windows versions just refuse it.
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), 20, ctypes.byref(value), ctypes.sizeof(value))
        except (AttributeError, OSError, tk.TclError):
            pass

    def _create_dark(self) -> None:
        if DARK_THEME in self.style.theme_names():
            return
        # A child theme inherits clam's shapes but not its spacing, so that is set here too.
        edges = {"bordercolor": LINE, "lightcolor": BUTTON, "darkcolor": BUTTON}
        flat = {"bordercolor": LINE, "lightcolor": FIELD, "darkcolor": FIELD}
        field = {"fieldbackground": FIELD, "foreground": TEXT, "insertcolor": TEXT,
                 "arrowcolor": TEXT, "background": BUTTON, "padding": 1, **flat}
        field_map = {"fieldbackground": [("disabled", BG), ("readonly", FIELD)],
                     "foreground": [("disabled", OFF)], "arrowcolor": [("disabled", OFF)],
                     "background": [("disabled", BG), ("active", HOVER)],
                     "bordercolor": [("focus", SELECT)],
                     "selectbackground": [("readonly", FIELD)],
                     "selectforeground": [("readonly", TEXT)]}
        tick = {"configure": {"indicatorbackground": FIELD, "indicatorforeground": TEXT,
                              "upperbordercolor": DIM, "lowerbordercolor": DIM,
                              "indicatormargin": (1, 1, 4, 1), "padding": 2},
                "map": {"background": [("active", BUTTON)], "foreground": [("disabled", OFF)],
                        "upperbordercolor": [("disabled", LINE)],
                        "lowerbordercolor": [("disabled", LINE)],
                        "indicatorbackground": [("disabled", BG), ("selected", SELECT)],
                        "indicatorforeground": [("disabled", OFF), ("selected", "white")]}}
        self.style.theme_create(DARK_THEME, parent="clam", settings={
            ".": {"configure": {"background": BG, "foreground": TEXT, "troughcolor": FIELD,
                                "selectbackground": SELECT, "selectforeground": "white",
                                "focuscolor": DIM, **edges}},
            "TButton": {"configure": {"background": BUTTON, "anchor": "center", "width": -11,
                                      "padding": 5, "relief": "raised"},
                        "map": {"background": [("disabled", BG), ("active", HOVER)],
                                "foreground": [("disabled", OFF)]}},
            "TLabelframe": {"configure": {"bordercolor": LINE, "lightcolor": BG, "darkcolor": BG,
                                          "borderwidth": 2, "relief": "raised"}},
            "TEntry": {"configure": field, "map": field_map},
            "TCombobox": {"configure": field, "map": field_map},
            "TCheckbutton": tick, "TRadiobutton": tick,
            "Horizontal.TScale": {"configure": {"background": DIM, "troughcolor": FIELD,
                                                "bordercolor": LINE, "lightcolor": DIM,
                                                "darkcolor": DIM, "gripcount": 0}},
        })
