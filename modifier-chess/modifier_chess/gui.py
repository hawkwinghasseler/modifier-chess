"""Tkinter desktop client for Modifier Chess."""

from __future__ import annotations

import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Dict, Optional, Tuple

from .bot import LEVEL_LABELS, start_bot
from . import position
from .engine import BLACK, STANDARD_POSITION, WHITE, valid_position
from .net import (DEFAULT_PORT, Beacon, Discovery, NetClient, beacon_payload,
                  local_ip, read_address)
from .replay import FULL, Replay
from .server import (MODIFIER_KEYS, MODIFIER_LABELS, NO_CHECK_KEYS, GameServer, needs_setup,
                     normalize_modifiers, ruleset_keys)
from .theme import Theme
from . import saves, upnp

SQ = 72
MARGIN = 22
PALETTE_W = 96
LIGHT, DARK = "#eed8b5", "#b48963"
SEL_COLOR = "#f6f669"
LAST_COLOR = "#cdd26a"
CHECK_COLOR = "#e35b5b"
MARKER_BG = "#2f6fd6"
FOG_LIGHT, FOG_DARK = "#5b6470", "#4a525d"

FILLED = {"K": "♚", "Q": "♛", "R": "♜", "B": "♝", "N": "♞", "P": "♟"}
HOLLOW = {"K": "♔", "Q": "♕", "R": "♖", "B": "♗", "N": "♘", "P": "♙"}
KIND_NAMES = {"K": "King", "Q": "Queen", "R": "Rook", "B": "Bishop", "N": "Knight", "P": "Pawn"}
MARKER_KINDS = ("Q", "R", "B", "N", "K", "P")

if sys.platform.startswith("win"):
    GLYPH_FONT = "Segoe UI Symbol"
elif sys.platform == "darwin":
    GLYPH_FONT = "Apple Symbols"
else:
    GLYPH_FONT = "DejaVu Sans"


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title("Modifier Chess")
        self.theme = Theme(root)
        root.protocol("WM_DELETE_WINDOW", self.quit)
        self.server: Optional[GameServer] = None
        self.bot = None  # the computer opponent, if there is one
        self.beacon: Optional[Beacon] = None
        self.client: Optional[NetClient] = None
        self.discovery = Discovery()
        self.connect_results: "queue.Queue" = queue.Queue()
        self.upnp_results: "queue.Queue" = queue.Queue()
        self.mapping: Optional[upnp.PortMapping] = None
        self.net_info = ""
        self.external = ""  # the link for the internet, once the router let us open the port
        self.frame: Optional[tk.Widget] = None
        self.position = STANDARD_POSITION  # the custom one, kept here so it survives a game
        self.show_menu()
        self.root.after(30, self.poll)

    # ------------------------------------------------------------ lifecycle
    def quit(self) -> None:
        mapping = self.mapping
        self.leave_game()
        if mapping:
            mapping.close()  # remove the router rule before exiting
        self.discovery.stop()
        self.root.destroy()

    def leave_game(self) -> None:
        self.net_info = self.external = ""
        if self.mapping:
            mapping, self.mapping = self.mapping, None
            threading.Thread(target=mapping.close, daemon=True).start()
        if self.client:
            self.client.close()
            self.client = None
        if self.beacon:
            self.beacon.stop()
            self.beacon = None
        if self.bot:
            self.bot.close()
            self.bot = None
        if self.server:
            self.server.stop()
            self.server = None

    def set_frame(self, frame: tk.Widget) -> None:
        if self.frame is not None:
            self.frame.destroy()
        self.frame = frame
        self.theme.paint(frame)
        frame.pack(fill="both", expand=True)

    def show_menu(self) -> None:
        self.leave_game()
        self.set_frame(MenuFrame(self.root, self))

    def poll(self) -> None:
        try:
            while True:
                kind, payload = self.connect_results.get_nowait()
                if kind == "ok":
                    client, hello = payload
                    self.client = client
                    self.set_frame(GameFrame(self.root, self, hello["type"] == "spectate"))
                    client.send(hello)
                else:
                    if isinstance(self.frame, MenuFrame):
                        self.frame.set_busy(False)
                    messagebox.showerror("Could not connect", payload)
        except queue.Empty:
            pass
        try:
            while True:
                server, mapping, text = self.upnp_results.get_nowait()
                if server is not self.server:  # host left meanwhile
                    if mapping:
                        threading.Thread(target=mapping.close, daemon=True).start()
                    continue
                self.mapping = mapping
                self.net_info = text
                if mapping and mapping.external_ip and not upnp.is_private_ip(mapping.external_ip):
                    self.external = f"http://{mapping.external_ip}:{mapping.port}"
                if isinstance(self.frame, GameFrame):
                    self.frame.show_net_info()
        except queue.Empty:
            pass
        try:
            while self.client and isinstance(self.frame, GameFrame):
                self.frame.handle(self.client.inbox.get_nowait())
        except queue.Empty:
            pass
        self.root.after(30, self.poll)

    # ------------------------------------------------------- host / join
    def host(self, name: str, port: int, color: str, mods: dict, use_upnp: bool = True,
             allow_spectators: bool = False, computer: Optional[str] = None) -> None:
        """`computer`: difficulty level of a computer opponent, or None for a person."""
        private = computer is not None and not allow_spectators  # nobody else can join
        try:
            self.server = GameServer(0 if private else port, mods, color,
                                     bind="127.0.0.1" if private else "0.0.0.0",
                                     allow_spectators=allow_spectators)
            if computer:
                self.bot = start_bot(self.server.port, computer)
        except OSError as e:
            messagebox.showerror("Could not host", f"Could not listen on port {port}:\n{e}")
            return
        if not private:
            title, port = name or "Modifier Chess", self.server.port
            self.beacon = beacon = Beacon(title, port, watch=allow_spectators,
                                          full=computer is not None)

            def on_full() -> None:
                if allow_spectators:  # stay listed so people can come and watch
                    beacon.payload = beacon_payload(title, port, watch=True, full=True)
                else:
                    beacon.stop()

            self.server.on_full = on_full
        if use_upnp and not private:
            self.net_info = "Opening the port on your router (UPnP)..."
            self._open_port_async(self.server)
        hello = {"type": "hello", "name": name, "token": self.server.host_token}
        self._connect_async("127.0.0.1", self.server.port, hello)

    def _open_port_async(self, server: GameServer) -> None:
        port = server.port

        def work() -> None:
            try:
                m = upnp.open_port(port)
            except upnp.UPnPError as e:
                self.upnp_results.put((server, None,
                    f"Internet play: automatic port opening failed: {e}. Players on your "
                    f"network can still join. For internet play use Tailscale, or forward "
                    f"TCP port {port} on your router."))
                return
            if not m.external_ip:
                text = (f"Internet play: port {port} is open on your router, but it didn't report "
                        f"your public IP. Look it up (search 'what is my IP') and share it with port {port}.")
            elif upnp.is_private_ip(m.external_ip):
                text = (f"Internet play: your router opened port {port}, but its outside address "
                        f"({m.external_ip}) is private, so your internet provider blocks incoming "
                        f"connections. Use Tailscale for internet play.")
            else:
                text = (f"Internet play: port opened automatically. Friends outside your network "
                        f"can join at {m.external_ip} port {port}, or open "
                        f"http://{m.external_ip}:{port} in a browser.")
            self.upnp_results.put((server, m, text))

        threading.Thread(target=work, daemon=True).start()

    def join(self, name: str, ip: str, port: int, watch: bool = False) -> None:
        self._connect_async(ip, port, {"type": "spectate" if watch else "hello", "name": name})

    def _connect_async(self, ip: str, port: int, hello: dict) -> None:
        if isinstance(self.frame, MenuFrame):
            self.frame.set_busy(True)

        def work() -> None:
            client = NetClient()
            try:
                client.connect(ip, port)
            except OSError as e:
                self.connect_results.put(("err", f"Could not reach {ip}:{port}\n{e}"))
                return
            self.connect_results.put(("ok", (client, hello)))

        threading.Thread(target=work, daemon=True).start()


    # ------------------------------------------------------------- files
    def save_file(self, kind: str, text: str, name: str = "") -> Optional[str]:
        """Ask where to save a ruleset or replay. Returns the name it got."""
        ext = saves.EXTENSIONS[kind]
        path = filedialog.asksaveasfilename(
            parent=self.root, title=f"Save {kind}", initialfile=name, defaultextension=ext,
            filetypes=[(f"Modifier Chess {kind}", "*" + ext)])
        if not path:
            return None
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as e:
            messagebox.showerror("Could not save", f"The {kind} was not saved:\n{e.strerror or e}")
            return None
        return os.path.basename(path)

    def open_file(self, kind: str) -> None:
        """Ask for a file and open it from the menu. Either kind of file will do."""
        kinds = sorted(saves.EXTENSIONS, key=lambda k: k != kind)
        path = filedialog.askopenfilename(
            parent=self.root, title=f"Open {kind}",
            filetypes=[(f"Modifier Chess {k}", "*" + saves.EXTENSIONS[k]) for k in kinds]
            + [("All files", "*")])
        if not path or not isinstance(self.frame, MenuFrame):
            return  # cancelled, or a game began in the meantime
        try:
            with open(path, "rb") as f:
                got = saves.load(f.read(saves.MAX_FILE + 1))
        except (OSError, ValueError) as e:
            messagebox.showerror("Could not open", getattr(e, "strerror", None) or str(e))
            return
        if got["kind"] == saves.REPLAY:
            self.set_frame(GameFrame(self.root, self, True, got))
        else:
            self.frame.use_ruleset(got, os.path.basename(path))


# ======================================================= starting positions
START_SQ = 52


class PositionBoard(tk.Canvas):
    """A small board showing a starting position from White's side, or `view`'s.
    With an `editor` it can be changed."""

    def __init__(self, master: tk.Misc, position: str, view: str = WHITE, editor=None) -> None:
        super().__init__(master, width=8 * START_SQ, height=8 * START_SQ, highlightthickness=0)
        self.position, self.view, self.editor = position, view, editor
        self.drag: Optional[tuple] = None  # (index picked up, x, y, has it moved?)
        if editor:
            self.bind("<ButtonPress-1>", self.on_press)
            self.bind("<B1-Motion>", self.on_motion)
            self.bind("<ButtonRelease-1>", self.on_release)
            for button in ("<ButtonPress-3>", "<ButtonPress-2>"):
                self.bind(button, lambda e: self.place(self.index_at(e), "."))
        self.redraw()

    def index_at(self, e) -> Optional[int]:
        col, row = e.x // START_SQ, e.y // START_SQ
        if not (0 <= col < 8 and 0 <= row < 8):
            return None
        return (7 - row) * 8 + col if self.view == WHITE else row * 8 + 7 - col

    def corner(self, i: int) -> Tuple[int, int]:
        f, r = i % 8, i // 8
        col, row = (f, 7 - r) if self.view == WHITE else (7 - f, r)
        return col * START_SQ, row * START_SQ

    def redraw(self) -> None:
        self.delete("all")
        for i in range(64):
            x, y = self.corner(i)
            self.create_rectangle(x, y, x + START_SQ, y + START_SQ, outline="",
                                  fill=LIGHT if (i % 8 + i // 8) % 2 else DARK)
        moving = self.drag if self.drag and self.drag[3] else None
        for i, char in enumerate(self.position):
            if char != "." and not (moving and moving[0] == i):
                x, y = self.corner(i)
                self.draw_char(char, x + START_SQ // 2, y + START_SQ // 2)
        if moving:
            self.draw_char(self.position[moving[0]], moving[1], moving[2])

    def draw_char(self, char: str, x: int, y: int) -> None:
        font, kind = (GLYPH_FONT, int(START_SQ * 0.62)), char.upper()
        if char == kind:  # White
            self.create_text(x, y + 1, text=FILLED[kind], fill="#fbfbfb", font=font)
            self.create_text(x, y + 1, text=HOLLOW[kind], fill="#111", font=font)
        else:
            self.create_text(x, y + 1, text=FILLED[kind], fill="#151515", font=font)

    def change(self, new: str) -> None:
        self.position = new
        self.redraw()
        self.editor.refresh()

    def place(self, i: Optional[int], char: Optional[str]) -> None:
        if i is not None and char:
            self.change(position.place(self.position, i, char, self.editor.mirror.get()))

    def on_press(self, e) -> None:
        i = self.index_at(e)
        if i is not None:
            self.drag = (i, e.x, e.y, False)

    def on_motion(self, e) -> None:
        if not self.drag:
            return
        i, x, y, moved = self.drag
        if self.position[i] != "." and (moved or abs(e.x - x) + abs(e.y - y) > 6):
            self.drag = (i, e.x, e.y, True)
            self.redraw()

    def on_release(self, e) -> None:
        drag, self.drag = self.drag, None
        if not drag:
            return
        to = self.index_at(e)
        if not drag[3]:
            self.place(drag[0], self.editor.char())
        elif to is None or to == drag[0]:
            self.redraw()
        else:
            self.change(position.move(self.position, drag[0], to, self.editor.mirror.get()))


class PositionEditor(tk.Toplevel):
    """Lets the host choose the starting pieces and where they stand."""

    def __init__(self, master: tk.Misc, start: str, mods: dict, done) -> None:
        super().__init__(master, bg=ttk.Style().lookup("TFrame", "background"))
        self.title("Starting pieces")
        self.resizable(False, False)
        self.transient(master.winfo_toplevel())
        self.mods, self.done = mods, done
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Pick a piece, then click squares to place it. Drag to move or swap "
                             "pieces, right-click to remove one.").pack(anchor="w", pady=(0, 8))
        self.kind = tk.StringVar(self, value="-")
        self.side = tk.StringVar(self, value=WHITE)
        self.mirror = tk.BooleanVar(self, value=position.mirrored(start, WHITE) == start)
        self.board = PositionBoard(body, start, editor=self)
        self.board.pack()
        sides = ttk.Frame(body)
        sides.pack(anchor="w", pady=(8, 0))
        for text, c in (("White", WHITE), ("Black", BLACK)):
            ttk.Radiobutton(sides, text=text, value=c, variable=self.side).pack(side="left", padx=(0, 6))
        ttk.Checkbutton(sides, text="Mirror: both sides get the same pieces", variable=self.mirror,
                        command=self.toggle_mirror).pack(side="left", padx=(12, 0))
        kinds = ttk.Frame(body)
        kinds.pack(anchor="w", pady=(4, 0))
        for k in MARKER_KINDS + (".",):
            ttk.Radiobutton(kinds, text=KIND_NAMES.get(k, "Remove"), value=k,
                            variable=self.kind).pack(side="left", padx=(0, 6))
        presets = ttk.Frame(body)
        presets.pack(anchor="w", pady=(10, 0))
        for name in position.PRESETS:
            ttk.Button(presets, text=name, width=8, command=lambda n=name: self.use_preset(n)).pack(
                side="left", padx=(0, 4))
        # Always the same height, so that the window doesn't jump about.
        self.info = tk.StringVar(self)
        info = ttk.Frame(body, height=96, width=8 * START_SQ)
        info.pack(fill="x", pady=(8, 0))
        info.pack_propagate(False)
        ttk.Label(info, textvariable=self.info, wraplength=500, justify="left").pack(anchor="nw")
        buttons = ttk.Frame(body)
        buttons.pack(anchor="e", pady=(8, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right")
        self.ok = ttk.Button(buttons, text="Use this", command=self.finish)
        self.ok.pack(side="right", padx=(0, 6))
        self.bind("<Escape>", lambda e: self.destroy())
        self.refresh()
        self.wait_visibility()
        self.grab_set()

    def char(self) -> Optional[str]:
        """What a click places: a piece, "." to clear the square, or None."""
        kind = self.kind.get()
        return None if kind == "-" else position.side_char(self.side.get(), kind)

    def toggle_mirror(self) -> None:
        if self.mirror.get():
            self.board.change(position.mirrored(self.board.position, self.side.get()))

    def use_preset(self, name: str) -> None:
        self.board.change(position.use_preset(self.board.position, name, self.side.get(),
                                              self.mirror.get()))

    def refresh(self) -> None:
        now = self.board.position
        self.info.set(f"White: {position.describe(now, WHITE)}.\n"
                      f"Black: {position.describe(now, BLACK)}.\n" + position.remark(now, self.mods))
        self.ok.state(["!disabled" if valid_position(now) else "disabled"])

    def finish(self) -> None:
        self.done(self.board.position)
        self.destroy()


class PositionViewer(tk.Toplevel):
    """Shows the starting position during a game."""

    def __init__(self, master: tk.Misc, start: str, view: str, text: str) -> None:
        super().__init__(master, bg=ttk.Style().lookup("TFrame", "background"))
        self.title("Starting pieces")
        self.resizable(False, False)
        self.transient(master.winfo_toplevel())
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        PositionBoard(body, start, view).pack()
        ttk.Label(body, text=text, justify="left", wraplength=8 * START_SQ).pack(anchor="w", pady=8)
        ttk.Button(body, text="Close", command=self.destroy).pack(anchor="e")
        self.bind("<Escape>", lambda e: self.destroy())


# ===================================================================== menu
# Lobby wording: (modifier, text, indented). None is a note between the checkboxes.
MOD_ROWS = (
    ("hide_opponent", "You can't see the identity of your opponent's pieces", False),
    ("hide_own", "You can't see the identity of your own pieces", False),
    (None, "Hidden pieces look like pawns, and there is no check:\n"
           "capture the king to win. Unlocks:", True),
    ("markers", "Guess markers (drag a marker onto a piece)", True),
    ("auto_reveal", "Auto-reveal (shown as the weakest piece that\n"
                    "could have made every move so far)", True),
    ("custom_start", "Custom starting pieces, placed where you like\n"
                     "(a random arrangement shuffles these pieces instead)", False),
    ("last_king", "Last king standing: with several kings, only the last one\n"
                  "can be put in check or lose the game (otherwise any can)", True),
    ("rearrange", "Free rearrangement on your half before the match", False),
    ("random_white", "White's pieces are randomly arranged", False),
    ("random_black", "Black's pieces are randomly arranged", False),
    ("fog_of_war", "Fog of war: you only see squares next to your pieces\n"
                   "(no check; capture the king to win)", False),
    ("secret_king", "Secret King: secretly pick which of your pieces is your\n"
                    "real king; only losing that piece loses the game", False),
    ("delayed_reveal", "Delayed reveal: you only see your opponent's move after\n"
                       "you've made your next one (no check; capture the king to win)", False),
    ("knightmare", "Knightmare: every piece can also move like a knight", False),
    ("saddles", "Saddles: a piece can move onto a friendly knight and ride it,\n"
                "gaining the knight's moves", False),
    ("energetic", "Energetic: pawns can always move two squares forward", False),
    ("charge", "Charge!: pawns can also capture straight ahead", False),
    ("skinwalker", "Skinwalker: capturing turns a piece into what it captured", False),
    ("three_strikes", "Three strikes: a third impossible move costs you the turn", False),
)
# With a ruleset for each side, these rows read differently.
SPLIT_TEXT = {
    None: "Hidden pieces look like pawns, and that player isn't told\n"
          "about check: their king can be captured. Unlocks:",
    "random_white": "Your pieces are randomly arranged",
    "fog_of_war": "Fog of war: you only see squares next to your pieces\n"
                  "(you aren't told about check, and your king can be captured)",
    "delayed_reveal": "Delayed reveal: you only see your opponent's move after you've\n"
                      "made your next one (no check warnings; your king can be captured)",
}


class MenuFrame(ttk.Frame):
    def __init__(self, master: tk.Misc, app: App) -> None:
        super().__init__(master, padding=16)
        self.app = app
        ttk.Label(self, text="Modifier Chess", font=("TkDefaultFont", 20, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w")
        self.theme_btn = ttk.Button(self, command=self.toggle_theme)
        self.theme_btn.grid(row=0, column=1, sticky="e")
        self.name_theme_btn()
        ttk.Label(self, text="Serverless chess with optional rule modifiers. "
                             "One player hosts, the other joins by IP or from the LAN list. "
                             "Others can watch if the host allows it.\n"
                             "You can also play against the computer.").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(0, 10))

        nf = ttk.Frame(self)
        nf.grid(row=2, column=0, columnspan=2, sticky="w", pady=(0, 10))
        ttk.Label(nf, text="Your name:").pack(side="left")
        self.name = tk.StringVar(value="Player")
        ttk.Entry(nf, textvariable=self.name, width=20).pack(side="left", padx=6)

        # ---- host
        host = ttk.LabelFrame(self, text="Host a game", padding=10)
        host.grid(row=3, column=0, rowspan=3, sticky="nsew", padx=(0, 8))
        r = 0
        ttk.Label(host, text="Opponent:").grid(row=r, column=0, sticky="w")
        self.opponent = tk.StringVar(value="person")
        of = ttk.Frame(host)
        of.grid(row=r, column=1, sticky="w")
        for label, val in (("Another person", "person"), ("Computer", "computer")):
            ttk.Radiobutton(of, text=label, value=val, variable=self.opponent,
                            command=self.refresh_opponent).pack(side="left")
        self.level = tk.StringVar(value=LEVEL_LABELS["medium"])
        self.level_box = ttk.Combobox(of, textvariable=self.level, width=8, state="readonly",
                                      values=list(LEVEL_LABELS.values()))
        self.level_box.pack(side="left", padx=(6, 0))
        r += 1
        ttk.Label(host, text="Port:").grid(row=r, column=0, sticky="w")
        self.host_port = tk.StringVar(value=str(DEFAULT_PORT))
        self.port_box = ttk.Entry(host, textvariable=self.host_port, width=8)
        self.port_box.grid(row=r, column=1, sticky="w")
        r += 1
        ttk.Label(host, text="Play as:").grid(row=r, column=0, sticky="w")
        self.color = tk.StringVar(value=WHITE)
        cf = ttk.Frame(host)
        cf.grid(row=r, column=1, sticky="w")
        for label, val in (("White", WHITE), ("Black", BLACK), ("Random", "random")):
            ttk.Radiobutton(cf, text=label, value=val, variable=self.color).pack(side="left")
        r += 1
        # One ruleset for each colour. While both sides play by the same rules,
        # only White's is shown and it counts for both.
        self.mods = {c: {k: tk.BooleanVar(value=False) for k in MODIFIER_KEYS}
                     for c in (WHITE, BLACK)}
        self.mods[BLACK]["custom_start"] = self.mods[WHITE]["custom_start"]  # always for both
        self.split = tk.BooleanVar(value=False)
        mh = ttk.Frame(host)
        mh.grid(row=r, column=0, columnspan=2, sticky="ew", pady=(10, 2))
        ttk.Label(mh, text="Modifiers", font=("TkDefaultFont", 10, "bold")).pack(side="left")
        ttk.Checkbutton(mh, text="Different rules for White and Black", variable=self.split,
                        command=self.toggle_split).pack(side="right")
        r += 1
        self.mods_frame = ttk.Frame(host)
        self.mods_frame.grid(row=r, column=0, columnspan=2, sticky="ew")
        r += 1
        self.spectators = tk.BooleanVar(value=False)
        ttk.Checkbutton(host, text="Allow spectators (they see everything, including hidden pieces)",
                        variable=self.spectators, command=self.refresh_opponent).grid(row=r, column=0, columnspan=2, sticky="w",
                                                       pady=(10, 0))
        r += 1
        self.use_upnp = tk.BooleanVar(value=True)
        self.upnp_box = ttk.Checkbutton(host, text="Open the port on my router automatically (UPnP)",
                                        variable=self.use_upnp)
        self.upnp_box.grid(row=r, column=0, columnspan=2, sticky="w")
        r += 1
        self.host_btn = ttk.Button(host, text="Host game", command=self.do_host)
        self.host_btn.grid(row=r, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        r += 1
        ttk.Label(host, text=f"Your LAN address: {local_ip()}", style="Muted.TLabel").grid(
            row=r, column=0, columnspan=2, sticky="w", pady=(6, 0))

        # ---- join
        join = ttk.LabelFrame(self, text="Join a game", padding=10)
        join.grid(row=3, column=1, sticky="nsew")
        ttk.Label(join, text="Host IP:").grid(row=0, column=0, sticky="w")
        self.ip = tk.StringVar(value="")
        ttk.Entry(join, textvariable=self.ip, width=18).grid(row=0, column=1, sticky="w")
        ttk.Label(join, text="Port:").grid(row=1, column=0, sticky="w")
        self.join_port = tk.StringVar(value=str(DEFAULT_PORT))
        ttk.Entry(join, textvariable=self.join_port, width=8).grid(row=1, column=1, sticky="w")
        jf = ttk.Frame(join)
        jf.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 12))
        self.join_btn = ttk.Button(jf, text="Join", command=self.do_join)
        self.join_btn.pack(side="left", fill="x", expand=True)
        self.watch_btn = ttk.Button(jf, text="Watch", command=lambda: self.do_join(watch=True))
        self.watch_btn.pack(side="left", fill="x", expand=True, padx=(6, 0))
        ttk.Label(join, text="Games on your network (double-click to join or watch):").grid(
            row=3, column=0, columnspan=2, sticky="w")
        self.lan = tk.Listbox(join, height=10, width=36)
        self.lan.grid(row=4, column=0, columnspan=2, sticky="nsew")
        self.lan.bind("<<ListboxSelect>>", self.pick_from_list)
        self.lan.bind("<Double-Button-1>", self.join_from_list)
        self.lan_status = ttk.Label(join, text="", style="Muted.TLabel")
        self.lan_status.grid(row=5, column=0, columnspan=2, sticky="w")
        self.lan_games = []

        # ---- files
        rf = ttk.LabelFrame(self, text="Rulesets", padding=10)
        rf.grid(row=4, column=1, sticky="new", pady=(8, 0))
        ttk.Label(rf, text="Keep the modifiers you ticked on the left for another\n"
                           "game, or load ones that you or a friend saved.",
                  justify="left").pack(anchor="w", pady=(0, 6))
        self.ruleset_lbl = ttk.Label(rf, text="", style="Muted.TLabel", wraplength=300)
        self.ruleset_lbl.pack(side="bottom", anchor="w", pady=(6, 0))
        ttk.Button(rf, text="Save ruleset...", command=self.save_ruleset).pack(
            side="left", fill="x", expand=True, padx=(0, 6))
        ttk.Button(rf, text="Load ruleset...", command=lambda: app.open_file(saves.RULESET)).pack(
            side="left", fill="x", expand=True)
        pf = ttk.LabelFrame(self, text="Replays", padding=10)
        pf.grid(row=5, column=1, sticky="new", pady=(8, 0))
        ttk.Label(pf, text="When a game ends, press Save replay to keep it.").pack(
            anchor="w", pady=(0, 6))
        self.replay_btn = ttk.Button(pf, text="Open replay...",
                                     command=lambda: app.open_file(saves.REPLAY))
        self.replay_btn.pack(fill="x")
        self.columnconfigure(0, weight=1)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(5, weight=1)
        self.build_mods()
        self.refresh_opponent()
        self.refresh_lan()

    def toggle_theme(self) -> None:
        self.app.theme.toggle()
        self.name_theme_btn()

    def name_theme_btn(self) -> None:
        self.theme_btn.config(text="Light mode" if self.app.theme.dark else "Dark mode")

    def refresh_opponent(self) -> None:
        computer = self.opponent.get() == "computer"
        self.level_box.state(["!disabled" if computer else "disabled"])
        alone = computer and not self.spectators.get()  # no connections from outside
        for w in (self.port_box, self.upnp_box):
            w.state(["disabled" if alone else "!disabled"])
        self.host_btn.config(text="Play" if computer else "Host game")

    def build_mods(self) -> None:
        """Draw the modifier list: one checkbox each, or a White and a Black one."""
        frame, split = self.mods_frame, self.split.get()
        for w in frame.winfo_children():
            w.destroy()
        self.mod_boxes: Dict[Tuple[str, str], ttk.Checkbutton] = {}
        if split:
            for col, side in enumerate(("White", "Black")):
                ttk.Label(frame, text=side).grid(row=0, column=col, padx=(0, 10))
        for row, (key, text, indented) in enumerate(MOD_ROWS, start=1):
            if split and key == "random_black":
                continue  # shares a row with random_white
            if split:
                text = SPLIT_TEXT.get(key, text)
            pad = (24 if indented else 0, 0)
            if key is None or split:
                ttk.Label(frame, text=text, style="TLabel" if key else "Muted.TLabel").grid(
                    row=row, column=2 if split else 0, sticky="w", padx=pad, pady=1)
            if key is None:
                continue
            for col, c in enumerate((WHITE, BLACK) if split else (WHITE,)):
                k = "random_black" if split and key == "random_white" and c == BLACK else key
                cb = ttk.Checkbutton(frame, text="" if split else text, variable=self.mods[c][k],
                                     command=self.refresh_mods)
                cb.grid(row=row, column=col, sticky="" if split else "w",
                        padx=(0, 10) if split else pad)
                self.mod_boxes[c, k] = cb
            if key == "custom_start":  # one position for both sides, so one checkbox
                if split:
                    frame.grid_slaves(row=row, column=1)[0].destroy()
                    frame.grid_slaves(row=row, column=0)[0].grid(columnspan=2)
                    del self.mod_boxes[BLACK, key]
                self.mod_boxes[WHITE, key].config(command=self.toggle_start)
                self.edit_btn = ttk.Button(frame, text="Edit...", width=8, command=self.edit_start)
                self.edit_btn.grid(row=row, column=3 if split else 1, sticky="e", padx=(8, 0))
        self.refresh_mods()

    def rulesets(self) -> dict:
        """The chosen rules in the form that GameServer takes."""
        rules = {c: {k: v.get() for k, v in m.items()} for c, m in self.mods.items()}
        return {**(rules if self.split.get() else rules[WHITE]), "position": self.app.position}

    def toggle_start(self) -> None:
        self.refresh_mods()
        # The standard position would change nothing, so go straight to the editor.
        if self.mods[WHITE]["custom_start"].get() and self.app.position == STANDARD_POSITION:
            self.edit_start()

    def edit_start(self) -> None:
        def done(start: str) -> None:
            self.app.position = start

        PositionEditor(self, self.app.position, self.rulesets(), done)

    def toggle_split(self) -> None:
        white, black = self.mods[WHITE], self.mods[BLACK]
        if self.split.get():  # start from what both sides had
            for k in MODIFIER_KEYS:
                black[k].set(white[k].get())
        else:  # keep White's rules for both, but each side's own shuffle
            white["random_black"].set(black["random_black"].get())
        self.build_mods()

    def refresh_mods(self) -> None:
        for c, mods in self.mods.items():
            on = normalize_modifiers({k: v.get() for k, v in mods.items()})
            for k, var in mods.items():
                var.set(on[k])
                if (c, k) in self.mod_boxes:
                    can = normalize_modifiers({**on, k: True})[k]
                    self.mod_boxes[c, k].state(["!disabled" if can else "disabled"])
        self.edit_btn.state(["!disabled" if self.mods[WHITE]["custom_start"].get() else "disabled"])

    def destroy(self) -> None:
        if getattr(self, "_lan_after", None):
            self.after_cancel(self._lan_after)
        super().destroy()

    def refresh_lan(self) -> None:
        games = self.app.discovery.current()
        if games != self.lan_games:
            self.lan_games = games
            sel = self.lan.curselection()
            self.lan.delete(0, "end")
            for ip, port, name, can_play, can_watch in games:
                note = "" if not can_watch else "  (can watch)" if can_play else "  (full, watch only)"
                self.lan.insert("end", f"{name}  —  {ip}:{port}{note}")
            if sel and sel[0] < len(games):
                self.lan.selection_set(sel[0])
        if self.app.discovery.error:
            self.lan_status.config(text=self.app.discovery.error)
        else:
            self.lan_status.config(text="Searching..." if not games else "")
        self._lan_after = self.after(1000, self.refresh_lan)

    def set_busy(self, busy: bool) -> None:
        for b in (self.host_btn, self.join_btn, self.watch_btn, self.replay_btn):
            b.state(["disabled"] if busy else ["!disabled"])

    def _port(self, var: tk.StringVar) -> Optional[int]:
        try:
            p = int(var.get())
            if 0 < p < 65536:
                return p
        except ValueError:
            pass
        messagebox.showerror("Invalid port", "Port must be a number between 1 and 65535.")
        return None

    def save_ruleset(self) -> None:
        name = self.app.save_file(saves.RULESET, saves.save_ruleset(self.rulesets()), "My ruleset")
        if name:
            self.ruleset_lbl.config(text=f"Saved: {name}")

    def use_ruleset(self, got: dict, name: str) -> None:
        self.split.set(got["split"])
        for c, mods in self.mods.items():
            for k, var in mods.items():
                var.set(got["rules"][c][k])
        if got["position"]:
            self.app.position = got["position"]
        self.build_mods()
        self.ruleset_lbl.config(text=f"Loaded: {name}")
        if got["unknown"]:
            messagebox.showwarning("Load ruleset", "This version of the app doesn't have these "
                                   "modifiers, so they were left out:\n" + ", ".join(got["unknown"]))

    def do_host(self) -> None:
        port = self._port(self.host_port)
        if port is None:
            return
        computer = None
        if self.opponent.get() == "computer":
            computer = next(k for k, v in LEVEL_LABELS.items() if v == self.level.get())
        self.app.host(self.name.get().strip(), port, self.color.get(), self.rulesets(), self.use_upnp.get(),
                      self.spectators.get(), computer)

    def do_join(self, watch: bool = False) -> None:
        text = self.ip.get().strip()
        if not text:
            messagebox.showerror("Missing IP", "Enter the host's IP address, or pick a game from the list.")
            return
        address = read_address(text)
        if address is None:
            messagebox.showerror("Not an address", "That doesn't look like an address. It should look like "
                                                   "192.168.1.20 or http://192.168.1.20:50777.")
            return
        ip, port = address[0], address[1] or self._port(self.join_port)
        if port is None:
            return
        self.app.join(self.name.get().strip(), ip, port, watch)

    def pick_from_list(self, _event=None) -> Optional[tuple]:
        """Copy the selected game's address into the boxes above the list."""
        sel = self.lan.curselection()
        if not sel or sel[0] >= len(self.lan_games):
            return None
        game = self.lan_games[sel[0]]
        self.ip.set(game[0])
        self.join_port.set(str(game[1]))
        return game

    def join_from_list(self, _event=None) -> None:
        game = self.pick_from_list()
        if game:
            ip, port, _, can_play, _ = game
            self.app.join(self.name.get().strip(), ip, port, watch=not can_play)


# ===================================================================== game
class GameFrame(ttk.Frame):
    def __init__(self, master: tk.Misc, app: App, spectating: bool = False,
                 saved: Optional[dict] = None) -> None:
        """`saved`: show this replay from a file (see saves.load) instead of a game."""
        super().__init__(master, padding=8)
        self.app = app
        self.saved = saved
        self.spectating = spectating
        self.full_state: Optional[dict] = None  # spectators: the message holding all three views
        self.state: Optional[dict] = None  # what the board shows
        self.live: Optional[dict] = None   # the host's latest state (differs during a replay)
        self.replay: Optional[Replay] = None
        self.replaying = False  # is the replay open?
        self.step, self.viewer = 0, WHITE
        self.color = WHITE  # whose side the board is drawn from
        self.mods: dict = {}  # the rules of the side the board is drawn from
        self.selected: Optional[Tuple[int, int]] = None
        self.markers: Dict[int, str] = {}  # piece id -> guessed kind (client-side only)
        self.press: Optional[dict] = None  # current mouse drag
        self.prev_phase = None

        self.canvas = tk.Canvas(self, width=MARGIN + 8 * SQ, height=8 * SQ + MARGIN,
                                highlightthickness=0, bg="#2b2b2b")
        self.canvas.grid(row=0, column=0, sticky="n")
        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_motion)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.canvas.bind("<ButtonPress-3>", self.on_right_click)
        self.canvas.bind("<ButtonPress-2>", self.on_right_click)  # macOS right-click

        self.build_replay_bar()

        # Round "<" / ">" bubble that collapses or expands the side panel.
        self.toggle = tk.Canvas(self, width=30, height=30, highlightthickness=0,
                                bg=app.theme.background(), cursor="hand2")
        self.toggle.grid(row=0, column=1, sticky="n", padx=(6, 0), pady=(4, 0))
        self.toggle.bind("<Button-1>", lambda e: self.toggle_panel())
        self.toggle.bind("<Enter>", lambda e: self.draw_toggle(hover=True))
        self.toggle.bind("<Leave>", lambda e: self.draw_toggle())
        self.panel_open = True

        side = ttk.Frame(self, padding=(8, 0, 0, 0), width=300)
        side.grid(row=0, column=2, rowspan=2, sticky="nsew")
        self.side = side
        self.players_lbl = ttk.Label(side, text="", font=("TkDefaultFont", 11, "bold"), wraplength=290)
        self.players_lbl.pack(anchor="w")
        self.view_from = tk.StringVar(value="all")
        self.view_btns: Dict[str, ttk.Radiobutton] = {}
        if spectating:
            vf = self.view_box = ttk.LabelFrame(side, text="You're watching. Show the board as seen by:", padding=6)
            vf.pack(anchor="w", fill="x", pady=(8, 2))
            for val, label in (("all", "Spectator (everything visible)"),
                               (WHITE, "White"), (BLACK, "Black")):
                self.view_btns[val] = ttk.Radiobutton(vf, text=label, value=val,
                                                      variable=self.view_from, command=self.change_view)
                self.view_btns[val].pack(anchor="w")
        self.status_lbl = ttk.Label(side, text="Connecting..." + (
            " If nothing happens, the host may need the newer version of the app."
            if spectating else ""), wraplength=290, font=("TkDefaultFont", 11))
        self.status_lbl.pack(anchor="w", pady=(6, 2))
        self.error_lbl = ttk.Label(side, text="", style="Error.TLabel", wraplength=290)
        self.error_lbl.pack(anchor="w")
        self.net_lbl = ttk.Label(side, text="", style="Info.TLabel", wraplength=290, justify="left")
        self.net_lbl.pack(anchor="w", pady=(4, 0))
        self.links = ttk.Frame(side)
        self.links.pack(anchor="w")
        self.lan_link = ttk.Button(self.links, text="Copy link for this network", command=lambda:
                                   self.copy_link(f"http://{local_ip()}:{self.app.server.port}"))
        self.web_link = ttk.Button(self.links, text="Copy link for the internet",
                                   command=lambda: self.copy_link(self.app.external))
        self.mods_lbl = ttk.Label(side, text="", style="Mods.TLabel", wraplength=290, justify="left")
        self.mods_lbl.pack(anchor="w", pady=(8, 8))
        self.starts_btn = ttk.Button(side, text="Show starting pieces", command=self.show_starts)

        pf = ttk.Frame(side)
        if not spectating:
            pf.pack(anchor="w", pady=(0, 6))
        ttk.Label(pf, text="Promote pawns to:").pack(side="left")
        self.promo = tk.StringVar(value="Queen")
        ttk.Combobox(pf, textvariable=self.promo, values=["Queen", "Rook", "Bishop", "Knight"],
                     width=8, state="readonly").pack(side="left", padx=4)

        bf = ttk.Frame(side)
        bf.pack(anchor="w", fill="x", pady=4)
        self.ready_btn = ttk.Button(bf, text="Ready", command=self.toggle_ready)
        self.resign_btn = ttk.Button(bf, text="Resign", command=self.resign)
        self.rematch_btn = ttk.Button(bf, text="Rematch", command=self.rematch)
        self.leave_btn = ttk.Button(bf, text="Leave", command=self.leave)
        for b in (self.leave_btn,) if spectating else (self.ready_btn, self.resign_btn,
                                                       self.rematch_btn, self.leave_btn):
            b.pack(side="left", padx=(0, 4))
        self.picking_royal = False
        self.replay_box = ttk.Frame(side)
        self.replay_btn = ttk.Button(self.replay_box, text="Watch replay", command=self.toggle_replay)
        if not saved:
            self.replay_btn.pack(side="left", padx=(0, 4))
        ttk.Button(self.replay_box, text="Save replay...", command=self.save_replay).pack(side="left")
        self.royal_btn = ttk.Button(side, text="Pick secret king", command=self.toggle_pick_royal)

        self.log_lbl = ttk.Label(side, text="Game log")
        self.log_lbl.pack(anchor="w", pady=(10, 0))
        self.log = tk.Listbox(side, height=10, width=40, exportselection=False)
        self.log.bind("<<ListboxSelect>>", self.on_log_select)
        self.log.pack(anchor="w", fill="both", expand=True)
        self.help_lbl = ttk.Label(side, text="", style="Muted.TLabel", wraplength=290, justify="left")
        self.help_lbl.pack(anchor="w", pady=(6, 0))
        self.columnconfigure(2, weight=1)
        self.rowconfigure(1, weight=1)  # keeps the replay bar right under the board
        self.draw_toggle()
        self.update_buttons()
        self.redraw()
        if saved:
            self.leave_btn.config(text="Back to menu")
            self.replay = saved["replay"]
            self.live = self.full_state = self.replay.final_state()
            self.change_view()
            self.view_from.set(saved["viewer"])  # where the replay starts from
            self.toggle_replay()

    def draw_toggle(self, hover: bool = False) -> None:
        t = self.toggle
        t.delete("all")
        fill = "#4a4a4a" if hover else "#3a3d42" if self.app.theme.dark else "#2b2b2b"
        t.create_oval(2, 2, 28, 28, fill=fill, outline="")
        t.create_text(15, 14, text="<" if self.panel_open else ">", fill="white",
                      font=("TkDefaultFont", 12, "bold"))

    def toggle_panel(self) -> None:
        self.panel_open = not self.panel_open
        if self.panel_open:
            self.side.grid()
        else:
            self.side.grid_remove()
        self.draw_toggle(hover=True)

    # ------------------------------------------------------------ network
    def handle(self, msg: dict) -> None:
        t = msg.get("type")
        if t == "welcome":
            self.color = msg["color"] or WHITE
            self.mods = msg["modifiers"]
        elif t == "replay":
            if self.prev_phase != "over":
                return  # a rematch has already begun
            try:
                self.replay = Replay(msg.get("data"))
            except ValueError:
                self.replay = None
            self.update_buttons()
        elif t == "state" and msg.get("spectator"):
            if self.prev_phase == "over" and msg["phase"] != "over":
                self.close_replay()
                self.replay = None
            self.prev_phase = msg["phase"]
            self.live = self.full_state = msg
            self.error_lbl.config(text="")
            if self.replaying:  # e.g. another spectator came or went
                self.show_step()
            else:
                self.change_view()
            return
        elif t == "state":
            if self.prev_phase == "over" and msg["phase"] != "over":
                self.close_replay()
                self.replay = None
                self.markers.clear()  # new game (rematch)
            self.prev_phase = msg["phase"]
            self.live = msg
            if self.replaying:  # e.g. the opponent asked for a rematch
                self.show_step()
                return
            self.state = msg
            self.color = msg["you"]
            self.mods = msg["modifiers"]
            self.error_lbl.config(text="")
            live_ids = {p["id"] for p in msg["pieces"]}
            if msg["phase"] != "setup":
                kept = {k: v for k, v in self.markers.items() if k in live_ids}
                if kept != self.markers:
                    self.markers = kept
                    self.share_markers()
            if self.selected and not self.my_piece_at(self.selected):
                self.selected = None
            self.update_panel()
        elif t == "error":
            self.error_lbl.config(text=msg.get("msg", "Error"))
        elif t == "disconnected":
            if not self.live or self.live.get("phase") != "over":
                self.status_lbl.config(text="Connection to the host was lost." if self.state
                                       else "Could not join this game.")
            if self.state or not self.error_lbl.cget("text"):  # else keep why we were refused
                self.error_lbl.config(text="Disconnected.")
            self.app.client = None
            self.update_buttons()
        self.redraw()

    def send(self, msg: dict) -> None:
        if self.app.client:
            self.app.client.send(msg)

    def share_markers(self) -> None:
        """Tell the host, who keeps them secret until the replay."""
        self.send({"type": "markers", "markers": self.markers})

    # ------------------------------------------------------------ replay
    def build_replay_bar(self) -> None:
        bar = self.replay_bar = ttk.Frame(self, padding=(MARGIN, 8, 0, 0))
        top = ttk.Frame(bar)
        top.pack(fill="x")
        for text, jump in (("|<", lambda: 0), ("<", lambda: self.step - 1)):
            ttk.Button(top, text=text, width=3, command=lambda j=jump: self.go_to(j())).pack(side="left")
        for text, jump in ((">|", lambda: len(self.replay) - 1), (">", lambda: self.step + 1)):
            ttk.Button(top, text=text, width=3, command=lambda j=jump: self.go_to(j())).pack(side="right")
        self.slider = ttk.Scale(top, from_=0, to=1, takefocus=False,
                                command=lambda v: self.go_to(round(float(v))))
        self.slider.pack(side="left", fill="x", expand=True, padx=8)
        low = ttk.Frame(bar)
        low.pack(fill="x", pady=(6, 0))
        ttk.Label(low, text="As seen by:").pack(side="left")
        self.viewer_var = tk.StringVar()
        self.viewer_btns = ttk.Frame(low)
        self.viewer_btns.pack(side="left")
        for key, jump in (("<Left>", lambda: self.step - 1), ("<Right>", lambda: self.step + 1),
                          ("<Home>", lambda: 0), ("<End>", lambda: len(self.replay) - 1)):
            self.canvas.bind(key, lambda e, j=jump: self.replaying and self.go_to(j()))
        self.canvas.bind("<Escape>", lambda e: self.close_replay())

    def toggle_replay(self) -> None:
        if self.replaying:
            self.close_replay()
            return
        self.replaying = True
        self.selected = self.press = None
        self.step = 0
        self.viewer = self.live["you"] or self.view_from.get()
        if self.viewer not in self.replay.viewers:
            self.viewer = WHITE
        self.viewer_var.set(self.viewer)
        for w in self.viewer_btns.winfo_children():
            w.destroy()
        for v in self.replay.viewers:
            ttk.Radiobutton(self.viewer_btns, text=self.viewer_name(v), value=v,
                            variable=self.viewer_var, command=self.change_viewer).pack(
                side="left", padx=(8, 0))
        self.slider.config(to=len(self.replay) - 1)
        self.replay_bar.grid(row=1, column=0, sticky="new")
        if self.spectating:
            self.view_box.pack_forget()  # the replay has its own switch
        self.log_lbl.config(text="Moves (click one to jump to it)")
        self.fill_replay_log()
        self.show_step()

    def save_replay(self) -> None:
        # Your own side's view comes up first when the file is opened.
        viewer = self.viewer if self.saved else self.live["you"]
        self.app.save_file(saves.REPLAY, saves.save_replay(self.replay, viewer),
                           saves.replay_name(self.replay))

    def close_replay(self) -> None:
        if not self.replaying or self.saved:
            return
        self.replaying = False
        self.replay_bar.grid_remove()
        self.log_lbl.config(text="Game log")
        self.markers = {}
        if self.spectating:
            self.view_box.pack(anchor="w", fill="x", pady=(8, 2), after=self.players_lbl)
            self.change_view()
            return
        self.state = self.live
        self.color = self.live["you"]
        self.update_panel()
        self.redraw()

    def viewer_name(self, viewer: str) -> str:
        if viewer == FULL:
            return "Spectator (everything visible)"
        side = "White" if viewer == WHITE else "Black"
        name = self.replay.names.get(viewer)
        return f"{name} ({side})" if name else side

    def change_viewer(self) -> None:
        self.viewer = self.viewer_var.get()
        self.fill_replay_log()
        self.show_step()

    def fill_replay_log(self) -> None:
        self.log.delete(0, "end")
        for text in self.replay.texts(self.viewer):
            self.log.insert("end", text)

    def on_log_select(self, _event=None) -> None:
        sel = self.log.curselection()
        if self.replaying and sel:
            self.go_to(sel[0])

    def go_to(self, step: int) -> None:
        step = max(0, min(len(self.replay) - 1, step))
        if self.replaying and step != self.step:
            self.step = step
            self.show_step()

    def show_step(self) -> None:
        s = self.state = self.replay.state(self.step, self.viewer)
        self.color, self.markers = s["you"] or WHITE, s["markers"]
        self.slider.set(self.step)
        self.log.selection_clear(0, "end")
        self.log.selection_set(self.step)
        self.log.see(self.step)
        text = f"Replay, step {self.step + 1} of {len(self.replay)}: {s['text']}"
        if s["in_check"]:
            text += "  In check!"
        if s["phase"] == "over":
            text += "  All pieces are revealed."
        for c in (WHITE, BLACK):
            if c != self.live["you"] and self.live["rematch"].get(c):
                text += f"\n{self.live['names'][c]} wants a rematch."
        self.status_lbl.config(text=text)
        self.update_buttons()
        self.canvas.focus_set()  # so the arrow keys step through the game
        self.redraw()

    def change_view(self) -> None:
        """Spectators: show the whole truth, or exactly what one player sees."""
        if not self.full_state or self.replaying:
            return
        side = self.view_from.get()
        self.state = self.full_state if side == "all" else self.full_state["views"][side]
        self.color = WHITE if side == "all" else side
        self.mods = self.state["modifiers"]
        for c in (WHITE, BLACK):
            self.view_btns[c].config(text=self.name_and_color(c))
        self.update_panel()
        self.redraw()

    # ------------------------------------------------------------- panel
    def show_net_info(self) -> None:
        phase = (self.live or {}).get("phase")
        # Only relevant to the host, and only while someone can still join.
        watchable = self.app.server is not None and self.app.server.allow_spectators
        show = self.app.server is not None and (phase in (None, "waiting")
                                                or (watchable and phase != "over"))
        lines = [self.app.net_info] if show and self.app.net_info else []
        if show and watchable and phase not in (None, "waiting"):
            lines.insert(0, f"Spectators on your network can pick your game from their LAN list, "
                            f"or watch {local_ip()} port {self.app.server.port}. Without the app, "
                            f"they can open http://{local_ip()}:{self.app.server.port} in a browser.")
        self.net_lbl.config(text="\n".join(lines))
        # Against the computer alone, nobody else can connect.
        inviting = show and (watchable or (phase == "waiting" and not self.app.bot))
        for button, on in ((self.lan_link, inviting),
                           (self.web_link, inviting and self.app.external)):
            if on:
                button.pack(anchor="w", pady=(4, 0))
            else:
                button.pack_forget()
        if not inviting:  # an emptied frame would keep its size
            self.links.config(height=1)

    def copy_link(self, link: str) -> None:
        """Friends open it in a browser, or paste it into the app's Join box."""
        self.clipboard_clear()
        self.clipboard_append(link)
        self.net_lbl.config(text=f"Copied {link}")

    def name(self, color: str) -> str:
        n = (self.state or {}).get("names", {}).get(color) or ""
        return n or ("White" if color == WHITE else "Black")

    def name_and_color(self, color: str) -> str:
        side = "White" if color == WHITE else "Black"
        n = self.name(color)
        return side if n == side else f"{n} ({side})"

    def spectator_status(self) -> str:
        s = self.state
        phase = s["phase"]
        if phase == "waiting":
            return "Waiting for both players to join."
        if phase == "setup":
            busy = [self.name(c) for c in (WHITE, BLACK) if not s["ready"][c]]
            return f"Setup: waiting for {' and '.join(busy)}."
        if phase == "over":
            res = s.get("result") or {}
            winner = res.get("winner")
            text = {
                "checkmate": "Checkmate.", "stalemate": "Draw by stalemate.",
                "fifty_move": "Draw by the fifty-move rule.",
                "insufficient": "Draw by insufficient material.",
                "king_captured": "The king was captured.",
                "wiped_out": "All pieces captured.",
            }.get(res.get("reason"), "Game over.")
            if winner and res.get("reason") in ("resignation", "disconnect"):
                did = "resigned" if res["reason"] == "resignation" else "disconnected"
                text = f"{self.name(BLACK if winner == WHITE else WHITE)} {did}."
            return text + (f" {self.name_and_color(winner)} wins!" if winner else "")
        text = f"{self.name_and_color(s['turn'])} to move."
        if s["delayed"]:
            text += "  They can't see their opponent's last move yet."
        if s["in_check"]:
            text += f"  {self.name(s['you'] or s['turn'])} is in check!"
        return text

    def update_panel(self) -> None:
        s = self.state
        me, opp = self.color, (BLACK if self.color == WHITE else WHITE)
        if self.spectating:
            players = f"{self.name_and_color(WHITE)}\nvs {self.name_and_color(BLACK)}"
        else:
            players = (f"You: {self.name(me)} ({'White' if me == WHITE else 'Black'})\n"
                       f"Opponent: {self.name(opp) if s['names'].get(opp) else '—'}")
        if s.get("spectators"):
            players += "\nWatching: " + ", ".join(s["spectators"])
        self.players_lbl.config(text=players)
        phase = s["phase"]
        if self.spectating:
            text = self.spectator_status()
        elif phase == "waiting":
            ips = local_ip()
            text = (f"Waiting for an opponent.\nOn your network: they can pick your game from "
                    f"their LAN list, or join {ips} port {s['port']}.\n"
                    f"Without the app: they can open http://{ips}:{s['port']} in a browser.")
        elif phase == "setup":
            if not needs_setup(self.mods):
                text = "You have nothing to set up. Waiting for your opponent to finish their setup."
            elif s["ready"][me]:
                text = "You're ready. Waiting for your opponent to finish their setup."
            else:
                parts = []
                if self.mods.get("rearrange"):
                    parts.append("click or drag your pieces to move or swap them anywhere on "
                                 "your half of the board.")
                if self.mods.get("secret_king"):
                    if self.mods.get("rearrange"):
                        parts.append("Press 'Pick secret king', then click the piece that will "
                                     "be your real king (marked with a gold crown).")
                    else:
                        parts.append("Click the piece that will be your real king (marked with "
                                     "a gold crown).")
                text = "Setup: " + " ".join(parts) + " Press Ready when done."
                if self.picking_royal:
                    text = "Click the piece that will be your secret king."
        elif phase == "playing":
            mine = s["turn"] == me
            text = "Your move." if mine else "Opponent's move."
            if opp in s.get("away", ()):
                text = "Your opponent lost the connection. The game is waiting for them to come back."
            if s.get("delayed"):
                text += "  Their last move stays hidden until you make yours."
            if s["in_check"]:
                text += "  You are in check!"
            if s.get("tries_left") is not None and s["tries_left"] < 3:
                n = s["tries_left"]
                text += f"  {n} impossible {'try' if n == 1 else 'tries'} left before you lose your turn."
        else:
            text = self.result_text()
        self.status_lbl.config(text=text)
        self.show_net_info()
        self.mods_lbl.config(text=self.rules_text())
        if s.get("position"):
            self.starts_btn.pack(anchor="w", pady=(0, 8), after=self.mods_lbl)
        else:
            self.starts_btn.pack_forget()
        self.log.delete(0, "end")
        for line in s["log"]:
            self.log.insert("end", line)
        self.log.see("end")
        self.help_lbl.config(text="" if self.spectating else "\n\n".join(self.tips()))
        self.update_buttons()

    def rulesets(self) -> dict:
        """Both sides' rules. A host with an older app sends only one set, for both."""
        return self.state.get("rulesets") or {WHITE: self.mods, BLACK: self.mods}

    def show_starts(self) -> None:
        """The starting position, for looking up during the game."""
        start, notes = self.live["position"], []
        for c in (WHITE, BLACK):
            rules, name = self.rulesets()[c], self.name_and_color(c)
            notes.append(f"{name}: {position.describe(start, c)}.")
            if rules.get("random_white" if c == WHITE else "random_black"):
                notes.append(f"{name} was shuffled before the game, so the pieces are right "
                             "but not their places.")
            elif rules.get("rearrange"):
                notes.append(f"{name} could rearrange them before the game.")
        PositionViewer(self, start, self.color, "\n".join(notes))

    def rules_text(self) -> str:
        def listing(keys, nothing):
            return "\n  ".join([MODIFIER_LABELS.get(k, k) for k in keys] or [nothing])

        rules = self.rulesets()
        if rules[WHITE] == rules[BLACK]:
            return "Modifiers:\n  " + listing([k for k, on in rules[WHITE].items() if on],
                                              "none (standard chess)")
        order = (WHITE, BLACK) if self.spectating or self.color == WHITE else (BLACK, WHITE)
        out = []
        for c in order:
            side = "White" if c == WHITE else "Black"
            whose = f"{side}'s rules" if self.spectating else \
                f"Your rules ({side})" if c == self.color else f"Opponent's rules ({side})"
            out.append(f"{whose}:\n  " + listing(ruleset_keys(rules[c], c), "standard chess"))
        return "\n".join(out)

    def tips(self) -> list:
        tips = []
        foe = self.rulesets()[BLACK if self.color == WHITE else WHITE]
        if self.mods.get("markers"):
            tips.append("Drag a marker from the right of the board onto a hidden piece to note "
                        "your guess. Right-click a piece to clear it. Only you can see markers "
                        "until the game ends; the replay shows them.")
        if self.mods.get("auto_reveal"):
            tips.append("Hidden pieces show the weakest piece type consistent with all of their "
                        "moves. A '?' means the identity is not yet certain.")
        if self.mods.get("secret_king"):
            tips.append("Secret King: the gold crown marks your real king. Only you can see it. "
                        "Only that piece counts: losing your ordinary king doesn't lose the game.")
        elif foe.get("secret_king"):
            tips.append("Your opponent has a Secret King: any of their pieces may be it. "
                        "Taking their ordinary king only wins if that's the one they picked.")
        for mine, m in ((True, self.mods), (False, foe)):
            if m.get("last_king"):
                tips.append(("Last king standing: you lose" if mine else
                             "Last king standing: your opponent loses")
                            + " only with the last king. Until then kings can be captured like "
                              "other pieces, without a check warning.")
        if self.mods.get("delayed_reveal"):
            tips.append("Delayed reveal: on your turn you see the board from before your "
                        "opponent's move. If they just blocked your queen, rook or bishop, it "
                        "captures the blocker. A two-square pawn move goes as far as it can. "
                        "Any other move that has become impossible is refused, and you "
                        "choose again without seeing why.")
        if self.mods.get("saddles"):
            tips.append("Saddles: move a piece onto one of your knights to ride it. The rider "
                        "keeps its own moves and gains the knight's (brown badge). Riding is "
                        "permanent, and capturing the rider takes both.")
        if self.mods.get("energetic"):
            tips.append("Energetic: any pawn may move two squares forward if the square it "
                        "passes over is empty, not just on its first move.")
        if self.mods.get("charge"):
            tips.append("Charge!: pawns also capture straight ahead, including at the end of "
                        "a two-square move over an empty square.")
        for mine, m in ((True, self.mods), (False, foe)):
            if m.get("skinwalker") and (mine or not self.mods.get("skinwalker")):
                whose = "a piece" if foe.get("skinwalker") == self.mods.get("skinwalker") else \
                    "your piece" if mine else "an opponent's piece"
                tip = (f"Skinwalker: when {whose} captures, it becomes whatever the captured "
                       "piece started the game as.")
                if not m.get("secret_king"):
                    tip += (" A king that captures changes too, but it is still the king. "
                            "Visible kings wear a gold crown.")
                tips.append(tip)
        if self.mods.get("knightmare"):
            tips.append("Knightmare: every piece, kings and pawns included, can also jump "
                        "like a knight.")
        if self.mods.get("fog_of_war"):
            tips.append("Fog of war: you only see the squares next to your own pieces.")
        no_check, foe_no_check = (any(m.get(k) for k in NO_CHECK_KEYS) for m in (self.mods, foe))
        if no_check and foe_no_check:
            tips.append("There is no check or checkmate, and nobody warns you: capture the "
                        "enemy king to win.")
        elif no_check:
            tips.append("Nobody warns you when your king is attacked, and it can be captured. "
                        "Your opponent plays with ordinary check: checkmate them to win.")
        elif foe_no_check:
            tips.append("Your opponent isn't told about check: capture their king to win. "
                        "You play with ordinary check and checkmate.")
        if self.mods.get("three_strikes"):
            tips.append("Three strikes: three impossible moves in one turn and you lose the turn. "
                        "Moves that no piece could make don't count.")
        if no_check:
            tips.append("Legal moves aren't highlighted, because that would give things away.")
        return tips

    def result_text(self) -> str:
        res = (self.state or {}).get("result") or {}
        winner = res.get("winner")
        reason = res.get("reason", "")
        who = ""
        if winner:
            who = "You win!" if winner == self.color else "You lose."
        text = {
            "checkmate": "Checkmate.", "stalemate": "Draw by stalemate.",
            "fifty_move": "Draw by the fifty-move rule.", "insufficient": "Draw by insufficient material.",
            "resignation": ("You resigned." if winner != self.color else "Your opponent resigned."),
            "disconnect": "Your opponent disconnected.",
            "king_captured": "The king was captured.",
            "wiped_out": "All pieces captured.",
        }.get(reason, "Game over.")
        return f"{text} {who}  All pieces are now revealed."

    def update_buttons(self) -> None:
        s = self.live or {}
        me = s.get("you")
        phase = s.get("phase")
        connected = self.app.client is not None

        def en(btn, on):
            btn.state(["!disabled"] if on else ["disabled"])

        en(self.ready_btn, connected and phase == "setup" and needs_setup(self.mods))
        if phase == "setup" and s.get("ready", {}).get(me):
            self.ready_btn.config(text="Not ready")
        else:
            self.ready_btn.config(text="Ready")
        en(self.resign_btn, connected and phase in ("setup", "playing"))
        en(self.rematch_btn, connected and phase == "over"
           and not s.get("rematch", {}).get(me) and s.get("result", {}) and
           (s.get("result") or {}).get("reason") != "disconnect")
        if phase == "over" and self.replay:
            self.replay_box.pack(anchor="w", pady=(0, 4), after=self.ready_btn.master)
            self.replay_btn.config(text="Close replay" if self.replaying else "Watch replay")
        else:
            self.replay_box.pack_forget()
        show_pick = (phase == "setup" and not self.spectating and self.mods.get("secret_king") and
                     self.mods.get("rearrange") and not s.get("ready", {}).get(me))
        if show_pick:
            self.royal_btn.pack(anchor="w", pady=(0, 4), after=self.ready_btn.master)
            self.royal_btn.config(text="Cancel picking" if self.picking_royal else "Pick secret king")
        else:
            self.royal_btn.pack_forget()
            self.picking_royal = False

    def toggle_pick_royal(self) -> None:
        self.picking_royal = not self.picking_royal
        self.selected = None
        self.update_panel()
        self.redraw()

    def has_tray(self) -> bool:
        return bool(self.mods.get("markers")) and not self.spectating and not self.replaying

    def toggle_ready(self) -> None:
        cur = (self.state or {}).get("ready", {}).get(self.color, False)
        self.selected = None
        self.send({"type": "ready", "ready": not cur})

    def resign(self) -> None:
        if messagebox.askyesno("Resign", "Resign this game?"):
            self.send({"type": "resign"})

    def rematch(self) -> None:
        self.send({"type": "rematch"})

    def leave(self) -> None:
        s = self.live or {}
        if s.get("phase") in ("setup", "playing") and self.app.client and not self.spectating:
            if not messagebox.askyesno("Leave", "Leave the game? This forfeits it."):
                return
        self.app.show_menu()

    # ----------------------------------------------------------- geometry
    def to_screen(self, sq) -> Tuple[int, int]:
        f, r = sq
        col = f if self.color == WHITE else 7 - f
        row = 7 - r if self.color == WHITE else r
        return MARGIN + col * SQ, row * SQ

    def to_square(self, x: int, y: int) -> Optional[Tuple[int, int]]:
        col = (x - MARGIN) // SQ
        row = y // SQ
        if x < MARGIN or not (0 <= col < 8 and 0 <= row < 8):
            return None
        if self.color == WHITE:
            return (col, 7 - row)
        return (7 - col, row)

    def piece_at(self, sq) -> Optional[dict]:
        if not self.state:
            return None
        for p in self.state["pieces"]:
            if tuple(p["sq"]) == tuple(sq):
                return p
        return None

    def my_piece_at(self, sq) -> Optional[dict]:
        p = self.piece_at(sq)
        return p if p and p["color"] == self.color else None

    def palette_slot(self, x: int, y: int) -> Optional[str]:
        if not self.has_tray():
            return None
        x0 = MARGIN + 8 * SQ
        if x < x0:
            return None
        idx = (y - 34) // 64
        if 0 <= idx < len(MARKER_KINDS):
            return MARKER_KINDS[idx]
        return None

    # ------------------------------------------------------------ drawing
    def redraw(self) -> None:
        c = self.canvas
        # The marker tray only exists when the guess-markers modifier is on.
        width = MARGIN + 8 * SQ + (PALETTE_W if self.has_tray() else 0)
        if int(c.cget("width")) != width:
            c.config(width=width)
        c.delete("all")
        s = self.state
        last = s.get("last_move") if s else None
        legal_targets = set()
        if s and self.selected and s.get("legal"):
            legal_targets = {tuple(t) for f, t in s["legal"] if tuple(f) == self.selected}
        check_sqs = set()
        if s and s.get("in_check"):
            side = s["you"] or s["turn"]
            attacked = [p for p in s["pieces"] if p.get("checked")]
            for p in attacked or s["pieces"]:  # older hosts don't say which king it is
                # Pieces only carry "royal" when their side has a Secret King or Skinwalker.
                if p["color"] == side and p.get("royal", p["kind"] == "K"):
                    check_sqs.add(tuple(p["sq"]))
        my_half = (0, 1, 2, 3) if self.color == WHITE else (4, 5, 6, 7)
        fog = {tuple(v) for v in s["fog"]} if s and s.get("fog") is not None else None
        for f in range(8):
            for r in range(8):
                x, y = self.to_screen((f, r))
                color = LIGHT if (f + r) % 2 else DARK
                if last and (f, r) in {tuple(v) for v in last.values()}:
                    color = LAST_COLOR
                if s and s["phase"] == "setup" and s["you"] and r not in my_half:
                    color = "#8d8d8d" if (f + r) % 2 else "#6f6f6f"
                if fog is not None and (f, r) not in fog:
                    color = FOG_LIGHT if (f + r) % 2 else FOG_DARK
                if (f, r) == self.selected:
                    color = SEL_COLOR
                if (f, r) in check_sqs:
                    color = CHECK_COLOR
                c.create_rectangle(x, y, x + SQ, y + SQ, fill=color, outline="")
                if (f, r) in legal_targets:
                    cx, cy = x + SQ // 2, y + SQ // 2
                    if self.piece_at((f, r)):
                        c.create_oval(x + 3, y + 3, x + SQ - 3, y + SQ - 3, outline="#3a6b35", width=4)
                    else:
                        c.create_oval(cx - 9, cy - 9, cx + 9, cy + 9, fill="#3a6b35", outline="")
        # coordinates
        for i in range(8):
            f = i if self.color == WHITE else 7 - i
            c.create_text(MARGIN + i * SQ + SQ // 2, 8 * SQ + MARGIN // 2, text="abcdefgh"[f],
                          fill="#ddd", font=("TkDefaultFont", 10))
            r = 7 - i if self.color == WHITE else i
            c.create_text(MARGIN // 2, i * SQ + SQ // 2, text=str(r + 1), fill="#ddd",
                          font=("TkDefaultFont", 10))
        dragging_id = None
        if self.press and self.press.get("dragging") and self.press.get("piece"):
            dragging_id = self.press["piece"]["id"]
        if s:
            for p in s["pieces"]:
                x, y = self.to_screen(p["sq"])
                if p["id"] == dragging_id:
                    continue
                self.draw_piece(p, x + SQ // 2, y + SQ // 2)
        # marker palette
        if self.has_tray():
            x0 = MARGIN + 8 * SQ
            c.create_text(x0 + PALETTE_W // 2, 16, text="Markers", fill="#ddd",
                          font=("TkDefaultFont", 10, "bold"))
            for i, k in enumerate(MARKER_KINDS):
                cy = 34 + i * 64 + 32
                c.create_oval(x0 + PALETTE_W // 2 - 26, cy - 26, x0 + PALETTE_W // 2 + 26, cy + 26,
                              fill=MARKER_BG, outline="#9cc0ff", width=2)
                c.create_text(x0 + PALETTE_W // 2, cy, text=FILLED[k], fill="white",
                              font=(GLYPH_FONT, 26))
            c.create_text(x0 + PALETTE_W // 2, 34 + 6 * 64 + 56, text="drag onto\na hidden piece\n\n"
                          "right-click\nto clear", fill="#aaa", justify="center",
                          font=("TkDefaultFont", 9))
        # drag feedback
        if self.press and self.press.get("dragging"):
            px, py = self.press["x"], self.press["y"]
            if self.press.get("marker"):
                k = self.press["marker"]
                c.create_oval(px - 18, py - 18, px + 18, py + 18, fill=MARKER_BG, outline="white")
                c.create_text(px, py, text=FILLED[k], fill="white", font=(GLYPH_FONT, 18))
            elif self.press.get("piece"):
                self.draw_piece(self.press["piece"], px, py)

    def draw_piece(self, p: dict, cx: int, cy: int) -> None:
        c = self.canvas
        kind = p["kind"]
        badge = None
        if kind is None:
            hint = p.get("hint")
            if hint and p.get("certain"):
                kind = hint
            elif hint:
                kind = hint
                badge = "?"
            else:
                kind = "P"
                badge = "?"
        size = int(SQ * 0.62)
        if p["color"] == WHITE:
            c.create_text(cx, cy + 2, text=FILLED[kind], fill="#fbfbfb", font=(GLYPH_FONT, size))
            c.create_text(cx, cy + 2, text=HOLLOW[kind], fill="#111", font=(GLYPH_FONT, size))
        else:
            c.create_text(cx, cy + 2, text=FILLED[kind], fill="#151515", font=(GLYPH_FONT, size))
        if badge:
            bx, by = cx + SQ // 2 - 12, cy - SQ // 2 + 12
            c.create_oval(bx - 9, by - 9, bx + 9, by + 9, fill="#7a2bb8" if p.get("hint") not in (None, "P")
                          else "#555", outline="white")
            c.create_text(bx, by, text=badge, fill="white", font=("TkDefaultFont", 10, "bold"))
        if p.get("mounted"):
            sx, sy = cx + SQ // 2 - 13, cy + SQ // 2 - 13
            c.create_oval(sx - 11, sy - 11, sx + 11, sy + 11, fill="#8b5a2b", outline="white")
            c.create_text(sx, sy + 1, text=FILLED["N"], fill="white", font=(GLYPH_FONT, 12))
        if p.get("royal"):
            kx, ky = cx - SQ // 2 + 13, cy - SQ // 2 + 13
            c.create_oval(kx - 11, ky - 11, kx + 11, ky + 11, fill="#d4a017", outline="white")
            c.create_text(kx, ky + 1, text=FILLED["K"], fill="white", font=(GLYPH_FONT, 12))
        guess = self.markers.get(p["id"])
        if guess and p["kind"] is None:
            mx, my = cx - SQ // 2 + 14, cy + SQ // 2 - 14
            c.create_oval(mx - 12, my - 12, mx + 12, my + 12, fill=MARKER_BG, outline="white")
            c.create_text(mx, my, text=FILLED[guess], fill="white", font=(GLYPH_FONT, 13))

    # -------------------------------------------------------- interaction
    def can_select(self, sq) -> bool:
        s = self.state
        if not s or self.app.client is None or self.spectating or self.replaying:
            return False
        p = self.my_piece_at(sq)
        if not p:
            return False
        if s["phase"] == "setup":
            return not s["ready"][self.color]
        return s["phase"] == "playing" and s["turn"] == self.color

    def on_press(self, e) -> None:
        if self.replaying:
            return
        marker = self.palette_slot(e.x, e.y)
        if marker:
            self.press = {"marker": marker, "x": e.x, "y": e.y, "dragging": True}
            self.redraw()
            return
        sq = self.to_square(e.x, e.y)
        if sq is None:
            return
        p = self.piece_at(sq)
        if self.spectating:
            return
        # Secret King: choose the royal piece during setup.
        s = self.state or {}
        if (s.get("phase") == "setup" and self.mods.get("secret_king")
                and (self.picking_royal or not self.mods.get("rearrange"))):
            if self.can_select(sq):
                self.send({"type": "set_royal", "id": p["id"]})
                self.picking_royal = False
                self.update_panel()
            return
        # Drag an existing marker off a piece to move it elsewhere.
        if self.selected is None and p and p["kind"] is None and p["id"] in self.markers \
                and not self.can_select(sq):
            self.press = {"marker": self.markers.pop(p["id"]), "x": e.x, "y": e.y, "dragging": True}
            self.redraw()
            return
        mount_click = (self.selected and self.mods.get("saddles") and s.get("legal")
                       and [list(self.selected), list(sq)] in s["legal"])
        if self.selected and sq != self.selected and (mount_click or not (
                self.can_select(sq) and self.state["phase"] == "playing")):
            self.try_move(self.selected, sq)
            return
        if self.can_select(sq):
            if self.state["phase"] == "setup" and self.selected and sq != self.selected:
                self.try_move(self.selected, sq)
                return
            self.selected = sq
            self.press = {"piece": self.my_piece_at(sq), "from": sq, "x": e.x, "y": e.y,
                          "x0": e.x, "y0": e.y, "dragging": False}
        else:
            self.selected = None
        self.redraw()

    def on_motion(self, e) -> None:
        if not self.press:
            return
        self.press["x"], self.press["y"] = e.x, e.y
        if not self.press["dragging"] and (abs(e.x - self.press["x0"]) > 5 or abs(e.y - self.press["y0"]) > 5):
            self.press["dragging"] = True
        if self.press["dragging"]:
            self.redraw()

    def on_release(self, e) -> None:
        press, self.press = self.press, None
        if not press:
            return
        if press.get("marker"):
            sq = self.to_square(e.x, e.y)
            p = self.piece_at(sq) if sq else None
            if p and p["kind"] is None:
                self.markers[p["id"]] = press["marker"]
            self.share_markers()
            self.redraw()
            return
        if press.get("dragging"):
            sq = self.to_square(e.x, e.y)
            if sq and sq != press["from"]:
                self.try_move(press["from"], sq)
                return
        self.redraw()

    def on_right_click(self, e) -> None:
        sq = self.to_square(e.x, e.y)
        p = self.piece_at(sq) if sq else None
        if p and p["id"] in self.markers and not self.replaying:
            del self.markers[p["id"]]
            self.share_markers()
            self.redraw()

    def try_move(self, frm, to) -> None:
        s = self.state
        self.selected = None
        if not s:
            return
        if s["phase"] == "setup":
            self.send({"type": "setup_move", "from": list(frm), "to": list(to)})
        elif s["phase"] == "playing" and s["turn"] == self.color:
            if s.get("legal") and [list(frm), list(to)] not in s["legal"]:
                self.error_lbl.config(text="Illegal move.")
            else:
                promo = {"Queen": "Q", "Rook": "R", "Bishop": "B", "Knight": "N"}[self.promo.get()]
                self.send({"type": "move", "from": list(frm), "to": list(to), "promo": promo})
        self.redraw()


def main() -> None:
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if sys.platform.startswith("win") else "clam")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
