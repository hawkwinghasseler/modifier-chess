"""Ruleset and replay files, the same on PC and Android.

Both are JSON. A ruleset file holds the lobby's choices in the form GameServer
takes them; a replay file holds the packed replay the host sent. Files get
passed around between players, so everything read from one is checked here
before it reaches the screen.
"""

from __future__ import annotations

import datetime
import json
import re
from typing import Optional

from .engine import BLACK, WHITE, valid_position
from .replay import Replay
from .server import MODIFIER_KEYS, normalize_rulesets

RULESET, REPLAY = "ruleset", "replay"
EXTENSIONS = {RULESET: ".mcrules", REPLAY: ".mcreplay"}
MAX_FILE = 32_000_000
APP = "Modifier Chess"
VERSION = 1


def _file(kind: str, **content) -> str:
    return json.dumps({"app": APP, "file": kind, "version": VERSION, **content}, indent=1) + "\n"


def save_ruleset(mods: dict) -> str:
    """The text of a ruleset file. `mods` is what GameServer takes: one
    ruleset for both sides, or {"w": ruleset, "b": ruleset}, and in either
    case the starting position as "position"."""
    rules = normalize_rulesets(mods)
    sides = {c: {k: True for k in MODIFIER_KEYS if rules[c][k]} for c in (WHITE, BLACK)}
    out = sides if WHITE in mods or BLACK in mods else sides[WHITE]
    if rules[WHITE]["custom_start"] and valid_position(mods.get("position")):
        out = {**out, "position": mods["position"]}
    return _file(RULESET, rules=out)


def save_replay(replay: Replay, viewer: Optional[str] = None) -> str:
    """The text of a replay file. `viewer`: whose view to open it with."""
    return _file(REPLAY, viewer=viewer, data=replay.packed)


def replay_name(replay: Replay) -> str:
    """A file name to suggest, without characters that some systems refuse."""
    names = [replay.names.get(c) or side for c, side in ((WHITE, "White"), (BLACK, "Black"))]
    text = f"{names[0]} vs {names[1]} {datetime.datetime.now():%Y-%m-%d %H.%M}"
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text).strip(". ") + EXTENSIONS[REPLAY]


def load(data: bytes) -> dict:
    """Read either kind of file. Raises ValueError, worded for the player.

    {"kind": "ruleset", "split": bool, "rules": {"w", "b"}, "position": str or None,
     "unknown": [modifiers this version doesn't have]}
    {"kind": "replay", "replay": Replay, "viewer": str}"""
    if len(data) > MAX_FILE:
        raise ValueError("This file is too large to be a ruleset or replay.")
    try:
        d = json.loads(data.decode("utf-8-sig"))
        ours = d["app"] == APP and d["file"] in EXTENSIONS
    except (ValueError, KeyError, TypeError, RecursionError):
        ours = False
    if not ours:
        raise ValueError("This isn't a Modifier Chess ruleset or replay.")
    if d["file"] == RULESET:
        return _load_ruleset(d.get("rules"))
    try:
        replay = Replay(d.get("data"))
    except ValueError:
        raise ValueError("This replay is damaged, or was made by a newer version of the app.") from None
    viewer = d.get("viewer")
    return {"kind": REPLAY, "replay": replay,
            "viewer": viewer if viewer in replay.viewers else replay.viewers[-1]}


def _load_ruleset(mods) -> dict:
    damaged = ValueError("This ruleset is damaged, or was made by a newer version of the app.")
    if not isinstance(mods, dict):
        raise damaged
    split = WHITE in mods or BLACK in mods
    sides = [mods.get(WHITE), mods.get(BLACK)] if split else [mods]
    if not all(isinstance(s, dict) for s in sides):
        raise damaged
    rules = normalize_rulesets(mods)
    position = mods.get("position") if rules[WHITE]["custom_start"] else None
    if position is not None and not valid_position(position):
        raise damaged  # rather than quietly playing from another position
    unknown = {k for s in sides for k, on in s.items() if on and k != "position" and k not in MODIFIER_KEYS}
    return {"kind": RULESET, "split": split, "rules": rules, "position": position,
            "unknown": sorted(unknown)}
