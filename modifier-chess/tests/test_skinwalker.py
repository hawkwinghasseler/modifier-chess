"""Skinwalker: a piece that captures becomes what its victim started the game as."""
import random
import unittest

from modifier_chess.bot import Memory
from modifier_chess.engine import BLACK, BOTH, WHITE, Board, parse_sq
from modifier_chess.server import MODIFIER_KEYS
from tests.test_king_secrets import Base


class SkinwalkerTests(Base):
    def walk(self, fen, *moves, **mods):
        g = self.game(fen, **{"skinwalker": True, **mods})
        for m in moves:
            self.assertEqual(self.move(g, m[:4], m[4:] or None), [], m)
        return g

    def entry(self, g, viewer, sq):
        return next(p for p in g.view(viewer)["pieces"] if tuple(p["sq"]) == parse_sq(sq))

    def test_joes_example(self):
        # A pawn takes a queen, then a rook takes that pawn.
        g = self.walk("3r3k/8/8/3q4/4P3/8/8/K7 w - - 0 1", "e4d5")
        self.assertEqual(self.at(g, "d5").kind, "Q")
        self.assertEqual(self.move(g, "d8d5"), [])
        self.assertEqual(self.at(g, "d5").kind, "P")

    def test_off_by_default_and_per_side(self):
        fen = "3r3k/8/8/3q4/4P3/8/8/K7 w - - 0 1"
        self.assertEqual(self.at(self.walk(fen, "e4d5", skinwalker=False), "d5").kind, "P")
        g = self.game(fen, w={}, b={"skinwalker": True})
        self.move(g, "e4d5")
        self.assertEqual(self.at(g, "d5").kind, "P")
        self.move(g, "d8d5")
        self.assertEqual(self.at(g, "d5").kind, "P")

    def test_en_passant_uses_the_start_too(self):
        # Black's queen becomes a pawn, double-steps (Energetic) and is taken in passing.
        g = self.walk("3q3k/3P4/8/4P3/8/8/8/K7 w - - 0 1", "a1a2", "d8d7", "a2a3", energetic=True)
        self.assertEqual(self.at(g, "d7").kind, "P")
        self.assertEqual(self.move(g, "d7d5"), [])
        self.assertEqual(self.move(g, "e5d6"), [])
        self.assertEqual(self.at(g, "d6").kind, "Q")

    def test_last_rank(self):
        fen = "1r5k/P7/8/8/8/8/8/K7 w - - 0 1"
        self.assertEqual(self.at(self.walk(fen, "a7b8Q"), "b8").kind, "R")  # not the promotion choice
        self.assertEqual(self.at(self.walk(fen, "a7a8N"), "a8").kind, "N")
        # A piece that would be a pawn on its last rank promotes at once.
        pawn = "1p5k/8/8/8/8/8/8/KR6 w - - 0 1"
        self.assertEqual(self.at(self.walk(pawn, "b1b8N"), "b8").kind, "N")
        self.assertEqual(self.at(self.walk(pawn, "b1b8"), "b8").kind, "Q")
        # A promoted pawn is still a pawn at heart.
        g = self.walk("2r4k/P7/8/8/8/8/8/K7 w - - 0 1", "a7a8Q", "c8a8")
        self.assertEqual(self.at(g, "a8").kind, "P")

    def test_king_changes_and_is_still_the_king(self):
        g = self.walk("7k/8/8/8/8/8/1q6/K7 w - - 0 1", "a1b2")
        self.assertEqual(self.at(g, "b2").kind, "Q")
        self.assertEqual(g.board.royal_squares(WHITE), [parse_sq("b2")])
        self.assertTrue(g.board.in_check(BLACK))  # it gives check like a queen
        self.assertEqual(g.phase, "playing")  # and isn't too little to win with
        for v in BOTH:
            self.assertTrue(self.entry(g, v, "b2")["royal"])
        g = self.walk("1r5k/8/8/8/8/8/1n6/K7 w - - 0 1", hide_opponent=True)
        self.move(g, "a1b2")
        self.move(g, "b8b2")
        self.assertEqual(g.result, {"reason": "king_captured", "winner": BLACK})

    def test_a_changed_king_is_protected_and_can_be_mated(self):
        g = self.walk("1r5k/8/8/8/8/8/1n6/K7 w - - 0 1")
        self.assertNotEqual(self.move(g, "a1b2"), [])  # the rook guards the knight
        b = Board.from_fen("7k/8/8/8/8/8/5PPP/r5N1 w - - 0 1")
        b.squares[parse_sq("g1")].born = "K"
        b.squares[parse_sq("e2")] = b.squares.pop(parse_sq("f2"))
        for sq in ("f3", "h3", "e2"):
            b.squares[parse_sq(sq)] = b.squares.pop(parse_sq("g2")) if parse_sq("g2") in b.squares \
                else type(b.squares[parse_sq("h2")])(50 + ord(sq[0]), WHITE, "P", True)
        self.assertEqual(b.status(), ("checkmate", BLACK))

    def test_taking_a_king_does_not_make_one(self):
        g = self.game(None, skinwalker=True, custom_start=True, last_king=True,
                      position="K" + "R" + "." * 55 + "k" + "....." + "k")
        self.assertEqual(self.move(g, "b1b8"), [])
        self.assertEqual(self.at(g, "b8").kind, "K")
        self.assertEqual(g.board.royal_squares(WHITE), [parse_sq("a1")])
        self.assertFalse(self.entry(g, WHITE, "b8")["royal"])

    def test_secret_king_keeps_its_secret(self):
        g = self.game("7k/8/8/3n4/4P3/8/8/K7 w - - 0 1", skinwalker=True, secret_king=True)
        g.phase = "playing"
        g.board.royal = {WHITE: self.at(g, "e4").id, BLACK: self.at(g, "h8").id}
        self.move(g, "e4d5")
        self.assertEqual(g.board.royal_squares(WHITE), [parse_sq("d5")])
        self.assertNotIn("royal", self.entry(g, BLACK, "d5"))

    def test_hidden_kings_get_no_crown(self):
        for mod, blind in (("hide_own", WHITE), ("hide_opponent", BLACK)):
            g = self.walk("7k/8/8/8/8/8/1q6/K7 w - - 0 1", "a1b2", **{mod: True, "auto_reveal": True})
            self.assertNotIn("royal", self.entry(g, blind, "b2"))
            self.assertIsNone(self.entry(g, blind, "b2")["kind"])

    def test_auto_reveal_starts_over_with_the_new_skin(self):
        fen = "7k/p7/8/3n4/4P3/8/8/K7 w - - 0 1"
        # Black saw the knight that was taken, so the new piece is no mystery.
        g = self.walk(fen, "e4d5", hide_opponent=True, auto_reveal=True)
        e = self.entry(g, BLACK, "d5")
        self.assertEqual((e["hint"], e["certain"]), ("N", True))
        # White didn't, and only knows that it moved like no other piece.
        g = self.walk(fen, "e4d5", hide_opponent=True, hide_own=True, auto_reveal=True)
        self.assertFalse(self.entry(g, WHITE, "d5")["certain"])
        for m in ("h8h7", "d5f6"):
            self.assertEqual(self.move(g, m), [])
        e = self.entry(g, BLACK, "f6")
        self.assertEqual((e["hint"], e["certain"]), ("N", True))
        self.assertIn("P", self.at(g, "f6").origins)

    def test_hints_never_contradict_the_truth(self):
        for seed in range(12):
            rng = random.Random(seed)
            mods = {k: rng.random() < 0.3 for k in MODIFIER_KEYS}
            mods.update(skinwalker=True, hide_opponent=True, hide_own=True, auto_reveal=True,
                        secret_king=False, rearrange=False, delayed_reveal=False)
            g = self.game(**mods)
            for _ in range(120):
                if g.phase == "over":
                    break
                m = rng.choice(g.board.legal_moves())
                caps = [x for x in g.board.legal_moves() if x.to in g.board.squares and not x.mounts]
                m = rng.choice(caps) if caps else m
                g._handle_move(g.board.turn, {"from": m.frm, "to": m.to, "promo": "R"})
                for sq, p in g.board.squares.items():
                    self.assertIn(p.kind, p.candidates, (seed, mods, sq))
                    self.assertIn(p.born, p.origins or p.candidates, (seed, mods, sq))


class BotTests(Base):
    def test_bot_knows_what_hidden_pieces_became(self):
        """From the standard start it can follow every change for certain."""
        for mods in ({"hide_opponent": True}, {"hide_own": True}, {},
                     {"hide_own": True, "hide_opponent": True},
                     {"hide_own": True, "hide_opponent": True, "delayed_reveal": True}):
            for seed in range(6):
                rng = random.Random(seed)
                g = self.game(skinwalker=True, **mods)
                mem = Memory(BLACK, g.rules, rng, None)
                mem.update(g.view(BLACK))
                for _ in range(50):
                    legal = g.board.legal_moves()
                    caps = [x for x in legal if x.to in g.board.squares
                            and not g.board.is_royal(g.board.squares[x.to])]
                    # No promotions: those are a matter of guessing.
                    ok = [x for x in caps or legal if x.to[1] not in (0, 7)] or legal
                    m = rng.choice(ok)
                    g._handle_move(g.board.turn, {"from": m.frm, "to": m.to, "promo": "Q"})
                    if g.phase == "over" or any(p.kind != p.born == "P" and p.moved and sq[1] in (0, 7)
                                                for sq, p in g.board.squares.items()):
                        break
                    state = g.view(BLACK)
                    mem.update(state)
                    mem.board = mem.imagine(state)
                    if state["delayed"]:
                        continue
                    for sq, p in g.board.squares.items():
                        q = mem.board.squares[sq]
                        self.assertEqual((q.kind, q.born), (p.kind, p.born), (mods, seed, sq))


if __name__ == "__main__":
    unittest.main()
