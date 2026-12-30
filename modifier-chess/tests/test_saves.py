"""Ruleset and replay files."""
import json
import time
import unittest

from modifier_chess import saves
from modifier_chess.engine import BLACK, STANDARD_POSITION, WHITE, parse_sq
from modifier_chess.net import NetClient
from modifier_chess.position import use_preset
from modifier_chess.replay import FULL, Replay, pack
from modifier_chess.server import GameServer, normalize_rulesets


KINGS = use_preset(STANDARD_POSITION, "Kings", WHITE, False)


def ruleset(mods):
    return saves.load(saves.save_ruleset(mods).encode())


class RulesetFiles(unittest.TestCase):
    def test_same_game_after_loading(self):
        for mods in ({}, {"fog_of_war": True, "three_strikes": True},
                     {"custom_start": True, "last_king": True, "position": KINGS, "random_black": True},
                     {"w": {"hide_own": True, "auto_reveal": True}, "b": {"custom_start": True, "last_king": True},
                      "position": KINGS},
                     {"w": {"random_white": True}, "b": {"random_black": True, "saddles": True}}):
            with self.subTest(mods=mods):
                got = ruleset(mods)
                rules = normalize_rulesets(mods)
                self.assertEqual(got["rules"], rules)
                self.assertEqual(got["position"], mods.get("position"))
                self.assertEqual(got["split"], "w" in mods)
                self.assertEqual(got["unknown"], [])

    def test_unused_layout_is_left_out(self):
        self.assertNotIn("position", json.loads(saves.save_ruleset({"position": KINGS}))["rules"])

    def test_unknown_modifiers_are_reported(self):
        text = saves._file("ruleset", rules={"fog_of_war": True, "laser_eyes": True, "off": False})
        got = saves.load(text.encode())
        self.assertEqual(got["unknown"], ["laser_eyes"])
        self.assertTrue(got["rules"]["w"]["fog_of_war"])

    def test_bad_files(self):
        for data in (b"", b"\xff\xfe\x00", b"[]", b"{}", b"null", b"[" * 100000, b'{"app": "Other", "file": "ruleset"}',
                     b'{"app": "Modifier Chess", "file": []}',
                     *(saves._file("ruleset", rules=r).encode() for r in (
                         None, [], {"w": {}}, {"w": 1, "b": {}}, {"custom_start": True, "position": "QQ"},
                         {"custom_start": True, "position": ["K"]})),
                     *(saves._file("replay", data=d).encode() for d in (None, 5, "x", "é", pack({}), pack([])))):
            with self.subTest(data=data[:80]), self.assertRaises(ValueError):
                saves.load(data)


class ReplayFiles(unittest.TestCase):
    def play(self, mods):
        srv = GameServer(0, mods, WHITE, bind="127.0.0.1")
        self.addCleanup(srv.stop)
        clients = {}
        for color, name in ((WHITE, "Ann/?"), (BLACK, "Bob")):
            c = clients[color] = NetClient()
            self.addCleanup(c.close)
            c.connect("127.0.0.1", srv.port)
            c.send({"type": "hello", "name": name, **({"token": srv.host_token} if color == WHITE else {})})
            time.sleep(.1)
        clients[WHITE].send({"type": "markers", "markers": {"20": "Q"}})
        clients[WHITE].send({"type": "move", "from": parse_sq("e2"), "to": parse_sq("e4")})
        time.sleep(.1)
        clients[BLACK].send({"type": "resign"})
        while True:
            m = clients[WHITE].inbox.get(timeout=3)
            if m["type"] == "replay":
                return srv, Replay(m["data"])

    def test_same_replay_after_loading(self):
        srv, r = self.play({"w": {"hide_opponent": True, "markers": True},
                            "b": {"fog_of_war": True, "custom_start": True}, "position": KINGS})
        got = saves.load(saves.save_replay(r, WHITE).encode())
        back = got["replay"]
        self.assertEqual(got["viewer"], WHITE)
        self.assertEqual(len(back), len(r))
        for v in (WHITE, BLACK, FULL):
            for i in range(len(r)):
                self.assertEqual(back.state(i, v), r.state(i, v))
        self.assertEqual(back.state(1, WHITE)["markers"], {20: "Q"})
        self.assertEqual(back.rulesets, srv.rules)
        self.assertEqual(back.position, KINGS)
        self.assertEqual(back.final_state()["phase"], "over")
        # Saving a loaded replay again works too.
        self.assertEqual(saves.save_replay(back, WHITE), saves.save_replay(r, WHITE))
        self.assertRegex(saves.replay_name(r), r"^Ann__ vs Bob \d{4}-\d\d-\d\d \d\d\.\d\d\.mcreplay$")

    def test_older_and_damaged_replays(self):
        _, r = self.play({"fog_of_war": True})
        base = {"names": r.names, "modifiers": r.modifiers, "result": r.result,
                "viewers": r.viewers, "steps": r.steps}
        old = Replay(pack(base))  # as sent by version 1.8
        self.assertEqual(old.rulesets, {WHITE: r.modifiers, BLACK: r.modifiers})
        for path, bad in ((("pieces", 0, "kind"), "Z"), (("pieces", 0, "sq"), [9, 0]),
                          (("pieces", 0, "color"), "x"), (("pieces", 0, "sq"), 3), (("fog",), [[1]]),
                          (("last_move",), {"from": [0, 99]}), (("markers",), {"1": "Z"}), (("text",), None)):
            with self.subTest(path=path, bad=bad):
                d = json.loads(json.dumps(base))
                at = d["steps"][0][WHITE]
                for k in path[:-1]:
                    at = at[k]
                at[path[-1]] = bad
                with self.assertRaises(ValueError):
                    Replay(pack(d))


if __name__ == "__main__":
    unittest.main()
