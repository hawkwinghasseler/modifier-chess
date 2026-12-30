"""Browsers joining through the host's own page, and the website's local games."""
import base64
import http.client
import json
import os
import socket
import struct
import time
import unittest
from unittest import mock

from modifier_chess import server as server_module
from modifier_chess.browser import BrowserSession, WorkerBot
from modifier_chess.net import NetClient, read_address
from modifier_chess.server import GameServer


class Browser:
    """Just enough of a browser's WebSocket."""

    def __init__(self, port, origin=None, **hello):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        host = f"127.0.0.1:{port}"
        self.sock.sendall((f"GET /play HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nOrigin: {origin or 'http://' + host}\r\n"
                           f"Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\n"
                           "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        self.file = self.sock.makefile("rb")
        self.status = int(self.file.readline().split()[1])
        while self.file.readline().strip():
            pass
        self.code = None
        if hello:
            self.send(hello)

    def send(self, msg):
        data, mask = json.dumps(msg).encode(), os.urandom(4)
        size = bytes([0x80 | len(data)]) if len(data) < 126 else b"\xfe" + struct.pack(">H", len(data))
        self.sock.sendall(b"\x81" + size + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def next(self):
        """The next message, or None once the connection is closed."""
        while True:
            head = self.file.read(2)
            if len(head) < 2:
                return None
            n = head[1]
            if n == 126:
                n, = struct.unpack(">H", self.file.read(2))
            elif n == 127:
                n, = struct.unpack(">Q", self.file.read(8))
            data = self.file.read(n)
            if head[0] == 0x88:
                self.code, = struct.unpack(">H", data)
                return None
            if head[0] == 0x81:
                return json.loads(data)

    def until(self, pred):
        while True:
            m = self.next()
            if m is None:
                raise AssertionError("closed")
            if pred(m):
                return m

    def state(self, pred=lambda s: True):
        return self.until(lambda m: m["type"] == "state" and pred(m))

    def drop(self):
        self.file.close()
        self.sock.close()


class WebHostTests(unittest.TestCase):
    def setUp(self):
        self.server = None

    def tearDown(self):
        if self.server:
            self.server.stop()

    def host(self, mods=None, **kw):
        self.server = GameServer(0, mods or {}, "w", bind="127.0.0.1", **kw)
        self.app = NetClient()
        self.app.connect("127.0.0.1", self.server.port)
        self.addCleanup(self.app.close)
        self.app.send({"type": "hello", "name": "Host", "token": self.server.host_token})
        self.app_state(lambda s: True)
        return self.server.port

    def app_state(self, pred):
        end = time.time() + 5
        while time.time() < end:
            m = self.app.inbox.get(timeout=5)
            if m["type"] == "state" and pred(m):
                return m
        raise AssertionError("no such state")

    def get(self, path, method="GET"):
        c = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        c.request(method, path)
        r = c.getresponse()
        body = r.read().decode()
        c.close()
        return r.status, body

    def test_serves_the_page_and_nothing_else(self):
        self.host()
        status, page = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn('data-app="host"', page)
        for name in ("host.js", "remote.js", "join.js", "app.js", "pieces.js", "style.css", "icon.svg"):
            self.assertEqual(self.get("/" + name)[0], 200, name)
        for bad in ("/server.py", "/../server.py", "/web/app.js", "/%2e%2e/server.py", "/nothing"):
            self.assertEqual(self.get(bad)[0], 404, bad)
        self.assertEqual(self.get("/", "POST")[0], 405)
        self.assertNotIn(self.server.host_token, self.get("/host.js")[1])

    def test_https_attempt_is_hung_up_on(self):
        with socket.create_connection(("127.0.0.1", self.host()), timeout=5) as s:
            s.sendall(b"\x16\x03\x01\x02\x00")
            try:
                self.assertEqual(s.recv(10), b"")
            except ConnectionResetError:
                pass

    def test_other_websites_are_refused(self):
        self.assertEqual(Browser(self.host(), origin="https://example.com").status, 403)

    def test_browser_plays_the_app(self):
        b = Browser(self.host(), type="hello", name="Web")
        self.assertEqual(b.until(lambda m: m["type"] == "welcome")["color"], "b")
        b.state(lambda s: s["phase"] == "playing")
        self.app.send({"type": "move", "from": [4, 1], "to": [4, 3]})
        b.state(lambda s: s["turn"] == "b")
        b.send({"type": "move", "from": [4, 6], "to": [4, 4]})
        s = self.app_state(lambda s: s["turn"] == "w" and s["last_move"])
        self.assertEqual(s["last_move"]["to"], [4, 4])
        b.send({"type": "resign"})
        b.until(lambda m: m["type"] == "replay")

    def test_dropped_player_gets_the_seat_back(self):
        b = Browser(self.host({"hide_opponent": True, "markers": True}), type="hello", name="Web")
        secret = b.until(lambda m: m["type"] == "welcome")["resume"]
        b.state(lambda s: s["phase"] == "playing")
        b.send({"type": "markers", "markers": {"3": "Q"}})
        b.send({"type": "ready"})
        time.sleep(0.2)
        b.drop()
        self.assertEqual(self.app_state(lambda s: s["away"])["phase"], "playing")
        self.app.send({"type": "move", "from": [4, 1], "to": [4, 3]})  # play goes on meanwhile
        self.app_state(lambda s: s["turn"] == "b")
        again = Browser(self.server.port, type="hello", resume=secret)
        self.assertEqual(again.until(lambda m: m["type"] == "welcome")["color"], "b")
        self.assertEqual(again.until(lambda m: m["type"] == "markers")["markers"], {"3": "Q"})
        self.assertEqual(again.state()["turn"], "b")
        self.app_state(lambda s: not s["away"])
        # Coming back before the host noticed anything replaces the old connection.
        third = Browser(self.server.port, type="hello", resume=secret)
        third.state()
        while again.next():
            pass
        self.assertEqual(again.code, 4000)
        third.send({"type": "move", "from": [4, 6], "to": [4, 4]})
        self.assertEqual(self.app_state(lambda s: s["turn"] == "w")["phase"], "playing")

    def test_nobody_else_can_take_the_seat(self):
        b = Browser(self.host(), type="hello", name="Web")
        b.state(lambda s: s["phase"] == "playing")
        b.drop()
        self.app_state(lambda s: s["away"])
        for hello in ({"type": "hello"}, {"type": "hello", "resume": "wrong"},
                      {"type": "hello", "resume": "é"}):
            other = Browser(self.server.port, **hello)
            self.assertEqual(other.next()["type"], "error")
            self.assertIsNone(other.next())

    def test_leaving_or_staying_away_ends_the_game(self):
        b = Browser(self.host(), type="hello", name="Web")
        b.state(lambda s: s["phase"] == "playing")
        b.send({"type": "leave"})
        s = self.app_state(lambda s: s["phase"] == "over")
        self.assertEqual(s["result"], {"reason": "disconnect", "winner": "w"})
        self.server.stop()
        with mock.patch.object(server_module, "RETURN_SECONDS", 0.3):
            b = Browser(self.host(), type="hello", name="Web")
            b.state(lambda s: s["phase"] == "playing")
            b.drop()
            self.app_state(lambda s: s["away"])
            self.assertEqual(self.app_state(lambda s: s["phase"] == "over")["result"]["winner"], "w")

    def test_an_app_still_forfeits_at_once(self):
        b = Browser(self.host(), type="hello", name="Web")
        b.state(lambda s: s["phase"] == "playing")
        self.app.close()
        self.assertEqual(b.state(lambda s: s["phase"] == "over")["result"]["winner"], "b")

    def test_seat_after_a_rematch(self):
        b = Browser(self.host(), type="hello", name="Web")
        secret = b.until(lambda m: m["type"] == "welcome")["resume"]
        b.state(lambda s: s["phase"] == "playing")
        b.send({"type": "resign"})
        b.state(lambda s: s["phase"] == "over")
        b.send({"type": "rematch"})
        self.app.send({"type": "rematch"})
        w = b.until(lambda m: m["type"] == "welcome")
        self.assertEqual((w["color"], w["resume"]), ("w", secret))
        b.drop()
        self.app_state(lambda s: s["away"] == ["w"])
        again = Browser(self.server.port, type="hello", resume=secret)
        self.assertEqual(again.until(lambda m: m["type"] == "welcome")["color"], "w")

    def test_watching(self):
        port = self.host(allow_spectators=True)
        s = Browser(port, type="spectate", name="Eve").state()
        self.assertTrue(s["spectator"])


class ReadAddressTests(unittest.TestCase):
    def test_forms(self):
        for text, want in {
            "192.168.1.20": ("192.168.1.20", None),
            " 192.168.1.20:6000 ": ("192.168.1.20", 6000),
            "192.168.1.20 port 6000": ("192.168.1.20", 6000),
            "http://192.168.1.20:50777/": ("192.168.1.20", 50777),
            "http://192.168.1.20:50777/#do=join": ("192.168.1.20", 50777),
            "my-pc.local": ("my-pc.local", None),
            "[fe80::1]:50777": ("fe80::1", 50777),
            "": None, "hello there": None, "1.2.3.4:99999": None, "javascript:alert(1)": None,
        }.items():
            self.assertEqual(read_address(text), want, text)


class WebsiteTests(unittest.TestCase):
    """browser.py without a browser: the worker is just another object."""

    def play(self, mods, color="w"):
        out, bots = [], []
        session = BrowserSession(lambda level: bots.append(WorkerBot(level, out.append)),
                                 lambda text: waiting.append(text), lambda: bots.clear())
        waiting = []

        def call(cmd, **args):
            return json.loads(session.call(json.dumps({"cmd": cmd, **args})))

        def settle():
            events = []
            while waiting or out:
                while waiting:
                    bots[0].pause = 0
                    bots[0].receive(waiting.pop(0))
                bots[0].step()
                while out:
                    session.from_bot(out.pop(0))
                events += call("poll")["events"]
            return events + call("poll")["events"]

        call("host", name="Me", color=color, mods=mods, computer="easy")
        return session, call, settle

    def test_a_game(self):
        _, call, settle = self.play({})
        events = settle()
        self.assertEqual(events[0]["type"], "connected")
        self.assertEqual(events[-1]["phase"], "playing")
        call("send", msg={"type": "move", "from": [4, 1], "to": [4, 3]})
        s = [e for e in settle() if e["type"] == "state"][-1]
        self.assertEqual((s["turn"], len(s["log"])), ("w", 4))
        call("send", msg={"type": "resign"})
        self.assertEqual(settle()[-1]["type"], "replay")
        self.assertTrue(call("save_replay", viewer="w")["name"].endswith(".mcreplay"))
        call("leave")
        self.assertEqual(call("poll")["events"], [])

    def test_the_computer_gets_only_its_own_view(self):
        session, call, settle = self.play({"fog_of_war": True, "secret_king": True}, "b")
        sent = []
        tell = session.tell_bot
        session.tell_bot = lambda text: (sent.append(json.loads(text)), tell(text))
        settle()
        call("send", msg={"type": "set_royal", "id": next(
            p["id"] for p in session.last_state["pieces"] if p["color"] == "b")})
        call("send", msg={"type": "ready"})
        settle()
        states = [m for m in sent if m["type"] == "state"]
        self.assertTrue(states)
        for s in states:
            self.assertEqual(s["you"], "w")
            self.assertFalse(any(p.get("royal") for p in s["pieces"] if p["color"] == "b"))


if __name__ == "__main__":
    unittest.main()
