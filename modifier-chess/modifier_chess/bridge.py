"""What the touch interface (web/app.js) can ask of the game code.

The interface calls `Bridge.call` with JSON and gets JSON back. The Android app
(mobile.py) and the website (browser.py) both extend this with their own way
of starting games; everything that doesn't touch a network is here.
"""

from __future__ import annotations

import json
import queue
import threading
from typing import Dict, Optional

from . import position, saves
from .engine import BLACK, STANDARD_POSITION, WHITE, valid_position
from .net import DEFAULT_PORT
from .replay import Replay
from .server import MODIFIER_KEYS, MODIFIER_LABELS, GameServer, normalize_modifiers


def game_info() -> dict:
    return {"keys": list(MODIFIER_KEYS), "labels": MODIFIER_LABELS, "port": DEFAULT_PORT,
            "presets": list(position.PRESETS), "standard": STANDARD_POSITION}


class Bridge:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.server: Optional[GameServer] = None
        self.client = None  # the player's own connection: has send, close and inbox
        self.events: "queue.Queue[dict]" = queue.Queue()
        self.last_state: Optional[dict] = None
        self.replay: Optional[Replay] = None
        self.markers: Dict[str, str] = {}

    def call(self, text: str) -> str:
        msg = json.loads(text)
        handler = getattr(self, "do_" + str(msg.get("cmd")), None)
        if handler is None:
            return json.dumps({"error": "Unknown command."})
        try:
            with self.lock:
                return json.dumps(handler(msg))
        except (KeyError, TypeError, ValueError, OverflowError, OSError) as e:
            return json.dumps({"error": f"Something went wrong: {e}"})

    # ---------------------------------------------------------------- lobby
    def do_info(self, _msg: dict) -> dict:
        return game_info()

    def do_mods(self, msg: dict) -> dict:
        """Which modifiers stay on, and which may be ticked, for a selection."""
        chosen = {k: bool(v) for k, v in msg["mods"].items()}
        on = normalize_modifiers(chosen)
        can = {k: bool(normalize_modifiers({**on, k: True})[k]) for k in MODIFIER_KEYS}
        return {"on": on, "can": can}

    def do_position(self, msg: dict) -> dict:
        """Change a starting position in the editor, and describe the result."""
        now, op, mirror = str(msg["position"]), msg.get("op"), bool(msg.get("mirror"))
        side = BLACK if msg.get("side") == BLACK else WHITE
        if len(now) != 64:
            now = STANDARD_POSITION
        if op == "place":
            char = "." if msg["kind"] == "erase" else position.side_char(side, msg["kind"])
            now = position.place(now, int(msg["at"]), char, mirror)
        elif op == "move":
            now = position.move(now, int(msg["at"]), int(msg["to"]), mirror)
        elif op == "preset":
            now = position.use_preset(now, msg["name"], side, mirror)
        elif op == "mirror":
            now = position.mirrored(now, side)
        return {"position": now, "ok": valid_position(now), "white": position.describe(now, WHITE),
                "black": position.describe(now, BLACK), "remark": position.remark(now, msg["mods"]),
                "mirrored": position.mirrored(now, WHITE) == now}

    # ----------------------------------------------------------------- game
    def do_send(self, msg: dict) -> dict:
        if self.client:
            self.client.send(msg["msg"])
        return {}

    def do_markers(self, msg: dict) -> dict:
        self.markers = dict(msg["markers"])
        return {}

    def do_poll(self, _msg: dict) -> dict:
        out = []
        while True:
            try:
                out.append(self.events.get_nowait())
            except queue.Empty:
                break
        while self.client:
            try:
                m = self.client.inbox.get_nowait()
            except queue.Empty:
                break
            if m.get("type") == "state":
                self.last_state = m
                if m.get("phase") != "over":
                    self.replay = None
            elif m.get("type") == "replay":
                if (self.last_state or {}).get("phase") != "over":
                    continue  # a rematch has already begun
                # Kept here; the screen only fetches the step it is showing.
                try:
                    self.replay = Replay(m.get("data"))
                except ValueError:
                    continue
                m = {"type": "replay", **self.replay_info()}
            out.append(m)
            if m.get("type") == "disconnected":
                self.client = None
        return {"events": out}

    def replay_info(self) -> dict:
        r = self.replay
        return {"viewers": r.viewers, "names": r.names,
                "texts": {v: r.texts(v) for v in r.viewers}}

    def do_replay_step(self, msg: dict) -> dict:
        if self.replay is None:
            raise ValueError("there is no replay")
        return self.replay.state(int(msg["step"]), str(msg["viewer"]))

    # ---------------------------------------------------------------- files
    # The Android side asks where to save or open; see MainActivity.
    def do_save_ruleset(self, msg: dict) -> dict:
        return {"name": "My ruleset" + saves.EXTENSIONS[saves.RULESET],
                "text": saves.save_ruleset(msg["mods"])}

    def do_save_replay(self, msg: dict) -> dict:
        if self.replay is None:
            raise ValueError("there is no replay")
        return {"name": saves.replay_name(self.replay),
                "text": saves.save_replay(self.replay, msg.get("viewer"))}

    def opened(self, data: bytes, name: str) -> None:
        """The player picked a file in the lobby. The screen is told with the next poll."""
        if self.client:
            return
        try:
            got = saves.load(data)
        except ValueError as e:
            self.events.put({"type": "opened", "error": str(e)})
            return
        if got["kind"] == saves.REPLAY:
            self.replay = got.pop("replay")
            got.update(self.replay_info(), state=self.replay.final_state())
        self.events.put({"type": "opened", "name": name, **got})
