"""Computer opponent.

The bot joins the host's server as an ordinary client, so it is sent exactly
what a person in its seat would be sent and cannot see through hidden pieces,
fog, delayed moves or a secret king. What it isn't told it guesses, the way a
person would: from the starting position, from how pieces have moved, and from
which pieces are still unaccounted for.
"""

from __future__ import annotations

import os
import random
import subprocess
import sys
import threading
import time
import traceback
from typing import Dict, List, Optional, Set, Tuple

from .engine import (BLACK, BOTH, KINDS, POWER_ORDER, STANDARD_POSITION, WHITE, Board, Move,
                     Piece, Square, home_ranks, other, position_squares, shuffle_squares)
from .net import NetClient
from .server import apply_rules, needs_setup

LEVELS = ("easy", "medium", "hard")
LEVEL_LABELS = {"easy": "Easy", "medium": "Medium", "hard": "Hard"}

# level: (deepest search, seconds to think, random error in centipawns)
STRENGTH = {"easy": (1, 1.0, 90), "medium": (2, 2.0, 15), "hard": (6, 4.0, 0)}

VALUE = {"P": 100, "N": 320, "B": 330, "R": 500, "Q": 900, "K": 0}
KING_AS_PIECE = 300  # an ordinary king that isn't the royal piece (Secret King)
MATE = 100_000
SURE = 2_500  # most a guessed-at position may count, so a hunch isn't taken for a win
GHOST = 100_000  # ids from here on are pieces imagined in the fog


class OutOfTime(Exception):
    pass


# =================================================================== search
class Search:
    """Alpha-beta over the shared engine's move generator. Inside the search
    kings may be captured (that is the loss), which avoids slow legality checks."""

    def __init__(self, board: Board, deadline: float, stopped=lambda: False) -> None:
        self.b = board.clone()
        self.b.king_capture = BOTH
        self.no_check = board.king_capture  # the sides that can't be in check
        # Sides that fight to the last piece, because they have no king at all.
        self.kingless = {c for c in BOTH if c not in board.royal and not any(
            p.is_king() for _, p in board.pieces(c))}
        self.deadline = deadline
        self.stopped = stopped
        self.nodes = 0
        self.score = sum(self.worth(p, sq) for sq, p in self.b.squares.items())

    def worth(self, p: Piece, sq: Square) -> int:
        """Value of a piece on a square, positive for White."""
        f, r = sq
        up = r if p.color == WHITE else 7 - r
        centre = 3.5 - max(abs(f - 3.5), abs(r - 3.5))  # 0 at the edge, 3 in the middle
        v = VALUE[p.kind]
        if self.b.is_royal(p):
            v += (30 - 12 * up if len(self.b.squares) > 12 else 8 * centre)
        elif p.kind == "K":
            v += KING_AS_PIECE
        if p.kind == "P":
            v += 4 * up * up // 2 + (6 * centre if up > 1 else 0)
        elif p.kind in ("N", "B"):
            v += 12 * centre - (12 if up == 0 else 0)
        elif p.kind == "Q":
            v += 4 * centre
        elif p.kind == "R":
            v += 20 if up == 6 else 0
        if p.mount is not None:
            v += 300 + 8 * centre
        return int(v) if p.color == WHITE else -int(v)

    def make(self, m: Move) -> tuple:
        b, sq = self.b, self.b.squares
        p = sq[m.frm]
        undo = (m, p, p.kind, p.moved, p.mount, b.ep_target, self.score, b.turn)
        victim_sq = m.en_passant or m.to
        victim = sq.get(victim_sq)
        score = self.score - self.worth(p, m.frm)
        if victim is not None:
            score -= self.worth(victim, victim_sq)
            del sq[victim_sq]
        del sq[m.frm]
        if m.mounts:
            p.mount = victim
        p.kind = b.kind_after(p, m, None if m.mounts else victim)
        p.moved = True
        sq[m.to] = p
        if m.castle_rook:
            rf, rt = m.castle_rook
            rook = sq.pop(rf)
            sq[rt] = rook
            rook.moved = True
            score += 40 if p.color == WHITE else -40
        b.ep_target = (m.frm[0], (m.frm[1] + m.to[1]) // 2) if m.double_step else None
        b.turn = other(b.turn)
        self.score = score + self.worth(p, m.to)
        return undo + (victim_sq, victim)

    def unmake(self, undo: tuple) -> None:
        m, p, kind, moved, mount, ep, score, turn, victim_sq, victim = undo
        b, sq = self.b, self.b.squares
        del sq[m.to]
        p.kind, p.moved, p.mount = kind, moved, mount
        sq[m.frm] = p
        if victim is not None:
            sq[victim_sq] = victim
        if m.castle_rook:
            rf, rt = m.castle_rook
            rook = sq.pop(rt)
            rook.moved = False
            sq[rf] = rook
        b.ep_target, self.score, b.turn = ep, score, turn

    def evaluate(self) -> int:
        score = self.score
        if len(self.b.squares) <= 6 and abs(score) > 350:
            score += self.mop_up(WHITE if score > 0 else BLACK)
        return score if self.b.turn == WHITE else -score

    def mop_up(self, winner: str) -> int:
        """With a won endgame, drive the losing king to the edge and close in."""
        a, z = self.b.king_square(winner), self.b.king_square(other(winner))
        if not a or not z:
            return 0
        edge = abs(z[0] - 3.5) + abs(z[1] - 3.5)
        near = 14 - abs(a[0] - z[0]) - abs(a[1] - z[1])
        bonus = int(12 * edge + 6 * near)
        return bonus if winner == WHITE else -bonus

    def moves(self, captures_only: bool = False) -> List[Move]:
        b = self.b
        out = []
        for sq in [s for s, p in b.squares.items() if p.color == b.turn]:
            for m in b.pseudo_moves_for(sq):
                if m.promo not in (None, "Q"):
                    continue
                if m.mounts:
                    gain = 0
                else:
                    victim = b.squares.get(m.en_passant or m.to)
                    gain = 0
                    if victim is not None:
                        gain = 10_000 if b.is_royal(victim) else (
                            VALUE[victim.kind] or KING_AS_PIECE) + (320 if victim.mount else 0)
                        gain = gain * 10 - VALUE[b.squares[sq].kind] // 10 + 1
                if m.promo:
                    gain += 8000
                if gain or not captures_only:
                    out.append((gain, m))
        out.sort(key=lambda e: -e[0])
        return [m for _, m in out]

    def tick(self) -> None:
        self.nodes += 1
        if self.nodes % 64 == 0 and (time.monotonic() > self.deadline or self.stopped()):
            raise OutOfTime

    def takes_king(self, m: Move) -> bool:
        victim = self.b.squares.get(m.to)
        if victim is None or m.mounts:
            return False
        return self.b.is_royal(victim) or (victim.color in self.kingless and sum(
            p.color == victim.color for p in self.b.squares.values()) == 1)

    def quiet(self, alpha: int, beta: int, ply: int, left: int = 6) -> int:
        self.tick()
        best = self.evaluate()
        if best >= beta or left == 0:
            return best
        alpha = max(alpha, best)
        for m in self.moves(captures_only=True):
            if self.takes_king(m):
                return MATE - ply
            undo = self.make(m)
            try:
                v = -self.quiet(-beta, -alpha, ply + 1, left - 1)
            finally:
                self.unmake(undo)
            if v > best:
                best = v
                if v >= beta:
                    break
                alpha = max(alpha, v)
        return best

    def negamax(self, depth: int, alpha: int, beta: int, ply: int) -> int:
        if depth <= 0:
            return self.quiet(alpha, beta, ply)
        self.tick()
        moves = self.moves()
        best = -MATE * 2
        for m in moves:
            if self.takes_king(m):
                return MATE - ply
            undo = self.make(m)
            try:
                v = -self.negamax(depth - 1, -beta, -alpha, ply + 1)
            finally:
                self.unmake(undo)
            if v > best:
                best = v
                if v >= beta:
                    break
                alpha = max(alpha, v)
        if not moves:
            return 0
        if best <= -(MATE - ply - 2) and self.b.turn not in self.no_check \
                and not self.b.in_check(self.b.turn):
            return 0  # every move loses the king but it isn't attacked: stalemate
        return best

    def score_root(self, moves: List[Move], depth: int) -> Dict[Tuple[Square, Square], int]:
        """An exact score for every root move, best guesses first."""
        out = {}
        for m in moves:
            if self.takes_king(m):
                out[(m.frm, m.to)] = MATE
                continue
            undo = self.make(m)
            try:
                if depth == 0:
                    out[(m.frm, m.to)] = -self.evaluate()
                    continue
                # A window wide enough to rank near-equal moves, but no wider.
                top = max(out.values(), default=-2 * MATE)
                v = -self.negamax(depth - 1, -2 * MATE, -(top - 60), 1)
            finally:
                self.unmake(undo)
            out[(m.frm, m.to)] = v
        return out


# ================================================================== beliefs
class Memory:
    """What the bot has worked out so far in one game."""

    def __init__(self, me: str, rules: Dict[str, dict], rng: random.Random,
                 position: Optional[str] = None) -> None:
        self.me, self.foe = me, other(me)
        self.rules = rules
        self.mods, self.foe_mods = mods, foe_mods = rules[self.me], rules[self.foe]
        self.rng = rng
        self.kinds: Dict[int, str] = {}  # piece id -> kind known for certain
        self.maybe: Dict[int, Set[str]] = {}  # piece id -> kinds it could still be
        # Skinwalker: what a piece can have started as, once that may differ from what it is.
        self.origin: Dict[int, Set[str]] = {}
        self.before: Dict[int, dict] = {}  # the pieces in the previous state
        self.first: Dict[int, Square] = {}
        self.moved: Set[int] = set()
        self.not_royal: Set[int] = set()  # enemy pieces that can't be the secret king
        self.last_move: Optional[tuple] = None
        self.shown: Dict[int, dict] = {}  # enemy pieces in the newest state
        self.ghosts: List[Tuple[Square, str]] = []  # enemy pieces last known to be in the fog
        self.board: Optional[Board] = None  # the previous belief, for judging enemy moves
        # Both players know which pieces each side has and where they are put.
        self.start = {c: position_squares(position or STANDARD_POSITION, c)
                      for c in (WHITE, BLACK)}
        shuffled = {WHITE: mods["random_white"], BLACK: mods["random_black"]}
        # Starting squares that may hold another piece by the time the game begins.
        self.unsure = {c: set(self.start[c]) if shuffled[c] else set() for c in (WHITE, BLACK)}
        if foe_mods["rearrange"]:
            self.unsure[self.foe] |= {sq for sq in self.start[self.foe]
                                      if sq[1] in home_ranks(self.foe)}
        if mods["fog_of_war"]:
            start, unsure = self.start[self.foe], self.unsure[self.foe]
            squares, kinds = list(unsure), [start[sq] for sq in unsure]
            if shuffled[self.foe]:
                squares = rng.sample(shuffle_squares(
                    self.foe, len(kinds), () if shuffled[me] else self.start[me]), len(kinds))
            rng.shuffle(kinds)
            self.ghosts = [(sq, kind) for sq, kind in start.items() if sq not in unsure]
            self.ghosts += zip(squares, kinds)

    def update(self, state: dict) -> None:
        """Take in a new state from the server."""
        pieces = {p["id"]: p for p in state["pieces"]}
        lm = state["last_move"] or {}
        lm = (tuple(lm["from"]), tuple(lm["to"])) if len(lm) == 2 else None
        if state["phase"] == "playing" and self.mods["delayed_reveal"]:
            self.board = None  # the shown boards skip moves, so there is nothing to compare
        for pid, p in pieces.items():
            sq = tuple(p["sq"])
            if pid not in self.first:
                self.first[pid] = sq
                # Everyone knows where the pieces start, unless they were shuffled.
                start = self.start[p["color"]]
                if (p["kind"] is None and sq in start and sq not in self.unsure[p["color"]]
                        and not self.mods["fog_of_war"]):
                    self.kinds[pid] = start[sq]
            elif sq != self.first[pid] and state["phase"] != "setup":
                self.moved.add(pid)
            elif state["phase"] == "setup":
                self.first[pid] = sq
        if lm and lm != self.last_move and self.board is not None:
            self.judge_move(pieces, lm)
        if state["phase"] == "playing":
            self.change_skins(pieces, lm)
        for pid, p in pieces.items():
            if p["kind"]:
                self.kinds[pid] = p["kind"]
                self.origin.setdefault(pid, {p["kind"]})
                if "royal" in p and not self.rules[p["color"]]["secret_king"]:  # Skinwalker's crown
                    self.origin[pid] = {"K"} if p["royal"] else (self.origin[pid] - {"K"} or {"P"})
                continue
            maybe = self.maybe.setdefault(pid, set(KINDS))
            if p["hint"]:
                if p["certain"]:
                    self.kinds[pid] = p["hint"]
                    continue
                maybe &= set(POWER_ORDER[POWER_ORDER.index(p["hint"]):])
            # A pawn that reached the far side was promoted.
            far = 7 if p["color"] == WHITE else 0
            if p["sq"][1] == far and self.kinds.get(pid, "P") == "P" and pid in self.moved:
                if self.kinds.pop(pid, None):
                    self.origin.setdefault(pid, {"P"})
                    self.maybe[pid] = {"Q"}
            if len(self.maybe[pid]) == 1:
                self.kinds[pid] = next(iter(self.maybe[pid]))
        self.update_fog(state, pieces)
        self.last_move = lm

    def started_as(self, pid: int) -> Set[str]:
        """The kinds a piece can have started the game as."""
        if pid in self.origin:
            return self.origin[pid]
        kind = self.kinds.get(pid)
        return {kind} if kind else set(self.maybe.get(pid) or KINDS)

    def change_skins(self, pieces: Dict[int, dict], lm: Optional[tuple]) -> None:
        """Skinwalker: work out what the pieces that just captured have become."""
        gone = {pid: p for pid, p in self.before.items() if pid not in pieces}
        self.before = pieces
        spots = {tuple(p["sq"]) for p in gone.values()} | ({lm[1]} if lm else set())
        changed = []
        for pid, p in pieces.items():
            # In the fog, enemy pieces also disappear by walking out of sight.
            victims = [v for v, q in gone.items() if q["color"] != p["color"] and not (
                self.mods["fog_of_war"] and p["color"] == self.me and q["sq"] != p["sq"])]
            if tuple(p["sq"]) in spots and victims and self.rules[p["color"]]["skinwalker"]:
                # With delayed reveal two moves arrive at once, but only one of each side's.
                changed.append((pid, self.started_as(victims[0]), self.started_as(pid)))
        for pid, became, was in changed:
            self.origin[pid] = was
            self.kinds.pop(pid, None)
            self.maybe[pid] = set(became)
            if len(became) == 1:
                self.kinds[pid] = next(iter(became))

    def judge_move(self, pieces: Dict[int, dict], lm: tuple) -> None:
        """Narrow down a hidden piece from the move it just made."""
        mover = next((p for p in pieces.values() if tuple(p["sq"]) == lm[1]), None)
        if mover is None or mover["kind"] or lm[0] not in self.board.squares:
            return
        if self.board.squares[lm[0]].id != mover["id"]:
            return
        for sq in [sq for sq, p in self.board.squares.items() if p.id >= GHOST]:
            del self.board.squares[sq]  # a guess shouldn't rule anything out
        could = set(self.board.candidate_kinds_for(Move(*lm)))
        if self.mods["fog_of_war"] and abs(lm[0][0] - lm[1][0]) <= 1:
            could.add("P")  # it may have taken something unseen
        if lm[0][1] == lm[1][1] and abs(lm[0][0] - lm[1][0]) == 2:
            could.add("K")  # it may have castled
        maybe = self.maybe.setdefault(mover["id"], set(KINDS))
        self.maybe[mover["id"]] = (maybe & could) or maybe
        if self.kinds.get(mover["id"]) not in could | {None}:
            del self.kinds[mover["id"]]

    def refused(self, frm: Square, to: Square) -> None:
        """Our own hidden piece could not make this move, so rule out the kinds
        that could have."""
        if (self.board is None or self.mods["fog_of_war"] or frm not in self.board.squares
                or (self.mods["saddles"] and to in self.board.squares
                    and self.board.squares[to].color == self.me)):
            return
        pid = self.board.squares[frm].id
        if self.kinds.get(pid) is None and pid in self.maybe:
            could = set(self.board.candidate_kinds_for(Move(frm, to)))
            self.maybe[pid] = (self.maybe[pid] - could) or self.maybe[pid]

    def update_fog(self, state: dict, pieces: Dict[int, dict]) -> None:
        if state["fog"] is None:
            return
        seen = {tuple(s) for s in state["fog"]}
        foes = {pid: p for pid, p in pieces.items() if p["color"] == self.foe}
        captured_at = tuple((state["last_move"] or {}).get("to", (9, 9)))
        mine_now = {tuple(p["sq"]) for p in pieces.values() if p["color"] == self.me}
        for pid, p in self.shown.items():  # went out of sight, unless we just took it
            if pid not in foes and not (captured_at == tuple(p["sq"]) and captured_at in mine_now):
                self.ghosts.append((tuple(p["sq"]), self.kinds.get(pid, "P")))
        for pid, p in foes.items():
            if pid not in self.shown and self.ghosts:  # one of the ghosts has shown itself
                sq, kind = tuple(p["sq"]), self.kinds.get(pid)
                self.ghosts.remove(min(self.ghosts, key=lambda g: (
                    kind is not None and g[1] != kind, abs(g[0][0] - sq[0]) + abs(g[0][1] - sq[1]))))
        taken = {tuple(p["sq"]) for p in pieces.values()}
        kept: List[Tuple[Square, str]] = []
        for sq, kind in self.ghosts:
            if sq in seen or sq in taken:  # it isn't there any more, so it went somewhere near
                dark = [(f, r) for f in range(8) for r in range(8)
                        if (f, r) not in seen and (f, r) not in taken]
                if not dark:
                    continue
                self.rng.shuffle(dark)
                sq = min(dark, key=lambda d: abs(d[0] - sq[0]) + abs(d[1] - sq[1]))
            taken.add(sq)
            kept.append((sq, kind))
        self.ghosts = kept
        self.shown = foes

    def imagine(self, state: dict) -> Board:
        """One complete position consistent with everything known."""
        b = Board()
        b.turn = self.me
        apply_rules(b, self.rules)
        pool = {c: {k: list(self.start[c].values()).count(k) for k in KINDS}
                for c in (WHITE, BLACK)}
        unknown = []
        for p in state["pieces"]:
            kind = self.kinds.get(p["id"])
            if kind:
                was = self.started_as(p["id"])
                if len(was) == 1:
                    pool[p["color"]][next(iter(was))] -= 1
            else:
                unknown.append(p)
        guess: Dict[int, str] = {}
        self.rng.shuffle(unknown)
        unknown.sort(key=lambda p: len(self.maybe[p["id"]]))
        for p in unknown:
            left, maybe = pool[p["color"]], self.maybe[p["id"]]
            options = [k for k in KINDS if k in maybe and left[k] > 0] or \
                list(maybe) or list(KINDS)
            kind = self.rng.choices(options, [max(left[k], 1) for k in options])[0]
            left[kind] -= 1
            guess[p["id"]] = kind
        for p in state["pieces"]:
            pid = p["id"]
            piece = Piece(pid, p["color"], self.kinds.get(pid) or guess[pid], pid in self.moved)
            if pid in self.origin:
                piece.born = self.rng.choice(sorted(self.origin[pid]))
            if p["mounted"]:
                piece.mount = Piece(-pid, p["color"], "N", True)
            b.squares[tuple(p["sq"])] = piece
            if p.get("royal") and self.rules[p["color"]]["secret_king"]:
                b.royal[p["color"]] = pid
        for i, (sq, kind) in enumerate(self.ghosts):
            if sq not in b.squares:
                b.squares[sq] = Piece(GHOST + i, self.foe, kind)
        if self.foe_mods["secret_king"]:
            self.guess_royal(b, state)
        lm = state["last_move"] or {}
        if len(lm) == 2 and lm["from"][0] == lm["to"][0] and abs(lm["from"][1] - lm["to"][1]) == 2:
            p = b.squares.get(tuple(lm["to"]))
            if p and p.kind == "P":
                b.ep_target = (lm["to"][0], (lm["from"][1] + lm["to"][1]) // 2)
        return b

    def guess_royal(self, b: Board, state: dict) -> None:
        foes = [(sq, p) for sq, p in b.pieces(self.foe)]
        if self.foe not in b.king_capture and state["last_move"]:
            # The opponent may not leave their king attacked, so nothing we
            # could take right now is their king.
            b.royal[self.foe] = -1
            for sq, p in foes:
                if p.id not in self.not_royal and b.is_attacked(sq, self.me):
                    if all(self.kinds.get(q.id) for _, q in b.pieces()):
                        self.not_royal.add(p.id)
        options = [p for _, p in foes if p.id not in self.not_royal] or [p for _, p in foes]
        if options:
            b.royal[self.foe] = self.rng.choices(
                options, [2 if p.kind == "K" else 1 for p in options])[0].id


# ====================================================================== bot
class Bot:
    """Plays one seat on a server until closed. Accepts every rematch."""

    def __init__(self, port: int, level: str = "medium", host: str = "127.0.0.1",
                 pause: float = 0.7, seed: Optional[int] = None) -> None:
        client = NetClient()
        client.connect(host, port)
        self.begin(client, level, pause, seed)
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def begin(self, client, level: str, pause: float = 0.7, seed: Optional[int] = None) -> None:
        """Take a seat through `client`, which has send and an inbox like NetClient."""
        self.level = level if level in LEVELS else "medium"
        self.pause = pause
        self.rng = random.Random(seed)
        self.client = client
        self.closed = False
        self.memory: Optional[Memory] = None
        self.state: Optional[dict] = None
        self.phase = ""
        self.tried: Set[Tuple[Square, Square]] = set()
        self.seen: Dict[tuple, int] = {}  # our own past positions, to avoid shuffling about
        self.sent: Optional[Tuple[Square, Square]] = None  # move the server hasn't answered yet
        self.was_delayed = False
        self.setup_sent = False
        self.client.send({"type": "hello", "name": f"Computer ({LEVEL_LABELS[self.level]})"})

    def close(self) -> None:
        self.closed = True
        self.client.close()

    def _loop(self) -> None:
        while not self.closed and self.catch_up(self.client.inbox.get()):
            pass

    def catch_up(self, msg: dict) -> bool:
        """Take in this message and everything else that has arrived, and then
        act. Returns False once the game is gone."""
        while True:
            kind = msg.get("type")
            if kind == "disconnected":
                return False
            if kind == "state":
                self.take(msg)
            elif kind == "error":
                self.refusal()
            if self.client.inbox.empty():
                break
            msg = self.client.inbox.get()
        if self.state:
            self.act()
        return True

    def refusal(self) -> None:
        """The error for a refused move arrives right after the new state."""
        s = self.state
        if self.sent and s and s["phase"] == "playing" and s["turn"] == s["you"]:
            if not self.was_delayed:
                self.memory.refused(*self.sent)
            self.sent = None

    def take(self, state: dict) -> None:
        if self.memory is None or (self.phase in ("over", "waiting") and
                                   state["phase"] in ("setup", "playing")):
            self.memory = Memory(state["you"], state["rulesets"], self.rng,
                                 state["position"])
            self.setup_sent = False
            self.tried.clear()
            self.seen.clear()
        self.phase = state["phase"]
        self.state = state
        if state["phase"] != "playing" or state["turn"] != state["you"]:
            self.tried.clear()
            self.sent = None  # our move was played, or the turn was lost
        if self.phase in ("setup", "playing"):
            self.memory.update(state)
            self.memory.board = self.memory.imagine(state)

    def act(self) -> None:
        s = self.state
        me = s["you"]
        if s["phase"] == "setup" and not self.setup_sent and needs_setup(self.memory.mods):
            self.setup_sent = True
            self.set_up()
        elif s["phase"] == "over" and s["rematch"][other(me)] and not s["rematch"][me]:
            self.client.send({"type": "rematch"})
        elif s["phase"] == "playing" and s["turn"] == me:
            if self.sent:
                return  # e.g. someone started watching while our move is on its way
            start = time.monotonic()
            try:
                move = self.choose()
            except Exception:  # better an odd move than an opponent that never answers
                traceback.print_exc()
                move = self.last_resort(None)
            if move is None or self.closed:
                return
            left = self.pause - (time.monotonic() - start)
            if left > 0 and not self.tried:
                time.sleep(left)
            self.tried.add(move)
            self.sent, self.was_delayed = move, s["delayed"]
            self.client.send({"type": "move", "from": list(move[0]), "to": list(move[1]),
                              "promo": "Q"})

    def set_up(self) -> None:
        me = self.state["you"]
        mine = [p for p in self.state["pieces"] if p["color"] == me]
        mods, foe_mods = self.memory.mods, self.memory.foe_mods
        # Only worth it if it keeps something from the opponent.
        secret = mods["secret_king"] or foe_mods["hide_opponent"] or foe_mods["fog_of_war"]
        if mods["rearrange"] and secret:
            home = [tuple(p["sq"]) for p in mine if p["sq"][1] in home_ranks(me)]
            for _ in range(self.rng.randint(4, 8) if len(home) > 1 else 0):
                a, z = self.rng.sample(home, 2)
                self.client.send({"type": "setup_move", "from": list(a), "to": list(z)})
        if mods["secret_king"]:
            # Mostly something that can stay out of trouble, but never predictable.
            kinds = self.memory.kinds
            weights = [{"Q": 1, "K": 3, "R": 4, "N": 2, "B": 3, "P": 2}[kinds.get(p["id"], "P")]
                       for p in mine]
            self.client.send({"type": "set_royal", "id": self.rng.choices(mine, weights)[0]["id"]})
        time.sleep(self.pause)
        self.client.send({"type": "ready"})

    # -------------------------------------------------------------- choosing
    def choose(self) -> Optional[Tuple[Square, Square]]:
        s = self.state
        depth, seconds, noise = STRENGTH[self.level]
        mem = self.memory
        unsure = bool(mem.ghosts) or s["delayed"] or mem.foe_mods["secret_king"] or any(
            p["id"] not in mem.kinds for p in s["pieces"])
        worlds = 1 if not unsure else {"easy": 2, "medium": 4, "hard": 6}[self.level]
        # After a refused move think again, but ever more briefly.
        deadline = time.monotonic() + seconds / (1 + 2 * len(self.tried))
        totals: Dict[Tuple[Square, Square], List[float]] = {}
        for i in range(worlds):
            if self.closed:
                return None
            board = mem.imagine(s)
            share = time.monotonic() + (deadline - time.monotonic()) / (worlds - i)
            for mv, v in self.rank(board, depth, share).items():
                totals.setdefault(mv, []).append(v if worlds == 1 else max(-SURE, min(SURE, v)))
        allowed = {(tuple(f), tuple(t)) for f, t in s["legal"]} or None
        best, best_value = None, 0.0
        for mv, values in totals.items():
            if mv in self.tried or (allowed and mv not in allowed):
                continue
            # A move that is impossible in some worlds is a gamble, and a bad
            # one when refused moves are counted.
            v = sum(values) / len(values) - (60 if s["tries_left"] else 15) * (worlds - len(values))
            v += self.rng.uniform(-noise, noise) - 40 * self.seen.get(self.position_after(mv), 0)
            v += self.rng.random()
            if best is None or v > best_value:
                best, best_value = mv, v
        if best is None:
            best = self.last_resort(allowed)
        if best is not None:
            key = self.position_after(best)
            self.seen[key] = self.seen.get(key, 0) + 1
        return best

    def rank(self, board: Board, depth: int, deadline: float) -> Dict[Tuple[Square, Square], int]:
        moves = [m for m in board.legal_moves() if m.promo in (None, "Q")]
        if not moves:
            return {}
        search = Search(board, deadline, lambda: self.closed)
        scores = search.score_root(moves, 0)
        for d in range(1, depth + 1):
            moves.sort(key=lambda m: -scores[(m.frm, m.to)])
            try:
                scores = search.score_root(moves, d)
            except OutOfTime:
                break
            if max(scores.values()) > MATE - 50:
                break
        return scores

    def position_after(self, mv: Tuple[Square, Square]) -> tuple:
        own = {tuple(p["sq"]) + (p["id"],) for p in self.state["pieces"]
               if p["color"] == self.state["you"]}
        moved = {(mv[1] + (x[2],) if x[:2] == mv[0] else x) for x in own}
        return tuple(sorted(moved))

    def last_resort(self, allowed) -> Optional[Tuple[Square, Square]]:
        """Its picture of the board is wrong: try anything not yet refused."""
        if allowed:
            options = list(allowed - self.tried)
        else:
            options = [(tuple(p["sq"]), (f, r)) for p in self.state["pieces"]
                       if p["color"] == self.state["you"] for f in range(8) for r in range(8)
                       if (tuple(p["sq"]), (f, r)) not in self.tried]
        return self.rng.choice(options) if options else None


class BotProcess:
    """A Bot in a Python process of its own, so that its thinking doesn't make
    the window stutter. It exits by itself when the server closes."""

    def __init__(self, port: int, level: str) -> None:
        if not sys.executable:
            raise OSError("no Python program to run")
        self.process = subprocess.Popen(
            [sys.executable, "-m", "modifier_chess.bot", str(port), level],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def close(self) -> None:
        self.process.terminate()
        self.process.wait()


def start_bot(port: int, level: str):
    try:
        return BotProcess(port, level)
    except OSError:
        return Bot(port, level)


if __name__ == "__main__":
    Bot(int(sys.argv[1]), sys.argv[2]).thread.join()
