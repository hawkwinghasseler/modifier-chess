"""Bridge between the Android touch interface and the shared game code.

The interface (assets/app.js) talks to this module only through `call`,
which takes and returns JSON. The rules, server and networking are the same
modifier_chess package the PC version uses, copied in at build time.
"""

from __future__ import annotations

import ipaddress
import json
import queue
import socket
import threading
from typing import Dict, List, Optional, Tuple

from modifier_chess import position, saves, upnp
from modifier_chess.bot import LEVELS, Bot
from modifier_chess.engine import STANDARD_POSITION, WHITE, BLACK, valid_position
from modifier_chess.net import (DEFAULT_PORT, DISCOVERY_PORT, Beacon, Discovery,
                                NetClient, beacon_payload, local_ip)
from modifier_chess.replay import Replay
from modifier_chess.server import MODIFIER_KEYS, MODIFIER_LABELS, GameServer, normalize_modifiers


class HotspotBeacon:
    """Announces the game on every local network the phone is on.

    The shared Beacon sends to 255.255.255.255, which leaves only by the
    phone's main connection. When the phone is itself the hotspot that is the
    mobile network, so this one also sends to each network's own address.
    """

    def __init__(self, name: str, port: int, networks: List[Tuple[str, str]],
                 watch: bool = False, full: bool = False) -> None:
        self.payload = beacon_payload(name, port, watch, full)
        self.networks = networks
        self._stop = threading.Event()
        if networks:
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            for ip, broadcast in self.networks:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.bind((ip, 0))
                    s.sendto(self.payload, (broadcast, DISCOVERY_PORT))
                except OSError:
                    pass
                finally:
                    s.close()
            self._stop.wait(1.0)

    def stop(self) -> None:
        self._stop.set()


class Session:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.server: Optional[GameServer] = None
        self.bot: Optional[Bot] = None
        self.beacons: list = []
        self.client: Optional[NetClient] = None
        self.mapping: Optional[upnp.PortMapping] = None
        self.discovery: Optional[Discovery] = None
        self.events: "queue.Queue[dict]" = queue.Queue()
        self.net_info = ""
        self.external = ""  # "address port n" once the router has opened a usable port
        self.last_state: Optional[dict] = None
        self.replay: Optional[Replay] = None
        self.markers: Dict[str, str] = {}
        self.attempt = 0  # changes on every host/join/leave, so late results are dropped
        self.networks: List[Tuple[str, str]] = []

    # ---------------------------------------------------------------- lobby
    def do_info(self, _msg: dict) -> dict:
        return {"keys": list(MODIFIER_KEYS), "labels": MODIFIER_LABELS, "port": DEFAULT_PORT,
                "presets": list(position.PRESETS), "standard": STANDARD_POSITION}

    def do_networks(self, msg: dict) -> dict:
        """The phone's own addresses, reported by the Android side."""
        self.networks = [(str(ip), str(bc)) for ip, bc in msg.get("list", [])]
        return {}

    def addresses(self) -> List[str]:
        """Addresses an opponent on the same network could use, best first."""
        found = [ip for ip, _ in self.networks]
        main = local_ip()
        if main != "127.0.0.1" and main not in found:
            try:
                addr = ipaddress.ip_address(main)
                # With networks reported, anything else is the mobile connection.
                if not found and addr.is_private:
                    found.append(main)
            except ValueError:
                pass
        return sorted(found, key=lambda ip: ip != main)

    def do_mods(self, msg: dict) -> dict:
        """Which modifiers stay on, and which may be ticked, for a selection."""
        chosen = {k: bool(v) for k, v in msg["mods"].items()}
        on = normalize_modifiers(chosen)
        can = {k: bool(normalize_modifiers({**on, k: True})[k]) for k in MODIFIER_KEYS}
        return {"on": on, "can": can}

    def do_position(self, msg: dict) -> dict:
        """Change a starting position in the editor, and describe the result."""
        now, op, mirror = str(msg["position"]), msg.get("op"), bool(msg.get("mirror"))
        side = BLACK if msg.get("side") == BLACK else WHITE
        if len(now) != 64:
            now = STANDARD_POSITION
        if op == "place":
            char = "." if msg["kind"] == "erase" else position.side_char(side, msg["kind"])
            now = position.place(now, int(msg["at"]), char, mirror)
        elif op == "move":
            now = position.move(now, int(msg["at"]), int(msg["to"]), mirror)
        elif op == "preset":
            now = position.use_preset(now, msg["name"], side, mirror)
        elif op == "mirror":
            now = position.mirrored(now, side)
        return {"position": now, "ok": valid_position(now), "white": position.describe(now, WHITE),
                "black": position.describe(now, BLACK), "remark": position.remark(now, msg["mods"]),
                "mirrored": position.mirrored(now, WHITE) == now}

    def do_lobby(self, _msg: dict) -> dict:
        if self.discovery is None:
            self.discovery = Discovery()
        return {"games": [list(g) for g in self.discovery.current()],
                "error": self.discovery.error, "addresses": self.addresses()}

    def stop_discovery(self) -> None:
        if self.discovery:
            self.discovery.stop()
            self.discovery = None

    # ---------------------------------------------------------- host / join
    def do_host(self, msg: dict) -> dict:
        self.do_leave({})
        name, port = str(msg.get("name") or "Player"), int(msg["port"])
        watch = bool(msg.get("spectators"))
        level = msg.get("computer") if msg.get("computer") in LEVELS else None
        private = level is not None and not watch  # nobody else can join
        try:
            server = GameServer(0 if private else port, msg["mods"], msg.get("color", "w"),
                                bind="127.0.0.1" if private else "0.0.0.0",
                                allow_spectators=watch)
            if level:
                self.bot = Bot(server.port, level)
        except OSError as e:
            return {"error": f"Could not listen on port {port}: {e.strerror or e}"}
        self.server = server
        full = level is not None
        self.beacons = [] if private else [
            Beacon(name, server.port, watch, full),
            HotspotBeacon(name, server.port, self.networks, watch, full)]
        beacons = self.beacons

        def on_full() -> None:
            for b in beacons:
                if watch:  # stay listed so people can come and watch
                    b.payload = beacon_payload(name, server.port, watch=True, full=True)
                else:
                    b.stop()

        server.on_full = on_full
        if msg.get("upnp") and not private:
            self.net_info = "Internet play: opening the port on your router..."
            threading.Thread(target=self._open_port, args=(server,), daemon=True).start()
        self._connect("127.0.0.1", server.port,
                      {"type": "hello", "name": name, "token": server.host_token})
        return {}

    def do_join(self, msg: dict) -> dict:
        self.do_leave({})
        self._connect(str(msg["ip"]), int(msg["port"]),
                      {"type": "spectate" if msg.get("watch") else "hello",
                       "name": str(msg.get("name") or "Player")})
        return {}

    def _connect(self, ip: str, port: int, hello: dict) -> None:
        self.attempt += 1
        attempt = self.attempt

        def work() -> None:
            client = NetClient()
            try:
                client.connect(ip, port)
            except (OSError, UnicodeError) as e:
                with self.lock:
                    if attempt == self.attempt:
                        self.events.put({"type": "connect_failed",
                                         "msg": f"Could not reach {ip} port {port}. "
                                                f"{getattr(e, 'strerror', None) or e}"})
                return
            with self.lock:
                if attempt != self.attempt:
                    client.close()
                    return
                self.client = client
                self.events.put({"type": "connected"})
            client.send(hello)

        threading.Thread(target=work, daemon=True).start()

    def _open_port(self, server: GameServer) -> None:
        port, mapping, external = server.port, None, ""
        try:
            mapping = upnp.open_port(port)
        except (upnp.UPnPError, OSError) as e:
            text = (f"Internet play: the port could not be opened automatically ({e}). Players "
                    f"on your network can still join. For internet play use Tailscale, or "
                    f"forward TCP port {port} on your router.")
        else:
            ext = mapping.external_ip
            if not ext:
                text = (f"Internet play: port {port} is open on your router, but it didn't "
                        f"report your public IP. Search 'what is my IP' and share that.")
            elif upnp.is_private_ip(ext):
                text = (f"Internet play: your provider blocks incoming connections (the router's "
                        f"outside address, {ext}, is private). Use Tailscale instead.")
            else:
                external = f"{ext} port {port}"
                text = f"Internet play: friends elsewhere can join at {external}."
        with self.lock:
            if server is self.server:
                self.mapping, self.net_info, self.external = mapping, text, external
                self.events.put({"type": "net_info", "text": text, "external": external})
                return
        if mapping:
            mapping.close()

    # ----------------------------------------------------------------- game
    def do_send(self, msg: dict) -> dict:
        if self.client:
            self.client.send(msg["msg"])
        return {}

    def do_markers(self, msg: dict) -> dict:
        self.markers = dict(msg["markers"])
        return {}

    def do_poll(self, _msg: dict) -> dict:
        out = []
        while True:
            try:
                out.append(self.events.get_nowait())
            except queue.Empty:
                break
        while self.client:
            try:
                m = self.client.inbox.get_nowait()
            except queue.Empty:
                break
            if m.get("type") == "state":
                self.last_state = m
                if m.get("phase") != "over":
                    self.replay = None
            elif m.get("type") == "replay":
                if (self.last_state or {}).get("phase") != "over":
                    continue  # a rematch has already begun
                # Kept here; the screen only fetches the step it is showing.
                try:
                    self.replay = Replay(m.get("data"))
                except ValueError:
                    continue
                m = {"type": "replay", **self.replay_info()}
            out.append(m)
            if m.get("type") == "disconnected":
                self.client = None
        return {"events": out}

    def replay_info(self) -> dict:
        r = self.replay
        return {"viewers": r.viewers, "names": r.names,
                "texts": {v: r.texts(v) for v in r.viewers}}

    def do_replay_step(self, msg: dict) -> dict:
        if self.replay is None:
            raise ValueError("there is no replay")
        return self.replay.state(int(msg["step"]), str(msg["viewer"]))

    # ---------------------------------------------------------------- files
    # The Android side asks where to save or open; see MainActivity.
    def do_save_ruleset(self, msg: dict) -> dict:
        return {"name": "My ruleset" + saves.EXTENSIONS[saves.RULESET],
                "text": saves.save_ruleset(msg["mods"])}

    def do_save_replay(self, msg: dict) -> dict:
        if self.replay is None:
            raise ValueError("there is no replay")
        return {"name": saves.replay_name(self.replay),
                "text": saves.save_replay(self.replay, msg.get("viewer"))}

    def opened(self, data: bytes, name: str) -> None:
        """The player picked a file in the lobby. The screen is told with the next poll."""
        if self.client:
            return
        try:
            got = saves.load(data)
        except ValueError as e:
            self.events.put({"type": "opened", "error": str(e)})
            return
        if got["kind"] == saves.REPLAY:
            self.replay = got.pop("replay")
            got.update(self.replay_info(), state=self.replay.final_state())
        self.events.put({"type": "opened", "name": name, **got})

    def do_resume(self, _msg: dict) -> dict:
        """Everything a freshly loaded screen needs to carry on a running game."""
        return {"active": self.client is not None, "hosting": self.server is not None,
                "state": self.last_state, "markers": self.markers, "net_info": self.net_info,
                "replay": self.replay_info() if self.replay else None,
                "external": self.external,
                "addresses": self.addresses()}

    def do_leave(self, _msg: dict) -> dict:
        self.attempt += 1
        self.stop_discovery()
        for b in self.beacons:
            b.stop()
        self.beacons = []
        if self.client:
            self.client.close()
            self.client = None
        if self.bot:
            self.bot.close()
            self.bot = None
        if self.server:
            # Closing a socket does not wake a blocked accept() on Linux, which
            # would keep the port taken; shutting it down first does.
            try:
                self.server.listener.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.server.stop()
            self.server = None
        if self.mapping:
            threading.Thread(target=self.mapping.close, daemon=True).start()
            self.mapping = None
        self.net_info = self.external = ""
        self.last_state, self.markers, self.replay = None, {}, None
        self.events = queue.Queue()
        return {}


SESSION = Session()


def opened(path: str, name: str) -> None:
    """Called by the Android side with its own copy of the file the player picked."""
    with open(path, "rb") as f:
        data = f.read(saves.MAX_FILE + 1)
    with SESSION.lock:
        SESSION.opened(data, name)


def call(text: str) -> str:
    msg = json.loads(text)
    handler = getattr(SESSION, "do_" + str(msg.get("cmd")), None)
    if handler is None:
        return json.dumps({"error": "Unknown command."})
    try:
        with SESSION.lock:
            return json.dumps(handler(msg))
    except (KeyError, TypeError, ValueError, OverflowError, OSError) as e:
        return json.dumps({"error": f"Something went wrong: {e}"})
