"""Computer opponent.  Run with:  python -m unittest discover tests"""
import random
import time
import unittest
from unittest import mock

from modifier_chess import bot as bots
from modifier_chess.bot import GHOST, Bot, BotProcess, Memory, Search
from modifier_chess.engine import BLACK, BOTH, WHITE, Board, parse_sq, sq_name
from modifier_chess.net import NetClient
from modifier_chess.server import MODIFIER_KEYS, GameServer, normalize_rulesets

FAST = {"easy": (1, 0.05, 90), "medium": (2, 0.08, 15), "hard": (3, 0.15, 0)}


class HostBot(Bot):
    """A bot in the host's seat, so two of them can play each other."""

    def __init__(self, server, level, seed):
        def send(client, msg, real=NetClient.send):
            real(client, {**msg, "token": server.host_token} if msg["type"] == "hello" else msg)
        with mock.patch.object(NetClient, "send", send):
            super().__init__(server.port, level, pause=0, seed=seed)


def best(board, depth=2):
    s = Search(board, time.monotonic() + 20)
    moves = [m for m in board.legal_moves() if m.promo in (None, "Q")]
    scores = s.score_root(moves, depth)
    top = max(scores, key=scores.get)
    return sq_name(top[0]) + sq_name(top[1]), s


class SearchTests(unittest.TestCase):
    def test_finds_mate_and_hanging_pieces(self):
        self.assertEqual(best(Board.from_fen("6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1"))[0], "a1a8")
        self.assertEqual(best(Board.from_fen("4k3/8/8/3q4/4P3/8/8/4K3 w - - 0 1"))[0], "e4d5")

    def test_avoids_stalemate(self):
        # Qf7 would be stalemate; a winning side has better.
        self.assertNotEqual(best(Board.from_fen("7k/8/6K1/8/8/8/8/5Q2 w - - 0 1"), 3)[0], "f1f7")

    def test_search_puts_everything_back(self):
        fen = "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1"
        for flags in ((), ("knightmare", "saddles", "energetic", "charge"),
                      ("skinwalker", "knightmare", "charge")):
            b = Board.from_fen(fen)
            for f in flags:
                setattr(b, f, BOTH)
            def snap(x):
                return {sq: (p.id, p.kind, p.moved, p.mount and p.mount.id)
                        for sq, p in x.squares.items()}, x.turn, x.ep_target
            before = snap(b)
            _, s = best(b, 1)
            self.assertEqual(snap(s.b), before)
            self.assertEqual(s.score, sum(s.worth(p, sq) for sq, p in s.b.squares.items()))


class FairnessTests(unittest.TestCase):
    """The bot's picture of the board comes from its own view and nothing else."""

    def memory(self, mods, prepare=lambda b: None):
        srv = GameServer(0, mods, WHITE, bind="127.0.0.1")
        self.addCleanup(srv.stop)
        srv._start_game()
        prepare(srv.board)
        srv.phase = "playing"
        srv.board.turn = BLACK
        mem = Memory(BLACK, normalize_rulesets(mods), random.Random(1))
        state = srv.view(BLACK)
        mem.update(state)
        return srv, mem, state

    def test_shuffled_hidden_pieces_are_only_guessed(self):
        srv, mem, state = self.memory({"hide_opponent": True, "random_white": True})
        ids = {p.id for _, p in srv.board.pieces(WHITE)}
        self.assertFalse(ids & set(mem.kinds))
        worlds = [mem.imagine(state) for _ in range(5)]
        layouts = {tuple(sorted((sq, p.kind) for sq, p in w.pieces(WHITE))) for w in worlds}
        self.assertGreater(len(layouts), 1)
        for w in worlds:
            self.assertEqual(sorted(p.kind for _, p in w.pieces(WHITE)), sorted("RNBQKBNR" + "P" * 8))

    def test_fog_fills_in_ghosts_not_the_truth(self):
        def hide_queen_forward(b):
            b.squares[parse_sq("d4")] = b.squares.pop(parse_sq("d1"))
        srv, mem, state = self.memory({"fog_of_war": True}, hide_queen_forward)
        w = mem.imagine(state)
        self.assertNotIn(parse_sq("d4"), w.squares)  # it hasn't been seen there
        self.assertTrue(all(p.id >= GHOST for _, p in w.pieces(WHITE)))
        self.assertEqual(len(list(w.pieces(WHITE))), 16)

    def test_secret_king_is_not_known(self):
        def pick(b):
            b.royal[WHITE] = b.squares[parse_sq("a2")].id
        srv, mem, state = self.memory({"secret_king": True, "hide_opponent": True}, pick)
        self.assertGreater(len({mem.imagine(state).royal[WHITE] for _ in range(20)}), 3)


class GameTests(unittest.TestCase):
    def play(self, mods, seed, limit=12.0, moves=25):
        """Two bots play until the game ends or enough moves have been made."""
        srv = GameServer(0, mods, WHITE, bind="127.0.0.1")
        problems = []
        with mock.patch.object(bots, "STRENGTH", FAST), \
                mock.patch.object(bots.traceback, "print_exc",
                                  lambda: problems.append(bots.traceback.format_exc())):
            pair = [Bot(srv.port, "medium", pause=0, seed=seed), HostBot(srv, "easy", seed + 1)]
            try:
                end = time.time() + limit
                while time.time() < end and srv.phase != "over" and srv.board.fullmove < moves:
                    time.sleep(0.01)
                self.assertEqual(problems, [])
                self.assertTrue(srv.phase == "over" or srv.board.fullmove >= moves,
                                f"stuck in {srv.phase} at move {srv.board.fullmove} with {mods}")
                self.assertNotEqual((srv.result or {}).get("reason"), "disconnect")
            finally:
                for b in pair:
                    b.close()
                srv.stop()

    def test_every_modifier_alone(self):
        for i, k in enumerate(MODIFIER_KEYS):
            with self.subTest(k):
                self.play({k: True}, i, moves=12)

    def test_modifiers_combined(self):
        rng = random.Random(7)
        for i in range(8):
            mods = {k: rng.random() < 0.45 for k in MODIFIER_KEYS}
            with self.subTest(mods):
                self.play(mods, i, moves=12)
        self.play({k: True for k in MODIFIER_KEYS}, 99, moves=12)

    def test_different_rulesets(self):
        rng = random.Random(11)
        for i in range(10):
            mods = {c: {k: rng.random() < 0.35 for k in MODIFIER_KEYS} for c in (WHITE, BLACK)}
            with self.subTest(mods):
                self.play(mods, i, moves=12)

    def test_against_a_person_with_rematch_and_spectator(self):
        srv = GameServer(0, {}, WHITE, bind="127.0.0.1", allow_spectators=True)
        self.addCleanup(srv.stop)
        b = Bot(srv.port, "easy", pause=0.3)
        self.addCleanup(b.close)
        c = NetClient(); c.connect("127.0.0.1", srv.port)
        self.addCleanup(c.close)
        c.send({"type": "hello", "name": "Joe", "token": srv.host_token})

        def until(pred):
            end = time.time() + 10
            while time.time() < end:
                m = c.inbox.get(timeout=10)
                if m["type"] == "state" and pred(m):
                    return m
            self.fail("nothing matched")
        s = until(lambda s: s["phase"] == "playing")
        self.assertEqual(s["names"][BLACK], "Computer (Easy)")
        c.send({"type": "move", "from": [4, 1], "to": [4, 3]})
        until(lambda s: s["turn"] == BLACK)
        x = NetClient(); x.connect("127.0.0.1", srv.port)  # while it is thinking
        self.addCleanup(x.close)
        x.send({"type": "spectate", "name": "Zoe"})
        until(lambda s: s["turn"] == WHITE)
        c.send({"type": "resign"})
        until(lambda s: s["phase"] == "over")
        c.send({"type": "rematch"})
        s = until(lambda s: s["phase"] == "playing" and s["turn"] == BLACK)  # it plays White now
        self.assertEqual((s["you"], s["names"][WHITE]), (BLACK, "Computer (Easy)"))

    def test_own_process(self):
        srv = GameServer(0, {}, WHITE, bind="127.0.0.1")
        b = BotProcess(srv.port, "hard")
        try:
            end = time.time() + 10
            while not srv.names[BLACK] and time.time() < end:
                time.sleep(0.02)
            self.assertEqual(srv.names[BLACK], "Computer (Hard)")
            srv.stop()  # it leaves by itself when the game closes
            self.assertEqual(b.process.wait(timeout=10), 0)
        finally:
            srv.stop()
            b.close()


if __name__ == "__main__":
    unittest.main()
