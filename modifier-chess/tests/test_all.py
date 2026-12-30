"""Run with:  python -m unittest discover tests"""
import json
import socket
import time
import unittest

from modifier_chess.engine import BLACK, BOTH, WHITE, Board, perft, parse_sq, sq_name
from modifier_chess.net import DISCOVERY_PORT, Discovery, NetClient, beacon_payload
from modifier_chess.server import MAX_SPECTATORS, GameServer


class PerftTests(unittest.TestCase):
    def test_start(self):
        self.assertEqual(perft(Board.standard(), 3), 8902)

    def test_kiwipete(self):  # castling, en passant, promotions
        b = Board.from_fen("r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1")
        self.assertEqual(perft(b, 2), 2039)

    def test_position3(self):
        b = Board.from_fen("8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1")
        self.assertEqual(perft(b, 3), 2812)

    def test_position4(self):
        b = Board.from_fen("r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1")
        self.assertEqual(perft(b, 2), 264)


class AutoRevealTests(unittest.TestCase):
    def mv(self, b, a, c):
        m = b.find_legal(parse_sq(a), parse_sq(c), None)
        self.assertIsNotNone(m, f"{a}-{c} should be legal")
        b.make_move(m)

    def test_reveal_progression(self):
        b = Board.standard()
        q = b.squares[parse_sq("d1")]
        n = b.squares[parse_sq("g1")]
        p = b.squares[parse_sq("e2")]
        self.assertEqual(q.hint(), "P")
        self.mv(b, "e2", "e4"); self.assertEqual(p.hint(), "P")   # pawn double step
        self.mv(b, "e7", "e5")
        self.mv(b, "g1", "f3"); self.assertEqual(n.candidates, ["N"])
        self.mv(b, "b8", "c6")
        self.mv(b, "d1", "e2"); self.assertEqual(q.hint(), "B")   # diagonal step
        self.mv(b, "c6", "b8")
        self.mv(b, "e2", "e3"); self.assertEqual(q.hint(), "K")   # + straight step -> K/Q
        self.mv(b, "b8", "c6")
        self.mv(b, "e3", "a3"); self.assertEqual(q.candidates, ["Q"])  # long slide

    def test_shuffle_keeps_pieces(self):
        b = Board.standard()
        b.shuffle([WHITE])
        kinds = sorted(p.kind for _, p in b.pieces(WHITE))
        self.assertEqual(kinds, sorted("RNBQKBNR" + "P" * 8))
        self.assertTrue(all(sq[1] in (0, 1) for sq, _ in b.pieces(WHITE)))

    def test_setup_move_bounds(self):
        b = Board.standard()
        self.assertTrue(b.setup_move(WHITE, parse_sq("d1"), parse_sq("d4")))
        self.assertFalse(b.setup_move(WHITE, parse_sq("d4"), parse_sq("d5")))
        self.assertFalse(b.setup_move(WHITE, parse_sq("d7"), parse_sq("d4")))


def wait_state(client, pred=lambda s: True, timeout=3.0):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            m = client.inbox.get(timeout=0.1)
        except Exception:
            continue
        if m.get("type") == "state":
            last = m
            if pred(m):
                return m
    raise AssertionError(f"no matching state; last={last and last['phase']}")


def connect(server, name, host=False):
    c = NetClient()
    c.connect("127.0.0.1", server.port)
    hello = {"type": "hello", "name": name}
    if host:
        hello["token"] = server.host_token
    c.send(hello)
    return c


class NetworkTests(unittest.TestCase):
    def test_hidden_game_fools_mate(self):
        mods = {"hide_opponent": True, "hide_own": True, "auto_reveal": True, "markers": True}
        srv = GameServer(0, mods, WHITE, bind="127.0.0.1")
        try:
            w = connect(srv, "Hosty", host=True)
            b = connect(srv, "Joiner")
            sw = wait_state(w, lambda s: s["phase"] == "playing")
            sb = wait_state(b, lambda s: s["phase"] == "playing")
            self.assertEqual(sw["you"], WHITE)
            self.assertEqual(sb["you"], BLACK)
            # No identities leak to either player, and no legal-move list.
            for s in (sw, sb):
                self.assertTrue(all(p["kind"] is None for p in s["pieces"]))
                self.assertEqual(s["legal"], [])
            # Raw JSON should not contain any piece letters as kinds.
            self.assertNotIn('"kind": "K"', json.dumps(sb))
            moves = [(w, "f2", "f3"), (b, "e7", "e5"), (w, "g2", "g4"), (b, "d8", "h4")]
            for c, a, z in moves:
                c.send({"type": "move", "from": list(parse_sq(a)), "to": list(parse_sq(z))})
                time.sleep(0.15)
            # No checkmate with hidden pieces, and nobody is told about the check.
            sw = wait_state(w, lambda s: s["turn"] == WHITE and s["last_move"]["to"] == [7, 3])
            self.assertEqual((sw["phase"], sw["in_check"]), ("playing", False))
            for c, a, z in [(w, "a2", "a3"), (b, "h4", "e1")]:
                c.send({"type": "move", "from": list(parse_sq(a)), "to": list(parse_sq(z))})
                time.sleep(0.15)
            sb = wait_state(b, lambda s: s["phase"] == "over")
            self.assertEqual(sb["result"], {"reason": "king_captured", "winner": BLACK})
            self.assertTrue(all(p["kind"] for p in sb["pieces"]))  # revealed at game end
        finally:
            srv.stop()

    def test_illegal_and_hints(self):
        srv = GameServer(0, {"hide_opponent": True, "auto_reveal": True}, WHITE, bind="127.0.0.1")
        try:
            w = connect(srv, "A", host=True)
            b = connect(srv, "B")
            wait_state(w, lambda s: s["phase"] == "playing")
            w.send({"type": "move", "from": [0, 0], "to": [0, 5]})  # rook through pawn
            end = time.time() + 2
            got_err = False
            while time.time() < end and not got_err:
                m = w.inbox.get(timeout=1)
                got_err = m.get("type") == "error"
            self.assertTrue(got_err)
            w.send({"type": "move", "from": list(parse_sq("g1")), "to": list(parse_sq("f3"))})
            sb = wait_state(b, lambda s: s["turn"] == BLACK)
            knight = [p for p in sb["pieces"] if p["sq"] == list(parse_sq("f3"))][0]
            self.assertEqual((knight["kind"], knight["hint"], knight["certain"]), (None, "N", True))
            own = [p for p in sb["pieces"] if p["color"] == BLACK]
            self.assertTrue(all(p["kind"] for p in own))  # own pieces visible
        finally:
            srv.stop()

    def test_setup_phase_and_third_player(self):
        srv = GameServer(0, {"rearrange": True, "random_black": True}, BLACK, bind="127.0.0.1")
        try:
            h = connect(srv, "Host", host=True)
            j = connect(srv, "Join")
            sh = wait_state(h, lambda s: s["phase"] == "setup")
            self.assertEqual(sh["you"], BLACK)
            self.assertTrue(all(p["color"] == BLACK for p in sh["pieces"]))  # opponent hidden in setup
            x = NetClient(); x.connect("127.0.0.1", srv.port); x.send({"type": "hello", "name": "X"})
            m = x.inbox.get(timeout=2)
            self.assertEqual(m["type"], "error")
            j.send({"type": "setup_move", "from": [3, 0], "to": [3, 3]})
            sj = wait_state(j, lambda s: any(p["sq"] == [3, 3] for p in s["pieces"]))
            j.send({"type": "ready"}); h.send({"type": "ready"})
            sj = wait_state(j, lambda s: s["phase"] == "playing")
            self.assertEqual(len(sj["pieces"]), 32)
        finally:
            srv.stop()


class FogTests(unittest.TestCase):
    def test_engine_king_capture(self):
        b = Board.from_fen("4k3/8/8/8/8/8/4R3/4K3 b - - 0 1")
        b.king_capture = BOTH
        # Black may "ignore" check (moving along the file stays attacked).
        moves = {(m.frm, m.to) for m in b.legal_moves()}
        self.assertIn((parse_sq("e8"), parse_sq("e7")), moves)
        b.make_move(b.find_legal(parse_sq("e8"), parse_sq("e7"), None))
        b.make_move(b.find_legal(parse_sq("e2"), parse_sq("e7"), None))
        self.assertEqual(b.status(), ("king_captured", WHITE))

    def test_fog_view(self):
        srv = GameServer(0, {"fog_of_war": True}, WHITE, bind="127.0.0.1")
        try:
            w = connect(srv, "A", host=True)
            b = connect(srv, "B")
            sw = wait_state(w, lambda s: s["phase"] == "playing")
            self.assertTrue(all(p["color"] == WHITE for p in sw["pieces"]))
            self.assertEqual(sw["legal"], [])
            self.assertNotIn([0, 6], sw["fog"])
            self.assertIn([0, 2], sw["fog"])
            for c, a, z in [(w, "e2", "e4"), (b, "d7", "d5")]:
                c.send({"type": "move", "from": list(parse_sq(a)), "to": list(parse_sq(z))})
                time.sleep(0.15)
            sw = wait_state(w, lambda s: s["turn"] == WHITE and len(s["log"]) > 3)
            seen = [p for p in sw["pieces"] if p["color"] == BLACK]
            self.assertEqual([p["sq"] for p in seen], [list(parse_sq("d5"))])  # adjacent to e4
            self.assertIn("hidden by fog", sw["log"][-1])
            self.assertEqual(sw["last_move"], {"to": list(parse_sq("d5"))})
            sb = wait_state(b, lambda s: True, timeout=0.5) if not b.inbox.empty() else None
        finally:
            srv.stop()


class NewModifierTests(unittest.TestCase):
    def test_knightmare_moves(self):
        b = Board.standard()
        b.knightmare = BOTH
        moves = {(m.frm, m.to) for m in b.legal_moves()}
        self.assertIn((parse_sq("c1"), parse_sq("b3")), moves)   # bishop jumps
        self.assertIn((parse_sq("e1"), parse_sq("f3")), moves)   # king jumps
        self.assertIn((parse_sq("a2"), parse_sq("b4")), moves)   # pawn jumps
        # Knight-attacks by any piece give check.
        b2 = Board.from_fen("4k3/8/3B4/8/8/8/8/4K3 b - - 0 1")
        self.assertFalse(b2.in_check(BLACK))   # a bishop on d6 doesn't attack e8...
        b2.knightmare = BOTH
        self.assertTrue(b2.in_check(BLACK))    # ...unless it can jump like a knight
        b4 = Board.from_fen("4k3/8/3R4/8/8/8/8/4K3 b - - 0 1")
        self.assertFalse(b4.in_check(BLACK))
        b4.knightmare = BOTH
        self.assertTrue(b4.in_check(BLACK))

    def test_secret_king_engine(self):
        b = Board.from_fen("4k3/8/8/8/8/8/3PPP2/r3K2R w - - 0 1")
        rook_id = b.squares[parse_sq("h1")].id
        b.royal[WHITE] = rook_id
        # The ordinary king may now be "left" attacked; only the rook matters.
        self.assertFalse(b.in_check(WHITE))
        b.royal[WHITE] = b.squares[parse_sq("e1")].id
        self.assertTrue(b.in_check(WHITE))
        # Checkmate of the secret king (a rook boxed in by its own pawns and a
        # knight check) ends the game, even though the ordinary king is free.
        m = Board.from_fen("4k3/8/8/8/8/8/6PP/2K4R b - - 0 1")
        m.squares[parse_sq("e8")].kind = "N"   # a black knight on e8...
        m.royal[BLACK] = m.squares[parse_sq("e8")].id
        m.royal[WHITE] = m.squares[parse_sq("h1")].id
        m.make_move(m.find_legal(parse_sq("e8"), parse_sq("f6"), None))
        m.make_move(m.find_legal(parse_sq("c1"), parse_sq("d1"), None))
        m.make_move(m.find_legal(parse_sq("f6"), parse_sq("g4"), None))  # no check yet
        self.assertEqual(m.status()[0], "playing")
        self.assertFalse(m.in_check(WHITE))

    def test_secret_king_network(self):
        srv = GameServer(0, {"secret_king": True}, WHITE, bind="127.0.0.1")
        try:
            w = connect(srv, "A", host=True)
            b = connect(srv, "B")
            sw = wait_state(w, lambda s: s["phase"] == "setup")
            queen = [p for p in sw["pieces"] if p["sq"] == list(parse_sq("d1"))][0]
            w.send({"type": "set_royal", "id": queen["id"]})
            sw = wait_state(w, lambda s: any(p.get("royal") and p["id"] == queen["id"]
                                             for p in s["pieces"]))
            b.send({"type": "set_royal", "id": srv.board.squares[parse_sq("e8")].id})
            w.send({"type": "ready"}); b.send({"type": "ready"})
            sb = wait_state(b, lambda s: s["phase"] == "playing")
            self.assertTrue(all("royal" not in p for p in sb["pieces"] if p["color"] == WHITE))
            self.assertEqual(sum(1 for p in sb["pieces"] if p.get("royal")), 1)
            self.assertEqual(srv.board.king_square(WHITE), parse_sq("d1"))
        finally:
            srv.stop()

    def test_delayed_reveal(self):
        srv = GameServer(0, {"delayed_reveal": True}, WHITE, bind="127.0.0.1")
        try:
            w = connect(srv, "A", host=True)
            b = connect(srv, "B")
            wait_state(w, lambda s: s["phase"] == "playing")
            w.send({"type": "move", "from": list(parse_sq("e2")), "to": list(parse_sq("e4"))})
            sb = wait_state(b, lambda s: s["turn"] == BLACK)
            self.assertTrue(sb["delayed"])
            self.assertIn(list(parse_sq("e2")), [p["sq"] for p in sb["pieces"]])  # old position
            self.assertNotIn(list(parse_sq("e4")), [p["sq"] for p in sb["pieces"]])
            self.assertIn("revealed after your move", sb["log"][-1])
            b.send({"type": "move", "from": list(parse_sq("d7")), "to": list(parse_sq("d5"))})
            sb = wait_state(b, lambda s: s["turn"] == WHITE)
            self.assertIn(list(parse_sq("e4")), [p["sq"] for p in sb["pieces"]])  # now revealed
            sw = wait_state(w, lambda s: s["turn"] == WHITE)
            self.assertNotIn(list(parse_sq("d5")), [p["sq"] for p in sw["pieces"]])
            # A move that is impossible anyway must not reveal the unseen d5.
            w.send({"type": "move", "from": list(parse_sq("e4")), "to": list(parse_sq("e6"))})
            time.sleep(0.15)
            self.assertTrue(srv.view(WHITE)["delayed"])
        finally:
            srv.stop()


class SaddlesTests(unittest.TestCase):
    def mv(self, b, a, c):
        m = b.find_legal(parse_sq(a), parse_sq(c), None)
        self.assertIsNotNone(m, f"{a}-{c} should be legal")
        return b.make_move(m)

    def test_mount_and_ride(self):
        b = Board.standard()
        b.saddles = BOTH
        self.mv(b, "g1", "f3"); self.mv(b, "a7", "a6")
        self.mv(b, "e2", "e3"); self.mv(b, "a6", "a5")
        self.assertIsNone(self.mv(b, "f1", "d3"), "plain move")
        self.mv(b, "a5", "a4")
        # e2 is empty, so the queen slides d1-e2-f3 onto the knight.
        captured = self.mv(b, "d1", "f3")
        self.assertIsNone(captured)
        q = b.squares[parse_sq("f3")]
        self.assertEqual((q.kind, q.mount.kind), ("Q", "N"))
        self.assertEqual(len(list(b.pieces(WHITE))), 15)
        self.mv(b, "a4", "a3")
        self.mv(b, "f3", "g5")   # knight jump by the mounted queen
        self.assertTrue(b.is_attacked(parse_sq("e6"), WHITE))  # knight attack from g5

    def test_mount_rules(self):
        b = Board.standard()
        moves = {(m.frm, m.to) for m in b.legal_moves()}
        self.assertNotIn((parse_sq("g2"), parse_sq("g1")), moves)
        b.saddles = BOTH
        b2 = Board.from_fen("4k3/8/8/8/8/2N5/1P6/R3K3 w - - 0 1")
        b2.saddles = BOTH
        moves = {(m.frm, m.to) for m in b2.legal_moves()}
        self.assertIn((parse_sq("b2"), parse_sq("c3")), moves)      # pawn, diagonally
        self.assertNotIn((parse_sq("c3"), parse_sq("b2")), moves)   # knights can't mount
        b2.make_move(b2.find_legal(parse_sq("b2"), parse_sq("c3"), None))
        rider = b2.squares[parse_sq("c3")]
        b3 = b2.clone()
        self.assertEqual(b3.squares[parse_sq("c3")].mount.kind, "N")
        # Capturing the rider removes both.
        b4 = Board.from_fen("4k3/8/8/8/8/2N5/1P6/R3K3 w - - 0 1")
        b4.saddles = BOTH
        b4.make_move(b4.find_legal(parse_sq("b2"), parse_sq("c3"), None))
        b4.squares[parse_sq("c8")] = type(rider)(999, BLACK, "R")
        b4.make_move(b4.find_legal(parse_sq("c8"), parse_sq("c3"), None))
        self.assertEqual(len(list(b4.pieces(WHITE))), 2)

    def test_saddles_network(self):
        srv = GameServer(0, {"saddles": True}, WHITE, bind="127.0.0.1")
        try:
            w = connect(srv, "A", host=True)
            b = connect(srv, "B")
            sw = wait_state(w, lambda s: s["phase"] == "playing")
            # Rooks may climb onto the neighbouring knights from the start.
            self.assertIn([list(parse_sq("a1")), list(parse_sq("b1"))], sw["legal"])
            for c, a, z in [(w, "g1", "f3"), (b, "a7", "a6"), (w, "h2", "h3"), (b, "a6", "a5"),
                            (w, "h1", "h2"), (b, "a5", "a4")]:
                c.send({"type": "move", "from": list(parse_sq(a)), "to": list(parse_sq(z))})
                time.sleep(0.15)
            # The g2 pawn mounts the f3 knight diagonally.
            w.send({"type": "move", "from": list(parse_sq("g2")), "to": list(parse_sq("f3"))})
            sb = wait_state(b, lambda s: any(p.get("mounted") for p in s["pieces"]))
            self.assertIn("mounts a knight", sb["log"][-1])
        finally:
            srv.stop()


class PawnModifierTests(unittest.TestCase):
    def targets(self, b, frm):
        return {sq_name(m.to) for m in b.legal_moves() if m.frm == parse_sq(frm)}

    def test_energetic(self):
        b = Board.from_fen("4k3/8/8/8/8/4P3/8/4K3 w - - 0 1")
        self.assertEqual(self.targets(b, "e3"), {"e4"})
        b.energetic = BOTH
        self.assertEqual(self.targets(b, "e3"), {"e4", "e5"})
        b.make_move(b.find_legal(parse_sq("e3"), parse_sq("e5"), None))
        self.assertEqual(b.ep_target, parse_sq("e4"))
        blocked = Board.from_fen("4k3/8/8/8/4p3/4P3/8/4K3 w - - 0 1")
        blocked.energetic = BOTH
        self.assertEqual(self.targets(blocked, "e3"), set())

    def test_charge(self):
        b = Board.from_fen("4k3/8/8/4p3/4P3/8/8/4K3 w - - 0 1")
        self.assertEqual(self.targets(b, "e4"), set())
        b.charge = BOTH
        self.assertEqual(self.targets(b, "e4"), {"e5"})
        self.assertTrue(b.is_attacked(parse_sq("e5"), WHITE))
        # Two-square charge on the first move, over an empty square.
        c = Board.from_fen("4k3/8/8/8/3n4/8/3P4/4K3 w - - 0 1")
        c.charge = BOTH
        self.assertIn("d4", self.targets(c, "d2"))
        self.assertTrue(c.is_attacked(parse_sq("d4"), WHITE))
        # Charge alone gives no double step after the first move.
        c.make_move(c.find_legal(parse_sq("d2"), parse_sq("d3"), None))
        c.make_move(c.find_legal(parse_sq("d4"), parse_sq("f5"), None))
        c.squares[parse_sq("d5")] = c.squares.pop(parse_sq("f5"))
        self.assertNotIn("d5", self.targets(c, "d3"))
        c.energetic = BOTH
        self.assertIn("d5", self.targets(c, "d3"))

    def test_charge_gives_check(self):
        b = Board.from_fen("8/8/8/4k3/4P3/8/8/4K3 b - - 0 1")
        self.assertFalse(b.in_check(BLACK))
        b.charge = BOTH
        self.assertTrue(b.in_check(BLACK))


def spectate(server, name="Watcher"):
    c = NetClient()
    c.connect("127.0.0.1", server.port)
    c.send({"type": "spectate", "name": name})
    return c


def move(client, a, z):
    client.send({"type": "move", "from": list(parse_sq(a)), "to": list(parse_sq(z))})


def without_audience(state):
    return {k: v for k, v in state.items() if k not in ("log", "spectators")}


class SpectatorTests(unittest.TestCase):
    HIDDEN = {"hide_opponent": True, "hide_own": True, "auto_reveal": True, "markers": True,
              "fog_of_war": True, "secret_king": True, "delayed_reveal": True, "rearrange": True}

    def server(self, mods, **kw):
        srv = GameServer(0, mods, WHITE, bind="127.0.0.1", **{"allow_spectators": True, **kw})
        self.addCleanup(srv.stop)
        return srv

    def test_only_when_allowed(self):
        srv = self.server({}, allow_spectators=False)
        m = spectate(srv).inbox.get(timeout=2)
        self.assertEqual(m["type"], "error")
        self.assertIn("allowed", m["msg"])
        # The refused spectator didn't use up a seat.
        w, b = connect(srv, "A", host=True), connect(srv, "B")
        self.assertEqual(wait_state(b, lambda s: s["phase"] == "playing")["spectators"], [])

    def test_sees_everything_and_both_views(self):
        srv = self.server(self.HIDDEN)
        x = spectate(srv, "Zoe")  # may arrive before the opponent
        w = connect(srv, "A", host=True)
        wait_state(x, lambda s: s["phase"] == "waiting" and s["names"][WHITE] == "A")
        b = connect(srv, "B")
        sx = wait_state(x, lambda s: s["phase"] == "setup")
        self.assertEqual(len(sx["pieces"]), 32)
        self.assertTrue(all(p["kind"] for p in sx["pieces"]))
        self.assertEqual(sum(p["royal"] for p in sx["pieces"]), 0)  # nobody has picked yet
        for c, sq in ((w, "a1"), (b, "e8")):
            c.send({"type": "set_royal", "id": srv.board.squares[parse_sq(sq)].id})
        wait_state(x, lambda s: sum(p["royal"] for p in s["pieces"]) == 2)
        self.assertEqual(len(sx["views"][WHITE]["pieces"]), 16)
        w.send({"type": "setup_move", "from": [0, 1], "to": [0, 3]})
        wait_state(x, lambda s: any(p["sq"] == [0, 3] for p in s["pieces"]))
        w.send({"type": "ready"}); b.send({"type": "ready"})
        wait_state(w, lambda s: s["phase"] == "playing")
        move(w, "e2", "e4")
        sw = wait_state(w, lambda s: s["turn"] == BLACK)
        sb = wait_state(b, lambda s: s["turn"] == BLACK)
        sx = wait_state(x, lambda s: s["turn"] == BLACK)
        # Truth: the move, all identities, no fog. Views: exactly what was sent to each player.
        self.assertIn([4, 3], [p["sq"] for p in sx["pieces"]])
        self.assertTrue(all(p["kind"] for p in sx["pieces"]))
        self.assertIsNone(sx["fog"])
        self.assertFalse(sx["delayed"])
        self.assertIn("e2-e4", sx["log"][-1])
        self.assertEqual(sx["views"], {WHITE: sw, BLACK: sb})
        # The players know, but learn nothing else from it.
        self.assertEqual(sb["spectators"], ["Zoe"])
        self.assertTrue(sb["delayed"])
        self.assertNotIn("e2-e4", json.dumps(sb))
        self.assertNotIn("views", sb)
        self.assertTrue(all(p["kind"] is None for p in sb["pieces"] + sw["pieces"]))
        self.assertTrue(all("royal" not in p for p in sb["pieces"] if p["color"] == WHITE))

    def test_players_views_unchanged_by_spectator(self):
        srv = self.server(self.HIDDEN)
        w, b = connect(srv, "A", host=True), connect(srv, "B")
        before = wait_state(b, lambda s: s["phase"] == "setup")
        spectate(srv)
        after = wait_state(b, lambda s: s["spectators"])
        self.assertEqual(without_audience(before), without_audience(after))

    def test_cannot_act_and_joins_midgame(self):
        srv = self.server({"hide_opponent": True})
        w, b = connect(srv, "A", host=True), connect(srv, "B")
        wait_state(w, lambda s: s["phase"] == "playing")
        move(w, "e2", "e4")
        wait_state(b, lambda s: s["turn"] == BLACK)
        x = spectate(srv)
        wait_state(x)
        for m in ({"type": "resign"}, {"type": "hello", "token": srv.host_token},
                  {"type": "move", "from": [4, 6], "to": [4, 4]}, {"type": "spectate"}):
            x.send(m)
        # A player can't turn into a spectator to peek either.
        b.send({"type": "spectate", "name": "B"})
        move(b, "d7", "d5")
        sx = wait_state(x, lambda s: s["turn"] == WHITE)
        self.assertEqual((sx["phase"], sx["spectators"]), ("playing", ["Watcher"]))
        self.assertIn([3, 4], [p["sq"] for p in sx["pieces"]])
        x.close()
        sw = wait_state(w, lambda s: s["turn"] == WHITE and not s["spectators"])
        self.assertEqual(sw["phase"], "playing")  # leaving doesn't end the game

    def test_check_end_and_rematch(self):
        srv = self.server({})
        w, b = connect(srv, "A", host=True), connect(srv, "B")
        x = spectate(srv)
        wait_state(x, lambda s: s["phase"] == "playing")
        turn = {WHITE: BLACK, BLACK: WHITE}
        for c, me, a, z in ((w, WHITE, "e2", "e4"), (b, BLACK, "f7", "f6"), (w, WHITE, "d1", "h5")):
            move(c, a, z)
            s = wait_state(x, lambda s: s["turn"] == turn[me])
        self.assertTrue(s["in_check"])
        self.assertEqual((s["views"][WHITE]["in_check"], s["views"][BLACK]["in_check"]), (False, True))
        w.send({"type": "resign"})
        wait_state(x, lambda s: s["phase"] == "over")
        w.send({"type": "rematch"}); b.send({"type": "rematch"})
        s = wait_state(x, lambda s: s["phase"] == "playing")
        self.assertEqual(s["names"], {WHITE: "B", BLACK: "A"})
        w.close()
        self.assertEqual(wait_state(x, lambda s: s["phase"] == "over")["result"]["reason"], "disconnect")

    def test_limit(self):
        srv = self.server({})
        watchers = [spectate(srv, f"S{i}") for i in range(MAX_SPECTATORS)]
        for c in watchers:
            wait_state(c)
        extra = spectate(srv)
        self.assertEqual(extra.inbox.get(timeout=2)["type"], "error")
        watchers[0].close()
        time.sleep(0.2)
        wait_state(spectate(srv, "Late"))

    def test_stalled_spectator_does_not_block_players(self):
        srv = self.server({"hide_opponent": True})
        w, b = connect(srv, "A", host=True), connect(srv, "B")
        wait_state(b, lambda s: s["phase"] == "playing")
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        s.connect(("127.0.0.1", srv.port))  # and never reads
        self.addCleanup(s.close)
        s.sendall(b'{"type": "spectate"}\n')
        wait_state(w, lambda s: s["spectators"])
        start = time.time()
        with srv.lock:
            for _ in range(400):
                srv._broadcast()
        self.assertLess(time.time() - start, 20)
        move(w, "e2", "e4")
        wait_state(b, lambda s: s["turn"] == BLACK, timeout=10)

    def test_discovery_tells_full_and_watchable(self):
        d = Discovery()
        self.addCleanup(d.stop)
        time.sleep(0.3)
        if d.error:
            self.skipTest(d.error)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(s.close)
        old = json.dumps({"app": "modifier-chess/1", "name": "Old", "port": 1}).encode()
        for payload in (old, beacon_payload("New", 2, True), beacon_payload("Busy", 3, True, True)):
            s.sendto(payload, ("127.0.0.1", DISCOVERY_PORT))
        time.sleep(0.3)
        self.assertEqual([g[2:] for g in d.current()],
                         [("Old", True, False), ("New", True, True), ("Busy", False, True)])


if __name__ == "__main__":
    unittest.main()
