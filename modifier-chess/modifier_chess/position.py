"""Editing a custom starting position. Both apps' editors use these.

A position is the 64-character text described in engine.py. With `mirror`, every
change to one side is copied for the other side on the opposite rank.
"""

from __future__ import annotations

from .engine import (BLACK, KINDS, STANDARD_POSITION, WHITE, Board, other, position_squares,
                     valid_position)
from .server import apply_rules, normalize_rulesets

# Ready-made armies: one side's half, from its back rank forwards.
_PAWNS, _HALF = "P" * 8, "." * 16
PRESETS = {
    "Standard": STANDARD_POSITION[:32],
    "Pawns": "....K..." + _PAWNS + _HALF,
    "Knights": "NNNNKNNN" + _PAWNS + _HALF,
    "Queens": "QQQQKQQQ" + _PAWNS + _HALF,
    "Kings": "RNKQKKNR" + _PAWNS + _HALF,
    "Horde": "P" * 24 + ".PP..PP.",
    "Empty": "." * 32,
}
NAMES = {"P": "pawn", "N": "knight", "B": "bishop", "R": "rook", "Q": "queen", "K": "king"}


def opposite(i: int) -> int:
    """The same file on the opposite rank."""
    return i ^ 56


def side_char(color: str, kind: str) -> str:
    return kind if color == WHITE else kind.lower()


def place(position: str, i: int, char: str, mirror: bool) -> str:
    """Put a piece on a square, or clear it with "."."""
    out = list(position)
    out[i] = char
    if mirror:
        out[opposite(i)] = char.swapcase()
    return "".join(out)


def move(position: str, a: int, b: int, mirror: bool) -> str:
    """Move a piece, swapping it with whatever stands on the target."""
    out = list(position)
    out[a], out[b] = out[b], out[a]
    if mirror and b != opposite(a):
        a, b = opposite(a), opposite(b)
        out[a], out[b] = out[b], out[a]
    return "".join(out)


def mirrored(position: str, color: str) -> str:
    """Give the other side a copy of this side's pieces. Where the two would
    collide, the piece nearest its own side stays."""
    out = ["."] * 64
    squares = position_squares(position, color)
    for (f, r), kind in sorted(squares.items(), key=lambda e: e[0][1] if color == WHITE else -e[0][1]):
        i = r * 8 + f
        if out[i] == ".":
            out[i] = side_char(color, kind)
            out[opposite(i)] = side_char(other(color), kind)
    return "".join(out)


def use_preset(position: str, name: str, color: str, mirror: bool) -> str:
    """Give one side, or with `mirror` both, a ready-made army."""
    sides = (WHITE, BLACK) if mirror else (color,)
    out = ["." if mirror or (ch.isupper() == (color == WHITE)) else ch for ch in position]
    for c in sides:
        for i, kind in enumerate(PRESETS[name]):
            if kind != ".":
                out[i if c == WHITE else opposite(i)] = side_char(c, kind)
    return "".join(out)


def describe(position: str, color: str) -> str:
    """A side's pieces in words: "8 pawns, 2 knights, 1 king"."""
    kinds = list(position_squares(position, color).values())
    return ", ".join(f"{kinds.count(k)} {NAMES[k]}{'s' if kinds.count(k) > 1 else ''}"
                     for k in KINDS if k in kinds) or "nothing"


def remark(position: str, mods: dict) -> str:
    """What the host should know before using this position, or ""."""
    if not valid_position(position):
        return "Each side needs at least one piece."
    rules = normalize_rulesets(mods)
    board = Board.standard(position=position)
    apply_rules(board, rules)
    state, _ = board.status()
    notes = []
    moved = any(rules[c][k] for c in rules for k in ("random_white", "random_black", "rearrange"))
    if state == "insufficient" or (state != "playing" and not moved):
        notes.append({"insufficient": "Neither side could win this, so it would be a draw at once.",
                      "checkmate": "White starts in checkmate, so the game would end at once.",
                      "stalemate": "White can't move, so it would be a draw at once.",
                      }.get(state, "The game would end at once."))
    for c, side in ((WHITE, "White"), (BLACK, "Black")):
        kings = position_squares(position, c).items()
        count = sum(kind == "K" for _, kind in kings)
        if rules[c]["secret_king"]:
            continue
        if count == 0:
            notes.append(f"{side} has no king and loses when all its pieces are captured.")
        elif count > 1:
            notes.append(f"{side} loses when " + ("its last king falls." if rules[c]["last_king"]
                                                  else "any of its kings falls."))
    return " ".join(notes)
