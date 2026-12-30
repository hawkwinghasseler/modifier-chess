"""Nothing in the rules or messages may give away which piece is a king."""
import random
import unittest

from modifier_chess.engine import BLACK, KINDS, WHITE, Board, parse_sq
from modifier_chess.replay import Replay
from modifier_chess.server import GameServer, normalize_modifiers


class FakeConn:
    def __init__(self):
        self.out = []

    def send(self, msg):
        self.out.append(msg)

    def close(self):
        pass


class Base(unittest.TestCase):
    def game(self, fen=None, **mods):
        g = GameServer(0, mods, WHITE, bind="127.0.0.1")
        self.addCleanup(g.stop)
        g.players = {WHITE: FakeConn(), BLACK: FakeConn()}
        g._start_game()
        if fen:
            old, g.board = g.board, Board.from_fen(fen)
            for a in ("king_capture", "knightmare", "saddles", "energetic", "charge", "skinwalker"):
                setattr(g.board, a, getattr(old, a))
        return g

    def tell(self, g, color, **msg):
        out = g.players[color].out
        out.clear()
        g._handle({"conn": g.players[color], "color": color}, msg)
        return [m["msg"] for m in out if m["type"] == "error"]

    def move(self, g, text, promo=None):
        return self.tell(g, g.board.turn, type="move", promo=promo,
                         **{"from": parse_sq(text[:2]), "to": parse_sq(text[2:])})

    def at(self, g, sq):
        return g.board.squares.get(parse_sq(sq))


class CrownTests(Base):
    def test_no_crown_and_no_ready_until_picked(self):
        g = self.game(secret_king=True, hide_own=True, random_white=True)
        self.assertFalse(any(p.get("royal") for p in g.view(WHITE)["pieces"]))
        self.assertIn("Pick your secret king", self.tell(g, WHITE, type="ready")[0])
        self.assertFalse(g.ready[WHITE])
        self.tell(g, WHITE, type="set_royal", id=g.view(WHITE)["pieces"][3]["id"])
        self.assertEqual(sum(p["royal"] for p in g.view(WHITE)["pieces"]), 1)
        self.assertEqual(self.tell(g, WHITE, type="ready"), [])
        self.assertTrue(g.ready[WHITE])
        self.tell(g, WHITE, type="resign")  # Black never picked: no crown to show
        self.assertFalse(any(p["royal"] for p in g.view(WHITE)["pieces"] if p["color"] == BLACK))


class NoCheckTests(Base):
    def test_attacked_king_is_not_announced(self):
        for mod in ("hide_own", "hide_opponent"):
            g = self.game("4r2k/8/8/8/8/2N5/PP6/R3K2B w - - 0 1", **{mod: True})
            self.assertFalse(g.view(WHITE)["in_check"])
            self.assertEqual(self.move(g, "a2a3"), [])  # ignoring it is allowed
            self.assertEqual(self.move(g, "e8e1"), [])
            self.assertEqual(g.result, {"reason": "king_captured", "winner": BLACK})

    def test_own_king_cannot_probe_for_theirs(self):
        for k in "kqrbnp":
            for to in ("d5", "e5", "f5"):
                g = self.game(f"{'8' if k == 'k' else '7k'}/8/4{k}3/8/4K3/8/8/8 w - - 0 1",
                              hide_opponent=True)
                self.assertEqual(self.move(g, "e4" + to), [])

    def test_check_still_works_without_hidden_pieces(self):
        g = self.game("4r2k/8/8/8/8/8/PP6/R3K2B w - - 0 1")
        self.assertTrue(g.view(WHITE)["in_check"])
        self.assertEqual(self.move(g, "a2a3"), ["Illegal move."])


class RefusedTests(Base):
    FEN = "7k/8/8/8/8/8/P7/3K4 w - - 0 1"

    def test_third_refusal_loses_the_turn(self):
        g = self.game(self.FEN, hide_own=True, three_strikes=True)
        self.assertIn("2 tries left", self.move(g, "d1d6")[0])
        self.assertIn("1 try left", self.move(g, "d1h5")[0])
        self.assertEqual(g.view(WHITE)["tries_left"], 1)
        self.assertIsNone(g.view(BLACK)["tries_left"])
        self.assertIn("lost your turn", self.move(g, "d1d5")[0])
        self.assertEqual(g.board.turn, BLACK)
        self.assertIn("lost a turn", g.view(BLACK)["log"][-1])
        self.assertEqual(self.move(g, "h8g8"), [])
        self.assertEqual(g.view(WHITE)["tries_left"], 3)

    def test_message_comes_after_the_state(self):
        """The apps clear the error line whenever a state arrives."""
        g = self.game(self.FEN, hide_own=True, three_strikes=True)
        for _ in range(3):
            self.move(g, "d1d6")
            self.assertEqual(g.players[WHITE].out[-1]["type"], "error")

    def test_moves_no_piece_could_make_are_free(self):
        g = self.game(self.FEN, hide_own=True, three_strikes=True)
        for m in ("d1f4", "d1a1", "d1d1", "a2a2", "e4e5", "h8h7"):
            for _ in range(2):
                self.move(g, m)
        # d1-a1 is a clear line, so it counts; the rest do not.
        self.assertEqual(g.refused, 2)

    def test_whether_it_counts_never_depends_on_the_hidden_kind(self):
        rng = random.Random(4)
        for mods in ({}, {"saddles": True}, {"fog_of_war": True}, {"delayed_reveal": True}):
            g = self.game(hide_own=True, three_strikes=True, random_white=True, random_black=True, **mods)
            own = [sq for sq, _ in g.board.pieces(WHITE)]
            for _ in range(60):
                frm, to = rng.choice(own), (rng.randrange(8), rng.randrange(8))
                answers = set()
                for kind in KINDS:
                    g.board.squares[frm].kind = kind
                    answers.add(g._could_be_a_move(WHITE, frm, to))
                self.assertEqual(len(answers), 1)

    def test_off_by_default_and_only_when_something_is_hidden(self):
        for mod in ("hide_opponent", "hide_own", "fog_of_war", "delayed_reveal"):
            g = self.game(self.FEN, **{mod: True})
            for _ in range(5):
                self.assertEqual(self.move(g, "d1d6"), ["Illegal move."])
            self.assertIsNone(g.view(WHITE)["tries_left"])
            self.assertTrue(normalize_modifiers({"three_strikes": True, mod: True})["three_strikes"])
        self.assertFalse(normalize_modifiers({"three_strikes": True, "secret_king": True})["three_strikes"])

    def test_counts_moves_spoiled_by_the_unseen_move(self):
        g = self.game("k7/4p3/8/8/8/8/8/K3R3 w - - 0 1", delayed_reveal=True, three_strikes=True)
        self.move(g, "e1e6")
        for _ in range(3):
            self.assertEqual(g.board.turn, BLACK)
            self.assertTrue(g.view(BLACK)["delayed"])
            self.move(g, "e7e5")
        self.assertEqual(g.board.turn, WHITE)

    def test_lost_turn_with_delayed_reveal_and_in_the_replay(self):
        g = self.game(hide_own=True, three_strikes=True, delayed_reveal=True)
        self.move(g, "e2e4")
        for _ in range(3):
            self.assertTrue(g.view(BLACK)["delayed"])
            self.move(g, "a7a4")
        v = g.view(WHITE)
        self.assertEqual((v["turn"], v["delayed"], v["last_move"]), (WHITE, False, None))
        self.move(g, "d2d4")
        self.tell(g, WHITE, type="resign")
        r = Replay(g.replay_msg["data"])
        self.assertEqual([t for t in r.texts(WHITE) if "lost a turn" in t],
                         ["1. ... Black lost a turn (3 impossible moves)"])


class KingAttackedAtStartTests(Base):
    def test_first_move_can_take_the_king(self):
        for mods in ({"rearrange": True, "secret_king": True}, {"rearrange": True},
                     {"rearrange": True, "hide_opponent": True}):
            with self.subTest(mods=mods):
                g = self.game(**mods)
                self.tell(g, WHITE, type="setup_move", **{"from": (0, 0), "to": (0, 3)})
                self.tell(g, BLACK, type="setup_move", **{"from": (4, 7), "to": (0, 4)})
                if "secret_king" in mods:
                    self.tell(g, WHITE, type="set_royal", id=self.at(g, "e1").id)
                    self.tell(g, BLACK, type="set_royal", id=self.at(g, "a5").id)
                self.tell(g, WHITE, type="ready")
                self.tell(g, BLACK, type="ready")
                self.assertEqual(g.phase, "playing")
                self.assertEqual(self.move(g, "a4a5"), [])
                self.assertEqual(g.result, {"reason": "king_captured", "winner": WHITE})

    def test_random_starts_keep_attacked_kings_but_are_playable(self):
        attacked = 0
        for _ in range(60):
            g = self.game(random_white=True, random_black=True)
            attacked += g.board.in_check(WHITE) or g.board.in_check(BLACK)
            self.assertEqual(g.board.status()[0], "playing")
        self.assertGreater(attacked, 0)


class RoyalPawnEnPassantTests(Base):
    FEN = "4k3/4p3/8/3P4/8/8/8/4K3 b - - 0 1"

    def royal_pawn(self, fen, **mods):
        g = self.game(fen, secret_king=True, **mods)
        g.phase = "playing"
        g.board.royal[BLACK] = self.at(g, "e7").id
        return g

    def test_cannot_step_into_en_passant(self):
        g = self.royal_pawn(self.FEN)
        self.assertEqual(self.move(g, "e7e5"), ["Illegal move."])
        self.assertEqual(self.move(g, "e7e6"), ["Illegal move."])  # plainly attacked
        g = self.royal_pawn("4k3/4p3/8/2P5/8/8/8/4K3 b - - 0 1")
        self.assertEqual(self.move(g, "e7e5"), [])

    def test_capture_wins_when_there_is_no_check(self):
        g = self.royal_pawn(self.FEN, hide_opponent=True)
        self.assertEqual(self.move(g, "e7e5"), [])
        self.assertEqual(self.move(g, "d5e6"), [])
        self.assertEqual(g.result, {"reason": "king_captured", "winner": WHITE})


class DelayedBlunderTests(Base):
    def play(self, fen, first, second, **mods):
        g = self.game(fen, delayed_reveal=True, **mods)
        self.assertEqual(self.move(g, first), [])
        self.assertTrue(g._delayed_for(g.board.turn))
        return g, self.move(g, second)

    def test_blocked_sliders_capture_the_blocker(self):
        for piece, first, second, hit in (
                ("r", "g2g4", "h4a4", "g4"), ("q", "g2g4", "h4a4", "g4"), ("b", "g2g3", "h4e1", "g3")):
            g, msg = self.play(f"k7/p7/8/8/7{piece}/8/6P1/K7 w - - 0 1", first, second)
            self.assertIn(f"captured on {hit}", msg[0])
            self.assertEqual(self.at(g, hit).color, BLACK)
            self.assertIsNone(self.at(g, "h4"))
            self.assertIn("x" + hit, g.log[-1][0])
            self.assertEqual(g.players[WHITE].out[-1]["type"], "state")  # White isn't told why

    def test_two_step_pawn_goes_as_far_as_it_can(self):
        g, msg = self.play("k7/4p3/8/8/8/8/8/K3R3 w - - 0 1", "e1e5", "e7e5")
        self.assertIn("stopped at e6", msg[0])
        self.assertEqual(self.at(g, "e6").kind, "P")
        g, msg = self.play("k7/4p3/8/8/8/8/8/K3R3 w - - 0 1", "e1e6", "e7e5", charge=True)
        self.assertIn("captured on e6", msg[0])

    def test_other_spoiled_moves_are_refused_without_showing_why(self):
        for fen, first, second, other in (
                ("k7/4p3/8/8/8/8/8/K3R3 w - - 0 1", "e1e6", "e7e5", "a8b8"),   # blocked at once
                ("k7/4p3/8/8/8/8/8/K3R3 w - - 0 1", "e1e6", "e7e6", "a8b8"),   # blocked, one step
                ("k7/4p3/3R4/8/8/8/7P/K7 w - - 0 1", "d6d1", "e7d6", "e7e5"),  # target gone
                ("k7/4p3/8/8/8/8/8/K3R3 w - - 0 1", "e1e7", "e7e5", "a8b8")):  # piece captured
            with self.subTest(first=first, second=second):
                g, msg = self.play(fen, first, second)
                for _ in range(5):
                    self.assertEqual(msg, ["That move isn't possible. Choose another."])
                    v = g.view(BLACK)
                    self.assertEqual((v["turn"], v["delayed"]), (BLACK, True))
                    self.assertIn("revealed after your move", v["log"][-1])
                    msg = self.move(g, second)
                self.assertEqual(self.move(g, other), [])

    def test_refusals_read_the_same_whatever_the_hidden_piece_is(self):
        for kind in "pn":  # the move works on the board shown for a pawn, never for a knight
            g, msg = self.play(f"k7/4{kind}3/8/8/8/8/8/K3R3 w - - 0 1", "e1e6", "e7e5", hide_own=True)
            self.assertEqual(msg, ["That move isn't possible. Choose another."])

    def test_castling_captures_an_unseen_piece_in_the_way(self):
        for first, second, rook, king, log in (
                ("c4f1", "e1g1", "f1", "g1", "O-O (captures on f1)"),
                ("e4b1", "e1c1", "d1", "c1", "O-O-O (captures on b1)")):
            g, msg = self.play("k7/p7/8/8/2b1b3/8/8/R3K2R b KQ - 0 1", first, second)
            self.assertEqual(msg, ["An unseen piece was in the way, so castling captured it."])
            self.assertEqual((self.at(g, rook).kind, self.at(g, king).kind), ("R", "K"))
            self.assertIn(log, g.log[-1][0])
            self.assertEqual(len(list(g.board.pieces(BLACK))), 3)
            self.assertEqual(self.at(g, king).candidates, ["K"])

    def test_castling_without_the_rook(self):
        g, msg = self.play("r3k3/p7/8/8/8/8/6B1/K7 w q - 0 1", "g2a8", "e8c8")
        self.assertIn("king castled alone", msg[0])
        self.assertEqual(self.at(g, "c8").kind, "K")
        self.assertEqual(self.at(g, "a8").color, WHITE)
        self.assertEqual(self.at(g, "c8").candidates, ["K"])

    def test_castling_in_the_fog(self):
        g = self.game("k1r5/p7/8/8/8/8/8/R3K3 b Q - 0 1", fog_of_war=True)
        self.move(g, "c8c1")
        self.assertNotIn([2, 0], [p["sq"] for p in g.view(WHITE)["pieces"]])
        self.assertIn("captured it", self.move(g, "e1c1")[0])
        self.assertEqual((self.at(g, "c1").kind, self.at(g, "d1").kind), ("K", "R"))

    def test_castling_is_still_blocked_by_pieces_you_can_see(self):
        for mods in ({"hide_opponent": True}, {"fog_of_war": True}, {"hide_own": True}):
            g = self.game("k7/8/8/8/8/8/8/R3Kn1R w KQ - 0 1", **mods)
            self.assertEqual(self.move(g, "e1g1"), ["Illegal move."])
        g = self.game("k7/8/8/8/8/8/8/R3K2R w - - 0 1", hide_own=True)  # king has moved
        self.assertEqual(self.move(g, "e1g1"), ["Illegal move."])

    def test_king_in_danger_gets_no_warning(self):
        """The move goes through, and the king can be captured for it."""
        for fen, first, second, third in (
                ("4k3/p7/8/8/8/8/8/K6R w - - 0 1", "h1e1", "a7a6", "e1e8"),   # in check
                ("4k3/4n3/8/8/8/8/8/K6R w - - 0 1", "h1e1", "e7c6", "e1e8"),  # pinned
                ("4k3/p7/8/8/8/8/8/K6R w - - 0 1", "h1d1", "e8d8", "d1d8"),   # steps into it
                ("r3k3/p7/8/8/8/8/8/K6R w q - 0 1", "h1c1", "e8c8", "c1c8")):  # castles into it
            with self.subTest(first=first, second=second):
                g, msg = self.play(fen, first, second)
                self.assertFalse(any("king" in m for m in msg))
                self.assertFalse(g.view(BLACK)["in_check"])
                self.assertEqual(self.move(g, third), [])
                self.assertEqual(g.result, {"reason": "king_captured", "winner": WHITE})

    def test_impossible_anyway_reveals_nothing(self):
        g, msg = self.play("k7/8/8/8/7r/8/6P1/K7 w - - 0 1", "g2g4", "h4g5")
        self.assertEqual(msg, ["That move isn't possible. Choose another."])
        self.assertTrue(g.view(BLACK)["delayed"])

    def test_blunder_may_expose_the_own_king(self):
        # Bg5 blocks the rook and uncovers an attack from h1.
        g, msg = self.play("7k/8/8/r7/7B/8/8/1K5R w - - 0 1", "h4g5", "a5h5")
        self.assertIn("captured on g5", msg[0])
        self.assertEqual(self.move(g, "h1h8"), [])
        self.assertEqual(g.result, {"reason": "king_captured", "winner": WHITE})

    def test_with_hidden_own_pieces_blunder_can_take_the_king(self):
        g, _ = self.play("k7/8/8/8/7r/6K1/8/8 w - - 0 1", "g3g4", "h4a4", hide_own=True)
        self.assertEqual(g.result, {"reason": "king_captured", "winner": BLACK})
        self.assertEqual(g.refused, 0)


if __name__ == "__main__":
    unittest.main()
