"""End-of-game replay: what each player saw at every step of the game.

The host records both players' views, and the full board, as the game goes on and sends them to
everyone once it is over. They travel compressed, because neighbouring steps
are nearly identical and a long game would otherwise be several megabytes.
"""

from __future__ import annotations

import base64
import json
import zlib
from typing import List

from .engine import BLACK, KINDS, WHITE, valid_position

MAX_BYTES = 64_000_000  # refuse absurd replays from a misbehaving host

FULL = "all"  # the viewer who sees everything

# The parts of a player's view that change from step to step.
VIEW_KEYS = ("phase", "turn", "pieces", "last_move", "in_check", "delayed", "fog")


def pack(data: dict) -> str:
    return base64.b64encode(zlib.compress(json.dumps(data).encode())).decode()


class Replay:
    """A received replay. Raises ValueError if the data is unusable."""

    def __init__(self, packed: str) -> None:
        try:
            unzip = zlib.decompressobj()
            raw = unzip.decompress(base64.b64decode(packed), MAX_BYTES)
            if unzip.unconsumed_tail:
                raise ValueError("replay too large")
            data = json.loads(raw)
            self.packed = packed
            self.names = {c: str(data["names"].get(c) or "")[:24] for c in (WHITE, BLACK)}
            self.modifiers = data["modifiers"]
            # Hosts older than version 1.10 don't send these two.
            self.rulesets = data.get("rulesets") or {c: self.modifiers for c in (WHITE, BLACK)}
            self.position = data.get("position")
            self.result = data["result"]
            self.steps: List[dict] = data["steps"]
            self.viewers = [str(v) for v in data["viewers"]]
            if not self.steps or not self.viewers:
                raise ValueError("empty replay")
            self._check()
        except (zlib.error, KeyError, TypeError, AttributeError, IndexError, RecursionError) as e:
            raise ValueError(f"bad replay: {e}") from e

    def _check(self) -> None:
        """Make sure every step can be drawn: a replay comes from another
        player's app, or from a file."""
        def square(sq) -> bool:
            return len(sq) == 2 and all(type(v) is int and 0 <= v < 8 for v in sq)

        ok = set(self.viewers) <= {WHITE, BLACK, FULL} and isinstance(self.modifiers, dict)
        ok = ok and (self.result is None or isinstance(self.result, dict))
        ok = ok and (self.position is None or valid_position(self.position))
        for c in (WHITE, BLACK):
            ok = ok and isinstance(self.rulesets[c], dict)
        for i in range(len(self.steps)):
            for v in self.viewers:
                s = self.state(i, v)
                ok = ok and isinstance(s["text"], str) and s["turn"] in (WHITE, BLACK)
                ok = ok and all(square(p["sq"]) and p["color"] in (WHITE, BLACK)
                                and type(p["id"]) is int and p["kind"] in KINDS + (None,)
                                and p.get("hint") in KINDS + (None,) for p in s["pieces"])
                ok = ok and all(map(square, (s["last_move"] or {}).values()))
                ok = ok and all(map(square, s["fog"] or []))
                ok = ok and all(k in KINDS for k in s["markers"].values())
        if not ok:
            raise ValueError("bad replay")

    def final_state(self) -> dict:
        """The end of the game as a live state, for showing a replay without a game."""
        return {**self.state(len(self) - 1, self.viewers[-1]), "you": None, "spectator": True,
                "rulesets": self.rulesets, "position": self.position, "ready": {}, "rematch": {},
                "log": [], "tries_left": None, "spectators": [], "allow_spectators": False}

    def __len__(self) -> int:
        return len(self.steps)

    def state(self, i: int, viewer: str) -> dict:
        """Step i as this viewer saw it, in the same form as a live state."""
        step = self.steps[i][viewer]
        return {**{k: step[k] for k in VIEW_KEYS}, "type": "state",
                "you": None if viewer == FULL else viewer,
                "names": self.names, "modifiers": self.modifiers, "result": self.result,
                "text": step["text"], "legal": [],
                "markers": {int(k): v for k, v in step["markers"].items()}}

    def texts(self, viewer: str) -> List[str]:
        """The one-line description of every step, as this viewer was told it."""
        return [s[viewer]["text"] for s in self.steps]
