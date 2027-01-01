"""Host-authoritative game server.

The hosting player's app runs this in the background and connects to it
over loopback like any other client. The server alone knows every piece's
identity and sends each player only what that player is allowed to see,
so hidden-identity modifiers cannot be defeated by reading network traffic.

If the host allows spectators, a client can say {"type": "spectate"} instead
of "hello". Spectators get the whole truth plus both players' own views, and
nothing they send afterwards has any effect.

Browsers can join too: see webhost.py. They reach the same port, and once
connected they speak the same messages as the apps.
"""

from __future__ import annotations

import random
import secrets
import socket
import threading
from typing import Dict, List, Optional

from . import webhost
from .engine import (BLACK, BOTH, KINDS, WHITE, Board, Move, home_ranks, other, sq_name,
                     valid_position)
from .net import Connection
from .replay import FULL, VIEW_KEYS, pack

MODIFIER_KEYS = ("hide_opponent", "hide_own", "markers", "auto_reveal",
                 "custom_start", "last_king", "rearrange", "random_white", "random_black",
                 "fog_of_war", "secret_king", "delayed_reveal", "knightmare", "saddles",
                 "energetic", "charge", "skinwalker", "three_strikes")

MODIFIER_LABELS = {
    "hide_opponent": "Can't see opponent's pieces",
    "hide_own": "Can't see own pieces",
    "markers": "Guess markers",
    "auto_reveal": "Auto-reveal by movement",
    "custom_start": "Custom starting pieces",
    "last_king": "Last king standing",
    "rearrange": "Free rearrangement before the match",
    "random_white": "White's pieces randomly arranged",
    "random_black": "Black's pieces randomly arranged",
    "fog_of_war": "Fog of war",
    "secret_king": "Secret King",
    "delayed_reveal": "Delayed reveal",
    "knightmare": "Knightmare",
    "saddles": "Saddles",
    "energetic": "Energetic",
    "charge": "Charge!",
    "skinwalker": "Skinwalker",
    "three_strikes": "Three strikes",
}

MAX_SPECTATORS = 4
# How long a browser player's seat is kept after their connection drops. Phones
# cut a web page off when the player switches apps or locks the screen.
RETURN_SECONDS = 180
# Three strikes: when something is hidden, a refused move tells you something,
# so only this many are allowed in a turn: the last one costs you the turn.
MAX_REFUSED = 3
# A side with any of these on isn't told about check and can't be checkmated;
# its king has to be captured. A warning would give away a king, or the
# opponent's unseen move.
NO_CHECK_KEYS = ("fog_of_war", "hide_own", "hide_opponent", "delayed_reveal")


def normalize_modifiers(mods: dict) -> dict:
    out = {k: bool(mods.get(k, False)) for k in MODIFIER_KEYS}
    if not (out["hide_opponent"] or out["hide_own"]):
        out["markers"] = out["auto_reveal"] = False
    if not out["custom_start"]:  # the only way to have more than one king
        out["last_king"] = False
    if not any(out[k] for k in NO_CHECK_KEYS):  # nothing is hidden
        out["three_strikes"] = False
    return out


def normalize_rulesets(mods: dict) -> Dict[str, dict]:
    """One ruleset for each colour. `mods` is either a single ruleset for both
    sides, or {"w": ruleset, "b": ruleset}. A ruleset says what its own side's
    player can see and do, and how that side's pieces move."""
    split = WHITE in mods or BLACK in mods
    given = {c: (mods.get(c) or {}) if split else mods for c in (WHITE, BLACK)}
    # There is only one starting position, so it is on or off for both.
    custom = any(m.get("custom_start") for m in given.values())
    rules = {c: normalize_modifiers({**m, "custom_start": custom}) for c, m in given.items()}
    # Each side decides about its own pieces, and both rulesets tell the result.
    shuffled = {"random_white": rules[WHITE]["random_white"],
                "random_black": rules[BLACK]["random_black"]}
    for c in (WHITE, BLACK):
        rules[c].update(shuffled)
    return rules


def ruleset_keys(rules: dict, color: str) -> List[str]:
    """The modifiers to list as this side's rules, leaving out the other side's shuffle."""
    skip = "random_black" if color == WHITE else "random_white"
    return [k for k in MODIFIER_KEYS if rules.get(k) and k != skip]


def needs_setup(rules: dict) -> bool:
    """Does a player with this ruleset have something to do before the match?"""
    return bool(rules.get("rearrange") or rules.get("secret_king"))


def apply_rules(board: Board, rules: Dict[str, dict]) -> None:
    """Make the board follow each side's ruleset."""
    board.king_capture = frozenset(c for c in BOTH if any(rules[c][k] for k in NO_CHECK_KEYS))
    for name in ("knightmare", "saddles", "energetic", "charge", "skinwalker", "last_king"):
        setattr(board, name, frozenset(c for c in BOTH if rules[c][name]))


class Spectator:
    """A watching client. It has its own sending thread that skips to the
    newest message of each type, so a stalled spectator can never hold up the players."""

    def __init__(self, conn: Connection, name: str) -> None:
        self.conn = conn
        self.name = name
        self._latest: Dict[str, dict] = {}  # message type -> newest unsent message
        self._wake = threading.Condition()
        self._closed = False
        threading.Thread(target=self._loop, daemon=True).start()

    def show(self, msg: dict) -> None:
        with self._wake:
            self._latest[msg["type"]] = msg
            self._wake.notify()

    def close(self) -> None:
        with self._wake:
            self._closed = True
            self._wake.notify()
        self.conn.close()

    def _loop(self) -> None:
        while True:
            with self._wake:
                while not self._latest and not self._closed:
                    self._wake.wait()
                if self._closed:
                    return
                msgs, self._latest = self._latest, {}
            for msg in msgs.values():
                self.conn.send(msg)


class GameServer:
    """With port None it doesn't listen at all: whoever creates it brings the
    players with `attach` (the website does, where there is no network)."""

    def __init__(self, port: Optional[int], modifiers: dict, host_color: str = WHITE,
                 bind: str = "0.0.0.0", allow_spectators: bool = False) -> None:
        self.rules = normalize_rulesets(modifiers)
        # The custom starting position, or None for the standard one (see engine.py).
        given = modifiers.get("position")
        self.position: Optional[str] = (
            given if self.rules[WHITE]["custom_start"] and valid_position(given) else None)
        # Everything that is on for at least one side, for apps older than version 1.6.
        self.modifiers = {k: any(r[k] for r in self.rules.values()) for k in MODIFIER_KEYS}
        self.allow_spectators = bool(allow_spectators)
        self.spectators: List[Spectator] = []
        if host_color not in (WHITE, BLACK):
            host_color = random.choice((WHITE, BLACK))
        self.host_color = host_color
        self.host_token = secrets.token_hex(16)
        self.lock = threading.RLock()
        self.players: Dict[str, Optional[Connection]] = {WHITE: None, BLACK: None}
        self.names: Dict[str, str] = {WHITE: "", BLACK: ""}
        # Browser players get a secret with which they can take their seat again.
        self.returns: Dict[str, Optional[str]] = {WHITE: None, BLACK: None}
        self.away: Dict[str, object] = {}  # colour -> marks this absence, while we wait
        self.phase = "waiting"
        self.board = Board.standard()
        self.ready = {WHITE: False, BLACK: False}
        self.rematch = {WHITE: False, BLACK: False}
        self.last_move: Optional[dict] = None
        # Delayed reveal: the position and last move from before the latest move,
        # shown to the player whose turn it is until they move.
        self.prev_board: Optional[Board] = None
        self.prev_last_move: Optional[dict] = None
        self.refused = 0  # refused tries this turn (only counted with three_strikes)
        self.result: Optional[dict] = None
        self.log: List[tuple] = []  # (text, mover colour or None)
        # Replay: each player's view after every step, sent out when the game ends.
        self.steps: List[dict] = []
        self.new_lines = 0  # log lines added since the last recorded step
        self.replay_msg: Optional[dict] = None  # set once the game is over
        # Guess markers, kept only so the replay can show them.
        self.markers: Dict[str, dict] = {WHITE: {}, BLACK: {}}
        self._running = True
        self.holders: Dict[Connection, dict] = {}
        self.on_full = None  # callback when both seats are filled (update LAN beacon)
        self.listener: Optional[socket.socket] = None
        self.port = 0
        if port is None:
            return
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind((bind, port))
        self.listener.listen(16)
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept_loop, daemon=True).start()

    # ---------------------------------------------------------- connections
    def _accept_loop(self) -> None:
        while self._running:
            try:
                sock, _ = self.listener.accept()
            except OSError:
                break
            threading.Thread(target=self._greet, args=(sock,), daemon=True).start()

    def _greet(self, sock: socket.socket) -> None:
        """An app and a browser both connect here; the first byte tells which it is."""
        try:
            sock.settimeout(30)  # both speak first, at once
            first = sock.recv(1, socket.MSG_PEEK)
            sock.settimeout(None)
        except OSError:
            first = b""
        if first in webhost.HTTP_STARTS:
            webhost.answer(sock, self)
        elif not first or first == webhost.TLS_START:
            # A browser trying https first. Hanging up at once makes it try http.
            sock.close()
        elif self._running:
            self.attach(lambda got, gone: Connection(sock, got, gone)).start()

    def attach(self, make, web: bool = False):
        """Add a client. `make` is given what to call with each message and when
        the connection is gone, and returns an object with send and close."""
        holder: dict = {"color": None, "web": web}
        conn = make(lambda m: self._on_message(holder, m), lambda: self._on_close(holder))
        holder["conn"] = conn
        with self.lock:
            self.holders[conn] = holder
        return conn

    def stop(self) -> None:
        self._running = False
        if self.listener:
            self._stop_listening()
        with self.lock:
            for c in self.players.values():
                if c:
                    c.close()
            for w in self.spectators:
                w.close()

    def _stop_listening(self) -> None:
        try:
            # On Linux, close() alone doesn't wake the blocked accept().
            self.listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.listener.close()
        except OSError:
            pass

    def _on_close(self, holder: dict) -> None:
        watcher = holder.get("spectator")
        if watcher is not None:
            with self.lock:
                watcher.close()
                self.holders.pop(holder["conn"], None)
                self.spectators.remove(watcher)
                self._note(f"{watcher.name} stopped watching.")
                self._broadcast()
            return
        with self.lock:
            self.holders.pop(holder["conn"], None)
            color = holder.get("color")
            if color is None or self.players.get(color) is not holder["conn"]:
                return
            self.players[color] = None
            self.rematch[color] = False
            if self.phase in ("setup", "playing"):
                if self.returns[color] and not holder.get("left") and self._running:
                    self._wait_for(color)
                else:
                    self._forfeit(color)
                return
            if self.phase == "waiting":
                self.names[color] = ""
            self._broadcast()

    def _forfeit(self, color: str) -> None:
        """A player is gone for good, so the game is over."""
        self.away.pop(color, None)
        self.phase = "over"
        self.result = {"reason": "disconnect", "winner": other(color)}
        self._log(f"{self._name(color)} disconnected.")
        self._record()
        self._broadcast()
        self._send_replay()

    def _wait_for(self, color: str) -> None:
        """A browser player's connection dropped: give them time to come back."""
        absence = self.away[color] = object()
        self._note(f"{self._name(color)} lost the connection. Waiting up to "
                   f"{RETURN_SECONDS // 60} minutes for them to come back.")
        self._broadcast()

        def give_up() -> None:
            with self.lock:
                if self._running and self.away.get(color) is absence \
                        and self.phase in ("setup", "playing"):
                    self._forfeit(color)

        timer = threading.Timer(RETURN_SECONDS, give_up)
        timer.daemon = True
        timer.start()

    def _come_back(self, holder: dict, secret: str) -> None:
        """A browser player reconnects, perhaps before we noticed they were gone."""
        conn = holder["conn"]
        color = next((c for c in BOTH if self.returns[c]
                      and secrets.compare_digest(self.returns[c].encode(), secret.encode())), None)
        if color is None:
            conn.send({"type": "error", "msg": "The game you were in has ended."})
            conn.close()
            return
        old, self.players[color] = self.players[color], conn
        holder["color"] = color
        if old:
            old.close()
        conn.send(self._welcome(color, holder))
        if self.markers[color]:
            conn.send({"type": "markers", "markers": self.markers[color]})
        if self.away.pop(color, None):
            self._note(f"{self._name(color)} is back.")
        self._broadcast()
        if self.phase == "over" and self.replay_msg:
            conn.send(self.replay_msg)

    def _welcome(self, color: str, holder: dict) -> dict:
        msg = {"type": "welcome", "color": color, "modifiers": self.rules[color]}
        if holder.get("web"):
            self.returns[color] = self.returns[color] or secrets.token_hex(16)
            msg["resume"] = self.returns[color]
        return msg

    def _on_message(self, holder: dict, msg: dict) -> None:
        with self.lock:
            try:
                self._handle(holder, msg)
            except (KeyError, TypeError, ValueError, IndexError):
                holder["conn"].send({"type": "error", "msg": "Malformed message."})

    # ----------------------------------------------------------- protocol
    def _handle(self, holder: dict, msg: dict) -> None:
        conn: Connection = holder["conn"]
        kind = msg.get("type")
        color = holder.get("color")
        if holder.get("spectator") is not None:
            return  # spectators only watch
        if kind == "spectate":
            if color is None:
                self._add_spectator(holder, msg)
            return
        if kind == "hello":
            if color is not None:
                return
            if holder.get("web") and msg.get("resume"):
                self._come_back(holder, str(msg["resume"]))
                return
            if msg.get("token") == self.host_token:
                seat = self.host_color
            else:
                seat = other(self.host_color)
            if self.players[seat] is not None or self.phase not in ("waiting",):
                conn.send({"type": "error", "msg": "This game is already full." + (
                    " You can still watch it." if self.allow_spectators else "")})
                conn.close()
                return
            holder["color"] = seat
            self.players[seat] = conn
            self.names[seat] = str(msg.get("name") or ("White" if seat == WHITE else "Black"))[:24]
            self.returns[seat] = None
            conn.send(self._welcome(seat, holder))
            if all(self.players.values()):
                self._log(f"{self.names[WHITE]} (White) vs {self.names[BLACK]} (Black)")
                self._start_game()
                if self.on_full:
                    self.on_full()
            self._broadcast()
            return
        if color is None:
            return
        if kind == "leave":  # a browser says so, or we'd wait for it to come back
            holder["left"] = True
            conn.close()
            return
        if kind == "setup_move" and self.phase == "setup" and self.rules[color]["rearrange"]:
            if not self.ready[color]:
                frm, to = tuple(msg["from"]), tuple(msg["to"])
                if not self.board.setup_move(color, frm, to):
                    self._refuse(color, "You can only place your pieces on your own half, and not on "
                                        "your opponent's pieces.")
                    return
            self._send_state(color)
            self._send_spectators()
        elif kind == "set_royal" and self.phase == "setup" and self.rules[color]["secret_king"]:
            pid = int(msg["id"])
            sq = self.board.find_piece(pid)
            if not self.ready[color] and sq and self.board.squares[sq].color == color:
                self.board.royal[color] = pid
            self._send_state(color)
            self._send_spectators()
        elif kind == "ready" and self.phase == "setup":
            if not needs_setup(self.rules[color]):
                return  # nothing to prepare, so always ready
            ready = bool(msg.get("ready", True))
            if ready and self.rules[color]["secret_king"] and color not in self.board.royal:
                self._refuse(color, "Pick your secret king first.")
                return
            self.ready[color] = ready
            if all(self.ready.values()):
                self.phase = "playing"
                self._log("Both players are ready. White to move.")
                self._check_end()
                self._record("Start of the game.")
            self._broadcast()
            if self.phase == "over":
                self._send_replay()
        elif kind == "markers" and self.phase in ("setup", "playing") and self.rules[color]["markers"]:
            self.markers[color] = {str(int(k)): v for k, v in list(dict(msg["markers"]).items())[:64]
                                   if v in KINDS}
            if self.steps:
                self.steps[-1][color]["markers"] = self.markers[color]
        elif kind == "move" and self.phase == "playing":
            self._handle_move(color, msg)
        elif kind == "resign" and self.phase in ("setup", "playing"):
            self.phase = "over"
            self.result = {"reason": "resignation", "winner": other(color)}
            self._log(f"{self._name(color)} resigned.")
            self._record()
            self._broadcast()
            self._send_replay()
        elif kind == "rematch" and self.phase == "over" and all(self.players.values()):
            self.rematch[color] = True
            if all(self.rematch.values()):
                # Swap colours for the rematch.
                self.players = {WHITE: self.players[BLACK], BLACK: self.players[WHITE]}
                self.names = {WHITE: self.names[BLACK], BLACK: self.names[WHITE]}
                self.returns = {WHITE: self.returns[BLACK], BLACK: self.returns[WHITE]}
                self.host_color = other(self.host_color)
                for c in (WHITE, BLACK):
                    self._holder_recolor(self.players[c], c)
                    self.players[c].send(self._welcome(c, self.holders[self.players[c]]))
                self._log("Rematch! Colours swapped.")
                self._start_game()
            else:
                self._log(f"{self._name(color)} wants a rematch.")
            self._broadcast()

    def _add_spectator(self, holder: dict, msg: dict) -> None:
        conn: Connection = holder["conn"]
        refusal = None
        if not self.allow_spectators:
            refusal = "The host hasn't allowed spectators in this game."
        elif len(self.spectators) >= MAX_SPECTATORS:
            refusal = "This game already has as many spectators as it can take."
        if refusal:
            conn.send({"type": "error", "msg": refusal})
            conn.close()
            return
        watcher = Spectator(conn, str(msg.get("name") or "Spectator")[:24])
        holder["spectator"] = watcher
        self.spectators.append(watcher)
        conn.send({"type": "welcome", "color": None, "spectator": True,
                   "modifiers": self.modifiers})
        self._note(f"{watcher.name} is watching.")  # the players always get to know
        self._broadcast()
        if self.replay_msg:
            watcher.show(self.replay_msg)

    def _holder_recolor(self, conn: Connection, color: str) -> None:
        self.holders[conn]["color"] = color

    def _handle_move(self, color: str, msg: dict) -> None:
        conn = self.players[color]
        if self.board.turn != color:
            conn.send({"type": "error", "msg": "It's not your turn."})
            return
        frm, to = tuple(msg["from"]), tuple(msg["to"])
        promo = msg.get("promo")
        if promo not in ("Q", "R", "B", "N"):
            promo = "Q"
        mv: Optional[Move] = self.board.find_legal(frm, to, promo)
        blunder = False
        if mv is None:
            mv = self._castle_anyway(color, frm, to)
        if mv is None and self._delayed_for(color) and self._looks_legal(color, frm, to):
            # It only fails because of the opponent's unseen move.
            mv = self._carry_out(color, frm, to)
            blunder = mv is not None
        if mv is None:
            self._refused_move(color, frm, to)
            return
        if self.modifiers["delayed_reveal"]:
            self.prev_board = self.board.clone()
            self.prev_last_move = self.last_move
        self.refused = 0
        captured = self.board.make_move(mv)
        self.last_move = {"from": list(mv.frm), "to": list(mv.to)}
        text = sq_name(mv.frm) + ("x" if captured else "-") + sq_name(mv.to)
        if mv.castle_rook or mv.castles:
            text = "O-O" if mv.to[0] == 6 else "O-O-O"
            if mv.sweeps:
                text += " (captures on " + ", ".join(map(sq_name, mv.sweeps)) + ")"
            elif not mv.castle_rook:
                text += " (without the rook)"
        if mv.mounts:
            text = sq_name(mv.frm) + "^" + sq_name(mv.to) + " (mounts a knight)"
        if self.board.lost:
            text += " (king captured)"
        self._log(f"{self.board.fullmove - (1 if color == BLACK else 0)}. "
                  f"{'' if color == WHITE else '... '}{text}", mover=color)
        self._check_end()
        self._record()
        self._broadcast()
        if self.phase == "over":
            self._send_replay()
        if mv.castles:
            conn.send({"type": "error", "msg": "An unseen piece was in the way, so castling captured it."
                       if mv.sweeps else "Your rook had just been captured, so your king castled alone."})
        if blunder:
            # Told only to the mover: it would tell the opponent what the piece is.
            did = "captured on" if captured else "stopped at"
            conn.send({"type": "error", "msg": "Your opponent had just moved into the way, so your "
                                               f"piece {did} {sq_name(mv.to)} instead."})

    def _refuse(self, color: str, text: str) -> None:
        """Turn down a request. The state goes first, because apps clear the
        previous error when a new state arrives."""
        self._send_state(color)
        self._send_spectators()
        if self.players[color]:
            self.players[color].send({"type": "error", "msg": text})

    def _refused_move(self, color: str, frm: tuple, to: tuple) -> None:
        # The same words whatever the reason: saying that the opponent's unseen move
        # is to blame would tell a player with hidden pieces what the piece is.
        if not self.rules[color]["three_strikes"] or not self._could_be_a_move(color, frm, to):
            self._refuse(color, "That move isn't possible. Choose another."
                         if self._delayed_for(color) else "Illegal move.")
            return
        self.refused += 1
        left = MAX_REFUSED - self.refused
        if left:
            self._refuse(color, f"That piece can't move there. {left} "
                                f"{'try' if left == 1 else 'tries'} left before you lose your turn.")
            return
        self.refused = 0
        number = self.board.fullmove
        self.board.pass_turn()
        self.last_move = None
        # Nothing on the board changed, so delayed reveal has nothing to hold back.
        self.prev_board = self.prev_last_move = None
        self._log(f"{number}. {'' if color == WHITE else '... '}{self._name(color)} lost a turn "
                  f"({MAX_REFUSED} impossible moves)")
        self._check_end()
        self._record()
        self._broadcast()
        if self.phase == "over":
            self._send_replay()
        if self.players[color]:
            self.players[color].send({"type": "error", "msg": f"{MAX_REFUSED} impossible moves: "
                                                              "you lost your turn."})

    def _seen_board(self, viewer: str) -> Board:
        return self.prev_board if self._delayed_for(viewer) else self.board

    def _seen_pieces(self, viewer: str) -> dict:
        board = self._seen_board(viewer)
        fog = self.fog_visible(viewer, board)
        return {sq: p for sq, p in board.squares.items()
                if p.color == viewer or fog is None or sq in fog}

    def _castle_anyway(self, color: str, frm: tuple, to: tuple) -> Optional[Move]:
        """Castling that looks fine to the player goes ahead whatever they can't
        see: an unseen piece in the way is captured, and if the rook was just
        taken the king makes its two steps alone."""
        back = 0 if color == WHITE else 7
        king = self.board.squares.get(frm)
        rooks = {(6, back): (7, 5), (2, back): (0, 3)}  # king's target: rook's old and new file
        if (color not in self.board.king_capture or king is None or king.color != color
                or king.kind != "K" or king.moved or frm != (4, back) or to not in rooks):
            return None
        rook_f, rook_to = rooks[to]
        seen = self._seen_pieces(color)
        rook = seen.get((rook_f, back))
        between = [(f, back) for f in range(min(rook_f, 4) + 1, max(rook_f, 4))]
        if (rook is None or rook.color != color or rook.kind != "R" or rook.moved
                or any(sq in seen for sq in between)):
            return None
        there = self.board.squares.get((rook_f, back))
        return Move(frm, to, castles=True,
                    castle_rook=((rook_f, back), (rook_to, back))
                    if there is not None and there.id == rook.id else None,
                    sweeps=tuple(sq for sq in between if sq in self.board.squares))

    def _could_be_a_move(self, color: str, frm: tuple, to: tuple) -> bool:
        """Could any piece make this move, going only by what the player sees?
        If not, refusing it says nothing about the piece, so the try is free."""
        seen = self._seen_pieces(color)
        if frm not in seen or seen[frm].color != color or frm == to:
            return False
        if not all(0 <= v < 8 for v in to):
            return False
        if to in seen and seen[to].color == color and not self.rules[color]["saddles"]:
            return False
        df, dr = to[0] - frm[0], to[1] - frm[1]
        if sorted((abs(df), abs(dr))) == [1, 2]:
            return True
        if not (df == 0 or dr == 0 or abs(df) == abs(dr)):
            return False
        n = max(abs(df), abs(dr))
        return not any((frm[0] + df // n * i, frm[1] + dr // n * i) in seen for i in range(1, n))

    def _looks_legal(self, color: str, frm: tuple, to: tuple) -> bool:
        """Delayed reveal: would the move work on the board the player is shown?"""
        return any(m.frm == frm and m.to == to for m in self.prev_board.legal_moves(color))

    def _carry_out(self, color: str, frm: tuple, to: tuple) -> Optional[Move]:
        """Delayed reveal: what becomes of a move that looked fine, but that the
        opponent's unseen move got in the way of? The player must not learn of
        that move before their turn is over. Returns the move that happens
        instead, or None if the move is simply refused."""
        piece = self.board.squares.get(frm)
        if piece is not None and piece.color == color:
            target = None
            if piece.kind in ("Q", "R", "B"):
                target = self.board.blocked_slide(frm, to)  # runs into the blocker
            elif piece.kind == "P" and to[0] == frm[0] and abs(to[1] - frm[1]) == 2:
                # Goes as far as it can. Straight ahead it only captures with Charge!.
                target = (frm[0], (frm[1] + to[1]) // 2)
            if target:
                return self.board.find_legal(frm, target, None)
        return None

    def _delayed_for(self, viewer: str) -> bool:
        """Should this player still be shown the position before the opponent's move?"""
        return (self.rules[viewer]["delayed_reveal"] and self.phase == "playing"
                and self.board.turn == viewer and self.prev_board is not None)

    def _check_end(self) -> None:
        state, winner = self.board.status()
        if state == "playing":
            return
        self.phase = "over"
        self.result = {"reason": state, "winner": winner}
        self._log({"checkmate": "Checkmate!", "stalemate": "Stalemate.",
                   "fifty_move": "Draw by the fifty-move rule.",
                   "insufficient": "Draw by insufficient material.",
                   "king_captured": "The king has been captured!",
                   "wiped_out": f"{self._name(other(winner))} has no pieces left!"
                   if winner else ""}[state])

    def _start_game(self) -> None:
        self.board = Board.standard(position=self.position)
        apply_rules(self.board, self.rules)
        rng = random.SystemRandom()
        sides = [c for c, k in ((WHITE, "random_white"), (BLACK, "random_black"))
                 if self.modifiers[k]]
        for _ in range(500):
            self.board.shuffle(sides, rng)
            # Starting with a king under attack is part of the fun. Only a game
            # that would be over before the first move is shuffled again.
            if self.board.status()[0] == "playing":
                break
        # A player with nothing to prepare doesn't have to press Ready.
        self.ready = {c: not needs_setup(self.rules[c]) for c in (WHITE, BLACK)}
        self.rematch = {WHITE: False, BLACK: False}
        self.last_move = None
        self.prev_board = self.prev_last_move = None
        self.refused = 0
        self.result = None
        self.steps = []
        self.replay_msg = None
        self.markers = {WHITE: {}, BLACK: {}}
        if not all(self.ready.values()):
            self.phase = "setup"
            steps = {c: " and ".join(text for k, text in (
                ("rearrange", "arrange your pieces on your half"),
                ("secret_king", "choose your secret king")) if self.rules[c][k])
                for c in (WHITE, BLACK)}
            if steps[WHITE] == steps[BLACK]:
                self._log(f"Setup phase: {steps[WHITE]}, then press Ready.")
            else:
                for c, side in ((WHITE, "White"), (BLACK, "Black")):
                    self._log(f"{side}'s setup: " + (
                        f"{steps[c]}, then press Ready." if steps[c] else "nothing to prepare."))
        else:
            self.phase = "playing"
            self._log("Game started. White to move.")
            self._check_end()  # a custom position can leave White without a move
            self._record("Start of the game.")

    # ------------------------------------------------------------- replay
    def _record(self, text: str = "", only: Optional[str] = None) -> None:
        """Add the current moment to the replay, exactly as each player sees it,
        and with everything visible as spectators do. Without a text, the step is described by its new log lines. `only` marks
        a step that changed nothing for anyone else."""
        step = {}
        for viewer in (WHITE, BLACK, FULL):
            v = self.view(None if viewer == FULL else viewer)
            line = text or " ".join(v["log"][-self.new_lines:] if self.new_lines else [])
            if only not in (None, viewer):
                line = "(nothing new from this side)"
            step[viewer] = {**{k: v[k] for k in VIEW_KEYS}, "text": line,
                            "markers": self.markers.get(viewer, {})}
        self.steps.append(step)
        self.new_lines = 0

    def _send_replay(self) -> None:
        if len(self.steps) < 2:
            return  # ended before the first move could be made
        self.replay_msg = {"type": "replay", "data": pack({
            "names": self.names, "modifiers": self.modifiers, "result": self.result,
            "rulesets": self.rules, "position": self.position,
            "viewers": [WHITE, BLACK, FULL], "steps": self.steps})}
        for conn in self.players.values():
            if conn:
                conn.send(self.replay_msg)
        for w in self.spectators:
            w.show(self.replay_msg)

    # -------------------------------------------------------------- views
    def _name(self, color: str) -> str:
        return self.names[color] or ("White" if color == WHITE else "Black")

    def _log(self, line: str, mover: Optional[str] = None) -> None:
        self.log.append((line, mover))
        self.log = self.log[-300:]
        self.new_lines += 1

    def _note(self, line: str) -> None:
        """A log line about who is here, which isn't part of the game or its replay."""
        self._log(line)
        self.new_lines -= 1

    def visible(self, piece_color: str, viewer: str) -> bool:
        if self.phase == "over":
            return True
        if piece_color == viewer:
            return not self.rules[viewer]["hide_own"]
        return not self.rules[viewer]["hide_opponent"]

    def fog_visible(self, viewer: str, board: Optional[Board] = None) -> Optional[set]:
        """Squares the viewer can see under fog of war (None = everything)."""
        if not self.rules[viewer]["fog_of_war"] or self.phase == "over":
            return None
        board = board or self.board
        seen = set()
        for (f, r), p in board.pieces(viewer):
            for df in (-1, 0, 1):
                for dr in (-1, 0, 1):
                    if 0 <= f + df < 8 and 0 <= r + dr < 8:
                        seen.add((f + df, r + dr))
        return seen

    def view(self, viewer: Optional[str]) -> dict:
        """What a player may see, or with viewer None the whole truth."""
        full = viewer is None
        rules = self.modifiers if full else self.rules[viewer]
        side = viewer or self.board.turn  # whose check and tries to tell about
        pieces = []
        delayed = not full and self._delayed_for(viewer)
        checked = self.board.checked_squares(side) if (
            self.phase == "playing" and side not in self.board.king_capture and not delayed) else []
        board = self.prev_board if delayed else self.board
        fog = None if full else self.fog_visible(viewer, board)
        for sq, p in board.pieces():
            if (self.phase == "setup" and p.color != viewer and not full
                    and sq[1] not in home_ranks(viewer)):
                # The opponent's arrangement is secret until both are ready. Pieces a
                # custom position puts on the viewer's half are in the way, and can't move.
                continue
            if fog is not None and p.color != viewer and sq not in fog:
                continue  # hidden in the fog
            entry = {"id": p.id, "color": p.color, "sq": list(sq),
                     "kind": None, "hint": None, "certain": False,
                     "mounted": p.mount is not None}
            if self.rules[p.color]["secret_king"] and (full or p.color == viewer
                                                       or self.phase == "over"):
                # No crown until one is picked: a default would point at the ordinary king.
                entry["royal"] = p.color in board.royal and board.is_royal(p)
            if full or self.visible(p.color, viewer):
                entry["kind"] = p.kind
                if self.rules[p.color]["skinwalker"] and "royal" not in entry \
                        and not self.rules[p.color]["secret_king"]:
                    # A king can look like anything, so it wears a crown.
                    entry["royal"] = p.is_king()
            elif rules["auto_reveal"] and p.skin and self.visible(other(p.color), viewer) \
                    and not rules["fog_of_war"]:
                # It became a piece that this player could see.
                entry["hint"], entry["certain"] = p.kind, True
            elif rules["auto_reveal"]:
                entry["hint"] = p.hint()
                entry["certain"] = len(p.candidates) == 1
            pieces.append(entry)
            if sq in checked:
                entry["checked"] = True
        pieces.sort(key=lambda e: e["id"])
        legal = []
        hiding = any(rules[k] for k in NO_CHECK_KEYS)
        last = self.prev_last_move if delayed else self.last_move
        if last and fog is not None and self.board.turn == viewer:
            # The opponent just moved: only show the parts of it you can see.
            last = {k: v for k, v in last.items() if tuple(v) in fog}
        log = []
        log_lines = self.log[-60:]
        for i, (text, mover) in enumerate(log_lines):
            if delayed and mover is not None and mover != viewer and \
                    i == max(j for j, (_, m) in enumerate(log_lines) if m is not None):
                text = (text.split(". ")[0] + (". " if mover == WHITE else ". ... ")
                        + "(revealed after your move)")
            elif fog is not None and mover is not None and mover != viewer:
                text = (text.split(". ")[0] + (". " if mover == WHITE else ". ... ")
                        + "(move hidden by fog)")
            log.append(text)
        if self.phase == "playing" and self.board.turn == viewer and not hiding:
            legal = [[list(m.frm), list(m.to)] for m in self.board.legal_moves()]
        return {
            "type": "state",
            "phase": self.phase,
            "you": viewer,
            "turn": self.board.turn,
            "names": dict(self.names),
            "modifiers": rules,  # the viewer's own ruleset
            "rulesets": self.rules,
            "position": self.position,
            "pieces": pieces,
            "last_move": last or None,
            "in_check": bool(checked),
            "delayed": delayed,
            "tries_left": (MAX_REFUSED - self.refused if self.rules[side]["three_strikes"]
                           and self.phase == "playing" and self.board.turn == side else None),
            "fog": sorted(list(s) for s in fog) if fog is not None else None,
            "result": self.result,
            "ready": dict(self.ready),
            "away": sorted(self.away),  # players whose connection dropped a moment ago
            "rematch": dict(self.rematch),
            "legal": legal,
            "log": log,
            "port": self.port,
            "allow_spectators": self.allow_spectators,
            "spectators": [w.name for w in self.spectators],
        }

    def spectator_view(self) -> dict:
        """The whole truth, plus exactly what each player is being shown."""
        return {**self.view(None), "spectator": True,
                "views": {c: self.view(c) for c in (WHITE, BLACK)}}

    def _send_state(self, color: str) -> None:
        conn = self.players[color]
        if conn:
            conn.send(self.view(color))

    def _send_spectators(self) -> None:
        if self.spectators:
            state = self.spectator_view()
            for w in self.spectators:
                w.show(state)

    def _broadcast(self) -> None:
        for c in (WHITE, BLACK):
            self._send_state(c)
        self._send_spectators()
