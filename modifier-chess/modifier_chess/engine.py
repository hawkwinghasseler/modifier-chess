"""Chess rules engine for Modifier Chess.

Squares are (file, rank) tuples with file 0-7 (a-h) and rank 0-7 (1-8).
White's home side is ranks 0-3, black's is ranks 4-7.

The engine supports non-standard starting arrangements (random or
player-rearranged), so a few rules are generalised:
  * A pawn may double-step if it has never moved and stands on its
    side's first or second rank.
  * Castling is available when an unmoved king stands on the e-file of
    its back rank and an unmoved rook of the same colour stands on the
    a- or h-file of that rank (exactly as in standard chess).
  * A side may have several kings, or none (see Board.last_king and status).
  * Capturing the king wins at once. With check in force this is only
    possible on the very first move, when a random or rearranged setup
    starts with a king under attack.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

Square = Tuple[int, int]

WHITE, BLACK = "w", "b"
NEITHER, BOTH = frozenset(), frozenset((WHITE, BLACK))
KINDS = ("P", "N", "B", "R", "Q", "K")
# "Least powerful" order used by the auto-reveal modifier.
POWER_ORDER = ("P", "N", "B", "R", "K", "Q")
PROMOTION_KINDS = ("Q", "R", "B", "N")

KNIGHT_STEPS = ((1, 2), (2, 1), (2, -1), (1, -2), (-1, -2), (-2, -1), (-2, 1), (-1, 2))
KING_STEPS = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))
ROOK_DIRS = ((1, 0), (-1, 0), (0, 1), (0, -1))
BISHOP_DIRS = ((1, 1), (1, -1), (-1, 1), (-1, -1))

BACK_RANK_ORDER = ("R", "N", "B", "Q", "K", "B", "N", "R")

# A starting position: 64 characters from a1 to h1, then rank by rank up to h8.
# White's pieces are capital letters, Black's small ones, and "." is empty.
STANDARD_POSITION = ("".join(BACK_RANK_ORDER) + "P" * 8 + "." * 32 + "p" * 8
                     + "".join(BACK_RANK_ORDER).lower())


def valid_position(position) -> bool:
    """Anything goes, as long as both sides have a piece."""
    return (isinstance(position, str) and len(position) == 64
            and set(position.upper()) <= set(KINDS + (".",))
            and position.upper() != position and position.lower() != position)


def position_squares(position: str, color: str) -> Dict[Square, str]:
    """Square -> piece kind for one side's pieces."""
    return {(i % 8, i // 8): ch.upper() for i, ch in enumerate(position)
            if ch != "." and ch.isupper() == (color == WHITE)}


def shuffle_squares(color: str, count: int, taken=()) -> List[Square]:
    """Where a random arrangement may put a side's pieces: its two home ranks,
    or as many more as it takes to fit them all around the `taken` squares."""
    ranks = range(8) if color == WHITE else range(7, -1, -1)
    out: List[Square] = []
    for n, r in enumerate(ranks):
        if n >= 2 and len(out) >= count:
            break
        out += [(f, r) for f in range(8) if (f, r) not in taken]
    return out


def other(color: str) -> str:
    return BLACK if color == WHITE else WHITE


def on_board(sq: Square) -> bool:
    return 0 <= sq[0] < 8 and 0 <= sq[1] < 8


def sq_name(sq: Square) -> str:
    return "abcdefgh"[sq[0]] + str(sq[1] + 1)


def parse_sq(name: str) -> Square:
    return ("abcdefgh".index(name[0]), int(name[1]) - 1)


def home_ranks(color: str) -> Tuple[int, ...]:
    """The four ranks that make up a player's half of the board."""
    return (0, 1, 2, 3) if color == WHITE else (7, 6, 5, 4)


def relative_rank(color: str, rank: int) -> int:
    return rank if color == WHITE else 7 - rank


@dataclass
class Piece:
    id: int
    color: str
    kind: str
    moved: bool = False
    # Auto-reveal bookkeeping: piece kinds still consistent with every move made.
    candidates: List[str] = field(default_factory=lambda: list(KINDS))
    # Saddles: the friendly knight this piece is riding, if any.
    mount: Optional["Piece"] = None
    # What the piece started the game as. Its kind can change (promotion,
    # Skinwalker), this never does. A piece that started as a king always counts
    # as one, and nothing else ever does.
    born: str = ""
    # Skinwalker: the kinds the piece can have started as, going by its moves
    # before it first changed. None while it hasn't, because then they are `candidates`.
    origins: Optional[List[str]] = None
    # Its kind is that of the last piece it captured (and it hasn't promoted since).
    skin: bool = False

    def __post_init__(self) -> None:
        self.born = self.born or self.kind

    def is_king(self) -> bool:
        return self.born == "K" or (self.mount is not None and self.mount.born == "K")

    def hint(self) -> str:
        return min(self.candidates, key=POWER_ORDER.index)


@dataclass
class Move:
    frm: Square
    to: Square
    promo: Optional[str] = None
    castle_rook: Optional[Tuple[Square, Square]] = None  # (rook_from, rook_to)
    en_passant: Optional[Square] = None  # square of the pawn captured e.p.
    double_step: bool = False
    mounts: bool = False  # Saddles: the move lands on a friendly knight and rides it
    castles: bool = False  # set when castling went ahead past unseen pieces
    sweeps: Tuple[Square, ...] = ()  # squares of the pieces captured on the way
    # What to promote to if capturing turns the piece into a pawn on its last rank (Skinwalker).
    wish: Optional[str] = None

    def to_json(self) -> dict:
        return {"from": list(self.frm), "to": list(self.to), "promo": self.promo}


class Board:
    def __init__(self) -> None:
        self.squares: Dict[Square, Piece] = {}
        self.turn = WHITE
        self.ep_target: Optional[Square] = None  # square a pawn may move to e.p.
        self.halfmove = 0
        self.fullmove = 1
        # Each of these rules holds for a set of colours, because the two sides
        # can play by different rules.
        # Fog of war, hidden pieces and delayed reveal: there is no check against
        # this side, because being told about it (or having moves refused) would
        # give things away. Its king can be left in danger and captured.
        self.king_capture = NEITHER
        # Knightmare: every piece of this side can also move like a knight.
        self.knightmare = NEITHER
        # Secret King: colour -> id of the piece that counts as that side's king.
        # Colours missing from the dict use their ordinary king.
        self.royal: Dict[str, int] = {}
        # Saddles: a piece may move onto a friendly knight and ride it.
        self.saddles = NEITHER
        # Energetic: pawns may always double-step. Charge!: pawns may capture
        # by moving straight forward (one step, or two when a double step is allowed).
        self.energetic = NEITHER
        self.charge = NEITHER
        # Skinwalker: a piece of this side that captures becomes what its victim
        # started the game as. A king that changes is still the king.
        self.skinwalker = NEITHER
        # Losing any king loses the game, except with Last king standing: then a
        # side's kings are ordinary pieces until only one of them is left.
        self.last_king = NEITHER
        # The side that has lost its king, or the last one that counted.
        self.lost: Optional[str] = None

    # ------------------------------------------------------------------ setup
    @classmethod
    def standard(cls, rng: Optional[random.Random] = None,
                 position: Optional[str] = None) -> "Board":
        """The standard starting position, or a custom one, with randomised
        (opaque) piece ids."""
        rng = rng or random.SystemRandom()
        b = cls()
        layout = [(sq, c, kind) for c in (WHITE, BLACK) for sq, kind in
                  position_squares(position or STANDARD_POSITION, c).items()]
        ids = rng.sample(range(1000, 10000), len(layout))
        for (sq, color, kind), pid in zip(layout, ids):
            b.squares[sq] = Piece(pid, color, kind)
        return b

    @classmethod
    def from_fen(cls, fen: str) -> "Board":
        """Load a FEN (used by tests). Castling rights are mapped to 'moved' flags."""
        parts = fen.split()
        b = cls()
        rows = parts[0].split("/")
        pid = 1
        for i, row in enumerate(rows):
            rank = 7 - i
            f = 0
            for ch in row:
                if ch.isdigit():
                    f += int(ch)
                    continue
                color = WHITE if ch.isupper() else BLACK
                p = Piece(pid, color, ch.upper(), moved=True)
                pid += 1
                if p.kind == "P" and relative_rank(color, rank) == 1:
                    p.moved = False
                b.squares[(f, rank)] = p
                f += 1
        b.turn = WHITE if parts[1] == "w" else BLACK
        rights = parts[2] if len(parts) > 2 else "-"
        for ch, ksq, rsq in (("K", (4, 0), (7, 0)), ("Q", (4, 0), (0, 0)),
                             ("k", (4, 7), (7, 7)), ("q", (4, 7), (0, 7))):
            if ch in rights:
                b.squares[ksq].moved = False
                b.squares[rsq].moved = False
        if len(parts) > 3 and parts[3] != "-":
            b.ep_target = parse_sq(parts[3])
        if len(parts) > 4:
            b.halfmove = int(parts[4])
        if len(parts) > 5:
            b.fullmove = int(parts[5])
        return b

    def clone(self) -> "Board":
        b = Board.__new__(Board)
        b.squares = {sq: Piece(p.id, p.color, p.kind, p.moved, list(p.candidates), p.mount,
                               p.born, p.origins, p.skin)
                     for sq, p in self.squares.items()}
        b.turn, b.ep_target = self.turn, self.ep_target
        b.halfmove, b.fullmove = self.halfmove, self.fullmove
        b.king_capture = self.king_capture
        b.knightmare = self.knightmare
        b.royal = dict(self.royal)
        b.saddles = self.saddles
        b.energetic, b.charge = self.energetic, self.charge
        b.skinwalker = self.skinwalker
        b.last_king, b.lost = self.last_king, self.lost
        return b

    def pieces(self, color: Optional[str] = None):
        for sq, p in self.squares.items():
            if color is None or p.color == color:
                yield sq, p

    def is_royal(self, p: Piece) -> bool:
        """Is this the piece whose capture/checkmate decides the game?"""
        rid = self.royal.get(p.color)
        if rid is None:
            return p.is_king() and (p.color not in self.last_king or
                                      len(self.royal_squares(p.color)) == 1)
        return p.id == rid or (p.mount is not None and p.mount.id == rid)

    def royal_squares(self, color: str) -> List[Square]:
        """Where the pieces stand whose capture loses the game for this side."""
        rid = self.royal.get(color)
        if rid is not None:
            return [sq for sq, p in self.squares.items() if p.color == color and
                    (p.id == rid or (p.mount is not None and p.mount.id == rid))]
        kings = [sq for sq, p in self.squares.items() if p.color == color and p.is_king()]
        return [] if len(kings) > 1 and color in self.last_king else kings

    def king_square(self, color: str) -> Optional[Square]:
        return next(iter(self.royal_squares(color)), None)

    def find_piece(self, pid: int) -> Optional[Square]:
        for sq, p in self.squares.items():
            if p.id == pid:
                return sq
        return None

    def shuffle(self, colors, rng: Optional[random.Random] = None) -> None:
        """Randomly rearrange these sides' pieces, starting from their home ranks."""
        rng = rng or random.SystemRandom()
        lifted = {c: [p for p in self.squares.values() if p.color == c] for c in colors}
        self.squares = {sq: p for sq, p in self.squares.items() if p.color not in lifted}
        for c, pieces in lifted.items():
            targets = shuffle_squares(c, len(pieces), self.squares)
            for p, sq in zip(pieces, rng.sample(targets, len(pieces))):
                self.squares[sq] = p

    def setup_move(self, color: str, frm: Square, to: Square) -> bool:
        """Pre-match rearrangement: move/swap own pieces within own half."""
        if frm == to or not on_board(frm) or not on_board(to):
            return False
        half = home_ranks(color)
        if frm[1] not in half or to[1] not in half:
            return False
        a = self.squares.get(frm)
        if a is None or a.color != color:
            return False
        b = self.squares.get(to)
        if b is not None and b.color != color:
            return False
        if b is None:
            del self.squares[frm]
        else:
            self.squares[frm] = b
        self.squares[to] = a
        return True

    # -------------------------------------------------------------- attacks
    def is_attacked(self, sq: Square, by: str) -> bool:
        f, r = sq
        # Pawns
        pdir = 1 if by == WHITE else -1
        for df in (-1, 1):
            p = self.squares.get((f - df, r - pdir))
            if p and p.color == by and p.kind == "P":
                return True
        if by in self.charge:
            mid, src = (f, r - pdir), (f, r - 2 * pdir)
            p = self.squares.get(mid)
            if p and p.color == by and p.kind == "P":
                return True
            p = self.squares.get(src)
            if (p and p.color == by and p.kind == "P" and mid not in self.squares
                    and self.pawn_may_double(p, src)):
                return True
        for df, dr in KNIGHT_STEPS:
            p = self.squares.get((f + df, r + dr))
            if p and p.color == by and (p.kind == "N" or by in self.knightmare or p.mount is not None):
                return True
        for df, dr in KING_STEPS:
            p = self.squares.get((f + df, r + dr))
            if p and p.color == by and p.kind == "K":
                return True
        for dirs, kinds in ((ROOK_DIRS, ("R", "Q")), (BISHOP_DIRS, ("B", "Q"))):
            for df, dr in dirs:
                cf, cr = f + df, r + dr
                while 0 <= cf < 8 and 0 <= cr < 8:
                    p = self.squares.get((cf, cr))
                    if p:
                        if p.color == by and p.kind in kinds:
                            return True
                        break
                    cf += df
                    cr += dr
        return False

    def in_check(self, color: str) -> bool:
        return bool(self.checked_squares(color))

    def checked_squares(self, color: str) -> List[Square]:
        """The kings of this side that are under attack."""
        return [k for k in self.royal_squares(color) if self.is_attacked(k, other(color))
                or self._royal_pawn_en_passant(k, color)]

    def _royal_pawn_en_passant(self, k: Square, color: str) -> bool:
        """Secret King: has a royal pawn just stepped past an enemy pawn that
        can take it en passant?"""
        d = 1 if color == WHITE else -1
        if (self.turn == color or self.ep_target != (k[0], k[1] - d)
                or self.squares[k].kind != "P"):
            return False
        beside = (self.squares.get((k[0] + df, k[1])) for df in (-1, 1))
        return any(p and p.color != color and p.kind == "P" for p in beside)

    # ------------------------------------------------------------ move gen
    def pseudo_moves_for(self, sq: Square, kind: Optional[str] = None,
                         include_castling: bool = True) -> List[Move]:
        """Pseudo-legal moves for the piece on sq. `kind` overrides its type
        (used by auto-reveal to ask "could a knight have done this?")."""
        p = self.squares[sq]
        kind = kind or p.kind
        color = p.color
        f, r = sq
        moves: List[Move] = []

        can_mount = (color in self.saddles and kind != "N" and p.kind != "N" and p.mount is None)

        def target_ok(t: Square):
            """None = blocked (own piece), True = capture, False = empty,
            "mount" = a friendly knight this piece may climb onto (Saddles)."""
            q = self.squares.get(t)
            if q is None:
                return False
            if q.color == color:
                if can_mount and q.kind == "N" and q.mount is None:
                    return "mount"
                return None
            return True

        if (color in self.knightmare or p.mount is not None) and kind != "N":
            moves.extend(self._extra_knight_moves(sq, kind, color, target_ok))

        if kind == "P":
            d = 1 if color == WHITE else -1
            last = 7 if color == WHITE else 0
            one = (f, r + d)

            def add_pawn(to: Square, **kw) -> None:
                if to[1] == last:
                    for pk in PROMOTION_KINDS:
                        moves.append(Move(sq, to, promo=pk, **kw))
                else:
                    moves.append(Move(sq, to, **kw))

            if on_board(one) and target_ok(one) == "mount":
                add_pawn(one, mounts=True)
            if on_board(one):
                ok1 = target_ok(one)
                if ok1 is False or (ok1 is True and color in self.charge):
                    add_pawn(one)
                two = (f, r + 2 * d)
                if ok1 is False and on_board(two) and self.pawn_may_double(p, sq):
                    ok2 = target_ok(two)
                    if ok2 is False or (ok2 is True and color in self.charge):
                        add_pawn(two, double_step=True)
            for df in (-1, 1):
                t = (f + df, r + d)
                if not on_board(t):
                    continue
                ok = target_ok(t)
                if ok is True:
                    add_pawn(t)
                elif ok == "mount":
                    add_pawn(t, mounts=True)
                elif t == self.ep_target and t not in self.squares:
                    victim_sq = (t[0], r)
                    victim = self.squares.get(victim_sq)
                    if victim and victim.color != color and victim.kind == "P":
                        moves.append(Move(sq, t, en_passant=victim_sq))
            return moves

        if kind in ("N", "K"):
            steps = KNIGHT_STEPS if kind == "N" else KING_STEPS
            for df, dr in steps:
                t = (f + df, r + dr)
                ok = target_ok(t) if on_board(t) else None
                if ok is not None:
                    moves.append(Move(sq, t, mounts=ok == "mount"))
            if kind == "K" and include_castling:
                moves.extend(self._castling_moves(sq))
            return moves

        dirs = {"B": BISHOP_DIRS, "R": ROOK_DIRS, "Q": BISHOP_DIRS + ROOK_DIRS}[kind]
        for df, dr in dirs:
            t = (f + df, r + dr)
            while on_board(t):
                ok = target_ok(t)
                if ok is None:
                    break
                moves.append(Move(sq, t, mounts=ok == "mount"))
                if ok:
                    break
                t = (t[0] + df, t[1] + dr)
        return moves

    def pawn_may_double(self, p: Piece, sq: Square) -> bool:
        return p.color in self.energetic or (not p.moved and relative_rank(p.color, sq[1]) <= 1)

    def _extra_knight_moves(self, sq: Square, kind: str, color: str, target_ok) -> List[Move]:
        out = []
        last = 7 if color == WHITE else 0
        for df, dr in KNIGHT_STEPS:
            t = (sq[0] + df, sq[1] + dr)
            ok = target_ok(t) if on_board(t) else None
            if ok is not None:
                mounts = ok == "mount"
                if kind == "P" and t[1] == last:
                    out.extend(Move(sq, t, promo=pk, mounts=mounts) for pk in PROMOTION_KINDS)
                else:
                    out.append(Move(sq, t, mounts=mounts))
        return out

    def _castling_moves(self, sq: Square) -> List[Move]:
        p = self.squares[sq]
        color = p.color
        back = 0 if color == WHITE else 7
        if p.kind != "K" or p.moved or sq != (4, back):
            return []
        spare = color in self.last_king and not self.royal_squares(color)
        safe = (lambda s: True) if color in self.king_capture or spare else \
            (lambda s: not self.is_attacked(s, other(color)))
        if not safe(sq):
            return []
        out = []
        for rook_f, king_to_f, rook_to_f in ((7, 6, 5), (0, 2, 3)):
            rook = self.squares.get((rook_f, back))
            if not rook or rook.color != color or rook.kind != "R" or rook.moved:
                continue
            lo, hi = sorted((4, rook_f))
            if any((x, back) in self.squares for x in range(lo + 1, hi)):
                continue
            step = 1 if king_to_f > 4 else -1
            path = [(4 + step, back), (4 + 2 * step, back)]
            if not all(safe(s) for s in path):
                continue
            out.append(Move(sq, (king_to_f, back),
                            castle_rook=((rook_f, back), (rook_to_f, back))))
        return out

    def legal_moves(self, color: Optional[str] = None) -> List[Move]:
        color = color or self.turn
        if color in self.king_capture:
            return [m for sq, p in list(self.squares.items()) if p.color == color
                    for m in self.pseudo_moves_for(sq)]
        return [m for sq, p in list(self.squares.items()) if p.color == color
                for m in self.pseudo_moves_for(sq) if self.is_safe(m, color)]

    def is_safe(self, m: Move, color: str) -> bool:
        """Does this move keep the mover's king out of check (or win outright)?"""
        if color in self.king_capture:
            return True
        b = self.clone()
        b._apply(m)
        return b.lost == other(color) or not b.in_check(color)

    def blocked_slide(self, frm: Square, to: Square) -> Optional[Square]:
        """The first occupied square strictly between two squares on a line."""
        df, dr = to[0] - frm[0], to[1] - frm[1]
        if not (df == 0 or dr == 0 or abs(df) == abs(dr)):
            return None
        n = max(abs(df), abs(dr))
        for i in range(1, n):
            sq = (frm[0] + df // n * i, frm[1] + dr // n * i)
            if sq in self.squares:
                return sq
        return None

    def pass_turn(self) -> None:
        """The side to move loses its turn."""
        self.ep_target = None
        self.halfmove += 1
        if self.turn == BLACK:
            self.fullmove += 1
        self.turn = other(self.turn)

    def find_legal(self, frm: Square, to: Square, promo: Optional[str]) -> Optional[Move]:
        matches = [m for m in self.legal_moves() if m.frm == frm and m.to == to]
        if not matches:
            return None
        for m in matches:
            if m.promo is None or m.promo == (promo or "Q"):
                m.wish = promo
                return m
        return matches[0]

    # ------------------------------------------------------------- applying
    def kind_after(self, p: Piece, m: Move, victim: Optional[Piece]) -> str:
        """What a piece is once it has made this move."""
        if victim is None or p.color not in self.skinwalker:
            return m.promo or p.kind
        if victim.born == "P" and relative_rank(p.color, m.to[1]) == 7:
            return m.promo or m.wish or "Q"  # a pawn on its last rank promotes
        return victim.born

    def _apply(self, m: Move) -> Optional[Piece]:
        """Apply a move without legality checks. Returns the captured piece."""
        p = self.squares.pop(m.frm)
        captured = None
        if m.mounts:
            p.mount = self.squares.pop(m.to)
        for sq in (m.en_passant or m.to,) + m.sweeps:
            victim = self.squares.get(sq)
            if victim is None:
                continue
            if self.is_royal(victim):
                self.lost = victim.color
                captured = victim
            captured = captured or victim
            del self.squares[sq]
        if m.castle_rook:
            rf, rt = m.castle_rook
            rook = self.squares.pop(rf)
            rook.moved = True
            self.squares[rt] = rook
        was_pawn = p.kind == "P"
        p.kind = self.kind_after(p, m, captured)
        p.moved = True
        self.squares[m.to] = p
        if m.double_step:
            self.ep_target = (m.frm[0], (m.frm[1] + m.to[1]) // 2)
        else:
            self.ep_target = None
        if was_pawn or captured:
            self.halfmove = 0
        else:
            self.halfmove += 1
        if self.turn == BLACK:
            self.fullmove += 1
        self.turn = other(self.turn)
        return captured

    def candidate_kinds_for(self, m: Move) -> List[str]:
        """Which piece kinds could have made this move from the current
        (pre-move) position? Used by the auto-reveal modifier."""
        if m.castle_rook or m.castles:
            return ["K"]
        out = []
        for kind in KINDS:
            for pm in self.pseudo_moves_for(m.frm, kind=kind):
                if pm.to == m.to:
                    out.append(kind)
                    break
        return out

    def make_move(self, m: Move) -> Optional[Piece]:
        """Apply a legal move, updating auto-reveal candidates."""
        p = self.squares[m.frm]
        could = set(self.candidate_kinds_for(m))
        p.candidates = [k for k in p.candidates if k in could] or [p.kind]
        captured = self._apply(m)
        if m.promo:
            # It was a pawn; its new identity is one of the promotion kinds.
            p.origins = p.origins or ["P"]
            p.candidates = list(PROMOTION_KINDS)
            p.skin = False
        if captured and p.color in self.skinwalker:
            p.origins = p.origins or p.candidates
            became = captured.origins or captured.candidates
            p.candidates = [k for k in KINDS if k in became]
            p.skin = True
            if "P" in became and relative_rank(p.color, m.to[1]) == 7:
                p.candidates = [k for k in KINDS if k in became and k != "P" or k in PROMOTION_KINDS]
                p.skin = captured.born != "P"
        return captured

    # --------------------------------------------------------------- status
    def insufficient_material(self) -> bool:
        if any(len(self.royal_squares(c)) != 1 for c in (WHITE, BLACK)):
            return False  # two kings can corner one, and no king means a fight to the last piece
        if any(p.kind != p.born for _, p in self.pieces() if self.is_royal(p)):
            return False  # a king that has become something else can fight
        if self.knightmare:
            rest = [p for _, p in self.pieces() if not self.is_royal(p) or p.mount]
            return not rest
        rest = [p.kind for _, p in self.pieces() if not self.is_royal(p)]
        rest += ["N" for _, p in self.pieces() if p.mount]
        return not rest or (len(rest) == 1 and rest[0] in ("N", "B"))

    def status(self) -> Tuple[str, Optional[str]]:
        """Returns (state, winner). state: playing | checkmate | stalemate |
        fifty_move | insufficient | king_captured | wiped_out."""
        if self.lost:
            return "king_captured", other(self.lost)
        for c in (WHITE, BLACK):
            if not any(p.color == c for p in self.squares.values()):
                return "wiped_out", other(c)  # a side that never had a king
        if not self.legal_moves():
            if self.in_check(self.turn):
                return "checkmate", other(self.turn)
            return "stalemate", None
        if self.halfmove >= 100:
            return "fifty_move", None
        if self.insufficient_material():
            return "insufficient", None
        return "playing", None


def perft(board: Board, depth: int) -> int:
    if depth == 0:
        return 1
    n = 0
    for m in board.legal_moves():
        b = board.clone()
        b._apply(m)
        n += perft(b, depth - 1)
    return n
