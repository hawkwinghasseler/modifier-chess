"""Games against the computer on the website, where there is no host's app.

This runs inside the browser (Python compiled to WebAssembly, see site/). There
are no sockets or threads there, so the player and the computer opponent are
handed to GameServer directly. The computer runs in a web worker, a separate
copy of Python, so its thinking doesn't freeze the page. As everywhere else, it
only gets the messages the server has for its seat.
"""

from __future__ import annotations

import json
import queue
from typing import Callable

from .bot import LEVELS, Bot
from .bridge import Bridge
from .server import GameServer


class _Seat:
    """The server's end of a connection that is only a function call."""

    def __init__(self, deliver: Callable[[dict], None]) -> None:
        self.deliver = deliver

    def send(self, msg: dict) -> None:
        self.deliver(json.loads(json.dumps(msg)))  # a copy, as over a network

    def close(self) -> None:
        pass


class _Player:
    """The player's end, in the shape of net.NetClient."""

    def __init__(self, server: GameServer) -> None:
        self.inbox: "queue.Queue[dict]" = queue.Queue()

        def make(got, _gone) -> _Seat:
            self.send = got
            return _Seat(self.inbox.put)

        server.attach(make)

    def close(self) -> None:
        pass


class BrowserSession(Bridge):
    """`start_bot(level)`, `tell_bot(json)` and `stop_bot()` belong to the page,
    which passes what the computer answers to `from_bot`."""

    def __init__(self, start_bot, tell_bot, stop_bot) -> None:
        super().__init__()
        self.start_bot, self.tell_bot, self.stop_bot = start_bot, tell_bot, stop_bot
        self._bot_says = None

    def do_info(self, msg: dict) -> dict:
        return {**super().do_info(msg), "app": "site"}

    def do_lobby(self, _msg: dict) -> dict:
        return {"games": [], "error": "", "addresses": []}

    def do_resume(self, _msg: dict) -> dict:
        return {"active": False}

    def do_host(self, msg: dict) -> dict:
        self.do_leave({})
        level = msg.get("computer") if msg.get("computer") in LEVELS else "medium"
        self.server = server = GameServer(None, msg["mods"], msg.get("color", "w"))

        def make(got, _gone) -> _Seat:
            self._bot_says = got
            return _Seat(lambda m: self.tell_bot(json.dumps(m)))

        server.attach(make)
        self.client = _Player(server)
        self.events.put({"type": "connected"})
        self.client.send({"type": "hello", "name": str(msg.get("name") or "Player"),
                          "token": server.host_token})
        self.start_bot(level)
        return {}

    def from_bot(self, text: str) -> None:
        if self._bot_says:
            self._bot_says(json.loads(text))

    def do_leave(self, _msg: dict) -> dict:
        if self.server:
            self.stop_bot()
        self.server = self.client = self._bot_says = None
        self.last_state, self.markers, self.replay = None, {}, None
        self.events = queue.Queue()
        return {}

    def open_file(self, data: bytes, name: str) -> None:
        self.opened(bytes(data), name)


class WorkerBot(Bot):
    """The computer opponent inside its web worker, without a thread: the page
    calls `receive` for each message and then `step`."""

    def __init__(self, level: str, post: Callable[[str], None]) -> None:
        self.inbox: "queue.Queue[dict]" = queue.Queue()
        self.post = post
        self.begin(self, level)

    def send(self, msg: dict) -> None:
        self.post(json.dumps(msg))

    def receive(self, text: str) -> None:
        self.inbox.put(json.loads(text))

    def step(self) -> None:
        if not self.inbox.empty():
            self.catch_up(self.inbox.get())
