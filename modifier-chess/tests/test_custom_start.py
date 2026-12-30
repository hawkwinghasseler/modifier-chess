"""Custom starting positions, several kings, no kings, and Last king standing."""
import random
from collections import Counter

from modifier_chess import position as pos
from modifier_chess.bot import GHOST, Memory, Search
from modifier_chess.engine import (BLACK, BOTH, STANDARD_POSITION, WHITE, Board, parse_sq,
                                   position_squares, valid_position)
from modifier_chess.server import normalize_rulesets
from tests.test_bot import GameTests
from tests.test_king_secrets import Base

PLAY = GameTests.play
del GameTests  # keeps its tests from running twice


def preset(name, color=WHITE, mirror=True, start=STANDARD_POSITION):
    return pos.use_preset(start, name, color, mirror)


def fen_position(fen):
    rows = fen.split("/")[::-1]
    return "".join("." * int(ch) if ch.isdigit() else ch for row in rows for ch in row)


ARMY = fen_position("r2qk2r/pp1nn1pp/2b5/3p4/3P4/2B5/PP1NN1PP/R2QK2R")
MIXED = fen_position("k6P/8/3N4/8/8/8/1p5q/4K3")  # pieces on the far half
CROWD = fen_position("k7/8/PPPPPPPP/PPPPPPPP/PPPPPPPP/PPPPPPPP/PPPPPPPP/RNBQKBNR")


def kinds(board, color):
    return Counter(p.kind for _, p in board.pieces(color))


class PositionTests(Base):
    def custom(self, start, **mods):
        return self.game(custom_start=True, position=start, **mods)

    # ------------------------------------------------------------- editing
    def test_valid_positions(self):
        for name in pos.PRESETS:
            self.assertEqual(valid_position(preset(name)), name != "Empty", name)
        for bad in (None, 5, "", "." * 64, "K" + "." * 63, "Kx" + "k" * 62, list(STANDARD_POSITION)):
            self.assertFalse(valid_position(bad), bad)
        self.assertTrue(valid_position("Q" * 63 + "p"))

    def test_editing_with_and_without_mirror(self):
        s = pos.place(STANDARD_POSITION, 27, "Q", True)
        self.assertEqual((s[27], s[35]), ("Q", "q"))
        self.assertEqual(pos.mirrored(s, WHITE), s)
        self.assertEqual(pos.place(s, 35, "N", False)[27], "Q")
        for a, b in ((27, 0), (27, 35), (0, 63), (5, 5)):
            t = pos.move(s, a, b, True)
            self.assertEqual(sorted(t), sorted(s))
            self.assertEqual(pos.mirrored(t, WHITE), t)
        self.assertEqual(pos.move(s, 27, 40, False)[40], "Q")
        one = preset("Horde", BLACK, False)
        self.assertEqual(position_squares(one, WHITE), position_squares(STANDARD_POSITION, WHITE))
        self.assertEqual(pos.describe(one, BLACK), "28 pawns")
        self.assertEqual(preset("Standard", start=CROWD), STANDARD_POSITION)

    def test_remarks(self):
        kk = fen_position("k7/8/8/8/8/8/8/7K")
        self.assertIn("draw at once", pos.remark(kk, {"custom_start": True}))
        self.assertIn("at least one piece", pos.remark("." * 64, {}))
        self.assertEqual(pos.remark(STANDARD_POSITION, {}), "")
        self.assertIn("White has no king", pos.remark(preset("Horde", WHITE, False), {}))
        kings = preset("Kings", BLACK, False)
        self.assertIn("any of its kings", pos.remark(kings, {"custom_start": True}))
        self.assertIn("last king", pos.remark(kings, {"custom_start": True, "last_king": True}))

    # ------------------------------------------------------------ starting
    def test_the_board_starts_as_designed(self):
        for start in (ARMY, MIXED, CROWD, preset("Kings")):
            g = self.custom(start)
            for c in BOTH:
                self.assertEqual({sq: p.kind for sq, p in g.board.pieces(c)}, position_squares(start, c))
            self.assertEqual(g.view(WHITE)["position"], start)
        self.assertEqual(len(kinds(self.custom("Q" * 65).board, WHITE)), 6)  # unusable: standard
        self.assertIsNone(self.game(position=ARMY).position)  # not switched on

    def test_the_position_is_for_both_rulesets(self):
        rules = normalize_rulesets({"w": {"custom_start": True}, "b": {"last_king": True}})
        self.assertTrue(rules[BLACK]["custom_start"] and rules[BLACK]["last_king"])
        self.assertFalse(rules[WHITE]["last_king"])
        self.assertFalse(normalize_rulesets({"last_king": True})[WHITE]["last_king"])

    def test_random_arrangement_moves_the_custom_pieces(self):
        for start in (ARMY, MIXED, CROWD, "P" * 33 + "k" * 31):
            for sides in (["random_white"], ["random_black"], ["random_white", "random_black"]):
                g = self.custom(start, **{k: True for k in sides})
                for c, k in ((WHITE, "random_white"), (BLACK, "random_black")):
                    now = {sq: p.kind for sq, p in g.board.pieces(c)}
                    want = position_squares(start, c)
                    self.assertEqual(Counter(now.values()), Counter(want.values()))
                    if k not in sides:
                        self.assertEqual(now, want)
        g = self.custom(MIXED, random_white=True)
        self.assertLessEqual({sq[1] for sq, _ in g.board.pieces(WHITE)}, {0, 1})

    def test_rearranging_around_pieces_on_the_other_half(self):
        g = self.custom(MIXED, rearrange=True)
        seen = {tuple(p["sq"]) for p in g.view(WHITE)["pieces"] if p["color"] == BLACK}
        self.assertEqual(seen, {parse_sq("b2"), parse_sq("h2")})  # these can't be rearranged
        self.assertTrue(self.tell(g, WHITE, type="setup_move", **{"from": [4, 0], "to": [1, 1]}))
        self.assertTrue(self.tell(g, WHITE, type="setup_move", **{"from": [3, 5], "to": [3, 2]}))
        self.assertFalse(self.tell(g, WHITE, type="setup_move", **{"from": [4, 0], "to": [4, 1]}))

    def test_a_position_that_starts_in_checkmate_ends_at_once(self):
        g = self.custom(fen_position("4k3/8/8/4q3/8/8/P7/KB6"))
        self.assertEqual((g.phase, g.result), ("over", {"reason": "checkmate", "winner": BLACK}))

    # --------------------------------------------------------------- kings
    def test_any_king_loses_the_game(self):
        g = self.custom(fen_position("k7/8/8/8/7r/8/8/K6K"))
        v = g.view(WHITE)
        self.assertTrue(v["in_check"])
        self.assertEqual([p["sq"] for p in v["pieces"] if p.get("checked")], [[7, 0]])
        self.assertEqual(self.move(g, "a1a2"), ["Illegal move."])  # ignores the other king
        self.assertEqual(self.move(g, "h1g1"), [])
        fork = self.custom(fen_position("k7/8/8/8/8/2n5/8/1K1K4"))
        self.assertEqual(fork.result, {"reason": "checkmate", "winner": BLACK})

    def test_any_king_captured_ends_a_game_without_check(self):
        g = self.custom(fen_position("k7/8/8/8/7r/8/8/K6K"), fog_of_war=True)
        self.move(g, "a1a2")
        self.move(g, "h4h1")
        self.assertEqual(g.result, {"reason": "king_captured", "winner": BLACK})

    def test_last_king_standing(self):
        g = self.custom(fen_position("k7/8/8/8/7r/8/8/K6K"), last_king=True)
        self.assertFalse(g.view(WHITE)["in_check"])
        self.assertEqual(self.move(g, "a1a2"), [])
        self.move(g, "h4h1")
        self.assertEqual(g.phase, "playing")
        self.assertNotIn("king captured", g.view(WHITE)["log"][-1])
        self.move(g, "a2a3")
        self.move(g, "h1h3")
        self.assertTrue(g.view(WHITE)["in_check"])  # now it is the last one
        self.assertEqual(self.move(g, "a3b3"), ["Illegal move."])

    def test_last_king_standing_is_per_side(self):
        g = self.game(position=preset("Kings"), w={"custom_start": True, "last_king": True}, b={})
        self.assertEqual(g.board.royal_squares(WHITE), [])
        self.assertEqual(len(g.board.royal_squares(BLACK)), 3)

    def test_a_secret_king_is_the_only_one_that_counts(self):
        for last in (False, True):
            g = self.custom(preset("Kings"), secret_king=True, last_king=last)
            for c, sq in ((WHITE, "a2"), (BLACK, "a7")):
                self.tell(g, c, type="set_royal", id=self.at(g, sq).id)
                self.tell(g, c, type="ready")
            self.assertEqual(g.board.royal_squares(WHITE), [parse_sq("a2")])

    def test_no_king_fights_to_the_last_piece(self):
        g = self.custom(fen_position("k7/8/8/8/8/8/P6r/7N"))
        self.assertFalse(g.view(WHITE)["in_check"])
        self.move(g, "a2a3")
        self.move(g, "h2h1")
        self.assertEqual(g.phase, "playing")
        self.move(g, "a3a4")
        self.move(g, "h1h4")
        self.move(g, "a4a5")
        self.move(g, "h4h5")
        self.move(g, "a5a6")
        self.move(g, "h5h6")
        self.move(g, "a6a7")
        self.move(g, "a8a7")
        self.assertEqual(g.result, {"reason": "wiped_out", "winner": BLACK})

    def test_a_lone_king_can_start(self):
        self.assertEqual(self.custom(fen_position("rnbqkbnr/pppppppp/8/8/8/8/8/4K3")).phase, "playing")
        self.assertEqual(self.custom(fen_position("k7/8/8/8/8/8/8/7K")).result["reason"], "insufficient")

    # ------------------------------------------------------------- computer
    def memory(self, start, **mods):
        g = self.custom(start, **mods)
        v = g.view(BLACK)
        mem = Memory(BLACK, v["rulesets"], random.Random(1), v["position"])
        mem.update(v)
        return g, mem, mem.imagine(v)

    def test_the_computer_knows_the_starting_position(self):
        for start in (ARMY, MIXED, CROWD):
            g, _, b = self.memory(start, hide_opponent=True, hide_own=True)
            self.assertEqual({sq: p.kind for sq, p in b.squares.items()},
                             {sq: p.kind for sq, p in g.board.squares.items()})

    def test_the_computer_only_knows_the_pieces_of_a_shuffled_side(self):
        for hidden in ("hide_opponent", "fog_of_war"):
            g, mem, b = self.memory(ARMY, random_white=True, **{hidden: True})
            ids = {p.id for _, p in g.board.pieces(WHITE)}
            self.assertFalse(ids & set(mem.kinds))
            self.assertEqual(kinds(b, WHITE), kinds(g.board, WHITE))
        self.assertTrue(all(p.id >= GHOST for _, p in b.pieces(WHITE)))

    def test_the_computer_takes_the_last_piece(self):
        b = Board.from_fen("k7/P7/8/8/8/8/8/8 b - - 0 1")
        s = Search(b, 1e18)
        self.assertEqual([s.takes_king(m) for m in s.moves() if b.squares.get(m.to)], [True])

    def play_some(self, starts, seed):
        rng = random.Random(seed)
        for i, start in enumerate(starts):
            extra = {k: rng.random() < 0.3 for k in ("hide_opponent", "fog_of_war", "random_white",
                                                     "secret_king", "saddles", "rearrange",
                                                     "delayed_reveal", "random_black")}
            extra["last_king"] = i % 2 == 0
            with self.subTest(start=start, extra=extra):
                PLAY(self, {"custom_start": True, "position": start, **extra}, i, moves=8)

    def test_computers_play_custom_games(self):
        self.play_some([preset(n) for n in pos.PRESETS if n != "Empty"], 3)

    def test_computers_play_lopsided_games(self):
        self.play_some([ARMY, MIXED, CROWD, preset("Horde", WHITE, False), preset("Kings", BLACK, False),
                        preset("Kings", BLACK, False, CROWD.replace("k", "."))], 5)
