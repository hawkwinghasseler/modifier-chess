"""The end-of-game replay: both players' views, as they were at each step."""
import json
import time
import unittest

from modifier_chess.engine import BLACK, WHITE, parse_sq
from modifier_chess.net import NetClient
from modifier_chess.replay import FULL, Replay, pack
from modifier_chess.server import GameServer


class ReplayTests(unittest.TestCase):
    def start(self, **mods):
        self.srv = GameServer(0, mods, WHITE, bind="127.0.0.1", allow_spectators=True)
        self.addCleanup(self.srv.stop)
        self.c = {}
        for color, name in ((WHITE, "Ann"), (BLACK, "Bob")):
            c = self.c[color] = NetClient()
            self.addCleanup(c.close)
            c.connect("127.0.0.1", self.srv.port)
            c.send({"type": "hello", "name": name,
                    **({"token": self.srv.host_token} if color == WHITE else {})})
            self.wait(color, "state")
        self.seen = {WHITE: [], BLACK: []}
        self.drain()

    def wait(self, color, kind):
        end = time.time() + 3
        while time.time() < end:
            m = self.c[color].inbox.get(timeout=3)
            if m["type"] == kind:
                return m
        self.fail(f"no {kind}")

    def drain(self):
        time.sleep(0.15)
        out = {}
        for color, c in self.c.items():
            out[color] = [c.inbox.get_nowait() for _ in range(c.inbox.qsize())]
            self.seen[color] += [m for m in out[color] if m["type"] == "state"]
        return out

    def move(self, color, text, **extra):
        self.c[color].send({"type": "move", "from": parse_sq(text[:2]), "to": parse_sq(text[2:])})
        return self.drain()

    def replays(self, out):
        found = {c: [m for m in ms if m["type"] == "replay"] for c, ms in out.items()}
        self.assertEqual([len(found[WHITE]), len(found[BLACK])], [1, 1])
        self.assertEqual(found[WHITE], found[BLACK])
        return Replay(found[WHITE][0]["data"])

    def assert_same(self, step, live):
        for k in ("pieces", "last_move", "fog", "in_check", "delayed", "phase", "turn"):
            self.assertEqual(step[k], live[k], k)

    def test_matches_what_was_sent_live(self):
        """Every live state a player received is in the replay, unchanged."""
        for mods in ({}, {"hide_opponent": True, "hide_own": True, "auto_reveal": True},
                     {"fog_of_war": True}, {"delayed_reveal": True}):
            with self.subTest(mods=mods):
                self.start(**mods)
                self.seen = {c: [self.srv.view(c)] for c in (WHITE, BLACK)}
                for color, m in ((WHITE, "f2f3"), (BLACK, "e7e5"), (WHITE, "g2g4")):
                    out = self.move(color, m)
                    self.assertFalse([x for ms in out.values() for x in ms if x["type"] == "replay"])
                out = self.move(BLACK, "d8h4")
                if mods:  # no checkmate there
                    self.c[WHITE].send({"type": "resign"})
                    out = self.drain()
                r = self.replays(out)
                for color in (WHITE, BLACK):
                    live = [json.loads(json.dumps(v)) for v in self.seen[color]]
                    self.assertEqual(len(r), len(live))
                    for i, v in enumerate(live):
                        self.assert_same(r.state(i, color), v)
                self.assertEqual(r.state(len(r) - 1, WHITE)["phase"], "over")

    def test_hidden_stays_hidden_until_the_last_step(self):
        self.start(hide_opponent=True)
        self.move(WHITE, "e2e4")
        self.c[BLACK].send({"type": "resign"})
        r = self.replays(self.drain())
        for i in range(2):
            kinds = {p["color"]: set() for p in r.state(i, WHITE)["pieces"]}
            for p in r.state(i, WHITE)["pieces"]:
                kinds[p["color"]].add(p["kind"])
            self.assertEqual(kinds[BLACK], {None})
            self.assertNotIn(None, kinds[WHITE])
        self.assertTrue(all(p["kind"] for p in r.state(2, WHITE)["pieces"]))
        self.assertEqual(r.texts(WHITE), ["Start of the game.", "1. e2-e4", "Bob resigned."])

    def test_lost_turn_is_a_step(self):
        self.start(delayed_reveal=True, three_strikes=True)
        self.move(WHITE, "e2e4"); self.move(BLACK, "d7d5"); self.move(WHITE, "e4d5")
        for _ in range(3):
            out = self.move(BLACK, "d5d4")  # that pawn is already gone
        self.assertEqual(out[BLACK][-1]["type"], "error")
        self.c[BLACK].send({"type": "resign"})
        r = self.replays(self.drain())
        self.assertTrue(r.state(3, BLACK)["delayed"])
        self.assertIn("revealed after your move", r.texts(BLACK)[3])
        self.assertFalse(r.state(4, BLACK)["delayed"])
        self.assertEqual(len(r.state(4, BLACK)["pieces"]), 31)
        for c in (WHITE, BLACK):
            self.assertIn("Bob lost a turn", r.texts(c)[4])

    def test_markers(self):
        self.start(hide_opponent=True, markers=True)
        pid = next(p.id for _, p in self.srv.board.pieces(BLACK))
        self.move(WHITE, "e2e4")
        self.c[WHITE].send({"type": "markers", "markers": {pid: "Q", "7": "bogus"}})
        out = self.drain()
        self.assertEqual(out[BLACK], [])  # the opponent learns nothing
        self.move(BLACK, "e7e5")
        self.c[WHITE].send({"type": "markers", "markers": "junk"})
        self.assertEqual(self.drain()[WHITE][0]["type"], "error")
        self.c[WHITE].send({"type": "resign"})
        r = self.replays(self.drain())
        self.assertEqual([r.state(i, WHITE)["markers"] for i in range(3)], [{}, {pid: "Q"}, {pid: "Q"}])
        self.assertEqual(r.state(2, BLACK)["markers"], {})

    def watch(self):
        c = NetClient()
        self.addCleanup(c.close)
        c.connect("127.0.0.1", self.srv.port)
        c.send({"type": "spectate", "name": "Cat"})
        time.sleep(0.2)
        return c

    def got(self, client):
        return [client.inbox.get_nowait() for _ in range(client.inbox.qsize())]

    def test_spectators(self):
        self.start(hide_opponent=True, hide_own=True)
        self.move(WHITE, "e2e4")
        early = self.watch()  # their arrival must not end up in the move list
        self.move(BLACK, "e7e5")
        early.close()
        time.sleep(0.2)
        early = self.watch()
        self.move(WHITE, "d2d4")
        self.assertFalse([m for m in self.got(early) if m["type"] == "replay"])
        self.c[WHITE].send({"type": "resign"})
        r = self.replays(self.drain())
        for viewer in (WHITE, BLACK, FULL):
            self.assertEqual(r.texts(viewer), ["Start of the game.", "1. e2-e4", "1. ... e7-e5",
                                               "2. d2-d4", "Ann resigned."])
        self.assertTrue(all(p["kind"] for p in r.state(1, FULL)["pieces"]))
        self.assertIsNone(r.state(1, FULL)["you"])
        self.assertFalse(any(p["kind"] for p in r.state(1, WHITE)["pieces"]))
        for client in (early, self.watch()):  # there at the end, or arriving after it
            kinds = [m for m in self.got(client) if m["type"] == "replay"]
            self.assertEqual(len(kinds), 1)
            self.assertEqual(Replay(kinds[0]["data"]).steps, r.steps)
        for c in self.c.values():
            c.send({"type": "rematch"})
        self.drain()
        late = self.watch()  # the old replay is not offered during the next game
        self.assertFalse([m for m in self.got(late) if m["type"] == "replay"])

    def test_disconnect_and_rematch(self):
        self.start()
        self.move(WHITE, "e2e4")
        self.c[WHITE].send({"type": "resign"})
        self.replays(self.drain())
        for c in self.c.values():
            c.send({"type": "rematch"})
        self.drain()
        self.assertEqual(len(self.srv.steps), 1)
        self.move(BLACK, "e2e4")  # colours swapped: Bob is White now
        self.c[WHITE].close()
        time.sleep(0.2)
        out = self.drain()[BLACK]
        r = Replay(next(m for m in out if m["type"] == "replay")["data"])
        self.assertEqual(r.names, {WHITE: "Bob", BLACK: "Ann"})
        self.assertEqual(r.texts(WHITE)[-1], "Ann disconnected.")

    def test_no_replay_without_moves_to_show(self):
        self.start(rearrange=True)
        self.c[WHITE].send({"type": "resign"})
        self.assertFalse([m for ms in self.drain().values() for m in ms if m["type"] == "replay"])

    def test_bad_data(self):
        for bad in (None, "", "%%%", "AAAA", pack({}), pack([]),
                    pack({"names": {}, "modifiers": {}, "result": None, "viewers": ["w"], "steps": [{}]})):
            with self.assertRaises(ValueError):
                Replay(bad)


if __name__ == "__main__":
    unittest.main()
