"""White and Black playing by different rulesets."""
import random
import unittest

from modifier_chess.bot import Memory
from modifier_chess.engine import BLACK, BOTH, WHITE, parse_sq
from modifier_chess.server import (MODIFIER_KEYS, normalize_modifiers, normalize_rulesets,
                                   ruleset_keys)
from tests.test_king_secrets import Base


class RulesetTests(Base):
    def split(self, white=(), black=(), fen=None):
        return self.game(fen, w={k: True for k in white}, b={k: True for k in black})

    def targets(self, g, sq):
        return {m.to for m in g.board.legal_moves() if m.frm == parse_sq(sq)}

    def piece(self, g, viewer, sq):
        return next((p for p in g.view(viewer)["pieces"] if tuple(p["sq"]) == parse_sq(sq)), None)

    # ------------------------------------------------------------- choosing
    def test_one_ruleset_is_symmetric(self):
        for k in MODIFIER_KEYS:
            mods = {k: True, "hide_opponent": True}
            rules = normalize_rulesets(mods)
            self.assertEqual(rules[WHITE], normalize_modifiers(mods))
            self.assertEqual(rules[WHITE], rules[BLACK])

    def test_each_ruleset_is_checked_by_itself(self):
        rules = normalize_rulesets({"w": {"markers": True, "three_strikes": True},
                                    "b": {"markers": True, "hide_own": True, "three_strikes": True}})
        self.assertFalse(rules[WHITE]["markers"] or rules[WHITE]["three_strikes"])
        self.assertTrue(rules[BLACK]["markers"] and rules[BLACK]["three_strikes"])
        self.assertEqual(normalize_rulesets({"b": {"charge": True}})[WHITE], normalize_modifiers({}))

    def test_each_side_decides_about_its_own_shuffle(self):
        rules = normalize_rulesets({"w": {"random_white": True, "random_black": True}, "b": {}})
        for c in BOTH:
            self.assertTrue(rules[c]["random_white"])
            self.assertFalse(rules[c]["random_black"])
        self.assertEqual(ruleset_keys(rules[WHITE], WHITE), ["random_white"])
        self.assertEqual(ruleset_keys(rules[BLACK], BLACK), [])

    def test_players_are_told_both_rulesets(self):
        g = self.split(white=["fog_of_war"], black=["charge"])
        for c in BOTH:
            v = g.view(c)
            self.assertEqual(v["rulesets"], g.rules)
            self.assertEqual(v["modifiers"], g.rules[c])

    # --------------------------------------------------------------- moving
    def test_movement_rules_belong_to_the_mover(self):
        g = self.split(white=["knightmare", "energetic"], black=["charge"])
        self.assertIn(parse_sq("d3"), self.targets(g, "e1"))
        self.move(g, "e2e4")
        self.assertNotIn(parse_sq("d6"), self.targets(g, "e8"))
        self.move(g, "e7e5")
        self.assertNotIn(parse_sq("e5"), self.targets(g, "e4"))  # no Charge! for White
        self.move(g, "a2a3")
        self.assertIn(parse_sq("e4"), self.targets(g, "e5"))
        self.move(g, "h7h6")
        self.assertIn(parse_sq("a5"), self.targets(g, "a3"))  # Energetic
        self.move(g, "h2h3")
        self.assertNotIn(parse_sq("h4"), self.targets(g, "h6"))

    def test_check_counts_the_attackers_rules(self):
        fen = "4k3/8/8/3p4/8/4K3/8/8 w - - 0 1"
        self.assertTrue(self.split(black=["knightmare"], fen="8/8/2k5/8/3K4/8/8/7r w - - 0 1")
                        .view(WHITE)["in_check"])
        self.assertFalse(self.split(white=["knightmare"], fen="8/8/2k5/8/3K4/8/8/7r w - - 0 1")
                         .view(WHITE)["in_check"])
        self.assertIn(parse_sq("d3"), self.targets(self.split(white=["charge"], fen=fen), "e3"))
        self.assertNotIn(parse_sq("d3"), self.targets(
            self.split(black=["charge", "energetic"], fen=fen), "e3"))

    def test_saddles_for_one_side(self):
        g = self.split(white=["saddles"])
        self.assertIn(parse_sq("b1"), self.targets(g, "a1"))
        self.move(g, "a1b1")
        self.assertEqual(self.targets(g, "a8"), set())

    # --------------------------------------------------------------- seeing
    def test_hiding_is_per_viewer(self):
        g = self.split(white=["hide_opponent", "auto_reveal"])
        self.assertIsNone(self.piece(g, WHITE, "e8")["kind"])
        self.assertEqual(self.piece(g, WHITE, "e8")["hint"], "P")
        self.assertEqual(self.piece(g, BLACK, "e1")["kind"], "K")
        self.assertEqual(g.view(WHITE)["legal"], [])
        self.move(g, "e2e4")
        self.assertNotEqual(g.view(BLACK)["legal"], [])

    def test_fog_is_per_viewer(self):
        g = self.split(black=["fog_of_war"])
        self.assertIsNone(g.view(WHITE)["fog"])
        self.assertEqual(len(g.view(WHITE)["pieces"]), 32)
        self.assertEqual(len(g.view(BLACK)["pieces"]), 16)
        self.move(g, "e2e4")
        self.assertIn("hidden by fog", g.view(BLACK)["log"][-1])
        self.assertIsNone(self.piece(g, BLACK, "e4"))
        self.move(g, "e7e5")
        self.assertIn("e7-e5", g.view(WHITE)["log"][-1])

    def test_delay_is_per_viewer(self):
        g = self.split(white=["delayed_reveal"])
        self.move(g, "e2e4")
        self.assertIsNotNone(self.piece(g, BLACK, "e4"))
        self.assertFalse(g.view(BLACK)["delayed"])
        self.move(g, "e7e5")
        self.assertTrue(g.view(WHITE)["delayed"])
        self.assertIsNone(self.piece(g, WHITE, "e5"))
        self.move(g, "a2a3")
        self.assertIsNotNone(self.piece(g, WHITE, "e5"))
        self.assertIsNotNone(self.piece(g, BLACK, "a3"))

    # ---------------------------------------------------------------- check
    def test_only_the_side_that_sees_everything_has_check(self):
        g = self.split(white=["fog_of_war"], fen="4k3/8/8/8/8/8/4R3/K6r w - - 0 1")
        self.assertFalse(g.view(WHITE)["in_check"])
        self.assertEqual(self.move(g, "e2e3"), [])  # White may ignore the attack, unwarned
        v = g.view(BLACK)
        self.assertTrue(v["in_check"])  # Black sees the rook, so ordinary check applies
        self.assertEqual(self.move(g, "h1h2"), ["Illegal move."])
        self.assertEqual(self.move(g, "e8d8"), [])
        self.move(g, "e3e4")
        self.move(g, "h1a1")
        self.assertEqual(g.result, {"reason": "king_captured", "winner": BLACK})

    def test_a_hidden_side_can_still_checkmate(self):
        g = self.split(white=["hide_own"], fen="7k/8/6K1/8/8/8/8/R7 w - - 0 1")
        self.move(g, "a1a8")
        self.assertEqual(g.result, {"reason": "checkmate", "winner": WHITE})

    def test_strikes_are_per_side(self):
        g = self.split(white=["hide_own", "three_strikes"], black=["hide_own"])
        self.assertEqual(g.view(WHITE)["tries_left"], 3)
        for _ in range(3):
            self.move(g, "a2b4")
        self.assertEqual(g.board.turn, BLACK)
        for _ in range(5):
            self.move(g, "a7b5")
        self.assertEqual(g.board.turn, BLACK)
        self.assertIsNone(g.view(BLACK)["tries_left"])

    # ---------------------------------------------------------------- setup
    def test_only_the_side_with_a_setup_gets_ready(self):
        g = self.split(white=["rearrange"])
        self.assertEqual((g.phase, g.ready), ("setup", {WHITE: False, BLACK: True}))
        self.assertTrue(self.tell(g, BLACK, type="setup_move", **{"from": [0, 6], "to": [0, 5]}) == [])
        self.assertIsNotNone(self.at(g, "a7"))
        self.tell(g, BLACK, type="ready", ready=False)
        self.assertTrue(g.ready[BLACK])
        self.tell(g, WHITE, type="setup_move", **{"from": [0, 1], "to": [0, 3]})
        self.assertIsNone(self.piece(g, BLACK, "a4"))  # secret until the game starts
        self.tell(g, WHITE, type="ready")
        self.assertEqual(g.phase, "playing")
        self.assertIsNotNone(self.piece(g, BLACK, "a4"))

    def test_secret_king_for_one_side(self):
        g = self.split(black=["secret_king"])
        self.tell(g, WHITE, type="set_royal", id=g.board.squares[parse_sq("a2")].id)
        self.assertNotIn(WHITE, g.board.royal)
        self.tell(g, BLACK, type="set_royal", id=g.board.squares[parse_sq("a7")].id)
        self.tell(g, BLACK, type="ready")
        self.assertEqual(g.phase, "playing")
        self.assertFalse(any("royal" in p for p in g.view(WHITE)["pieces"]))
        self.assertEqual(sum(p.get("royal", False) for p in g.view(BLACK)["pieces"]), 1)
        self.assertEqual(g.board.king_square(WHITE), parse_sq("e1"))

    def test_rulesets_stay_with_the_colour_in_a_rematch(self):
        g = self.split(white=["fog_of_war"])
        g.holders = {c: {"conn": c, "color": k} for k, c in g.players.items()}
        self.tell(g, WHITE, type="resign")
        first = g.players[WHITE]
        self.tell(g, WHITE, type="rematch")
        self.tell(g, BLACK, type="rematch")
        self.assertIs(g.players[BLACK], first)
        self.assertIsNone(g.view(BLACK)["fog"])
        self.assertIsNotNone(g.view(WHITE)["fog"])
        welcome = [m for m in first.out if m["type"] == "welcome"][-1]
        self.assertFalse(welcome["modifiers"]["fog_of_war"])

    # ------------------------------------------------------------- computer
    def test_the_computer_uses_both_rulesets(self):
        g = self.split(white=["knightmare", "secret_king"], black=["hide_opponent", "charge"])
        g.phase = "playing"
        mem = Memory(BLACK, g.view(BLACK)["rulesets"], random.Random(1))
        mem.update(g.view(BLACK))
        b = mem.imagine(g.view(BLACK))
        self.assertEqual((b.knightmare, b.charge, b.king_capture), ({WHITE}, {BLACK}, {BLACK}))
        self.assertIn(WHITE, b.royal)
        self.assertNotIn(BLACK, b.royal)


if __name__ == "__main__":
    unittest.main()
