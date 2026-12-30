"""Bridge between the Android touch interface and the shared game code.

The interface (modifier_chess/web/app.js) talks to this module only through
`call`, which takes and returns JSON. The rules, server, networking and the
interface itself are the PC version's modifier_chess package, copied in at
build time.
"""

from __future__ import annotations

import ipaddress
import queue
import socket
import threading
from typing import List, Optional, Tuple

from modifier_chess import saves, upnp
from modifier_chess.bot import LEVELS, Bot
from modifier_chess.bridge import Bridge
from modifier_chess.net import (DISCOVERY_PORT, Beacon, Discovery, NetClient, beacon_payload,
                                local_ip)
from modifier_chess.server import GameServer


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


class Session(Bridge):
    def __init__(self) -> None:
        super().__init__()
        self.bot: Optional[Bot] = None
        self.beacons: list = []
        self.mapping: Optional[upnp.PortMapping] = None
        self.discovery: Optional[Discovery] = None
        self.net_info = ""
        self.external = ""  # the link to the game, once the router has opened a usable port
        self.attempt = 0  # changes on every host/join/leave, so late results are dropped
        self.networks: List[Tuple[str, str]] = []

    # ---------------------------------------------------------------- lobby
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
                external = f"http://{ext}:{port}"
                text = (f"Internet play: friends elsewhere can join at {ext} port {port}, "
                        f"or open {external} in a browser.")
        with self.lock:
            if server is self.server:
                self.mapping, self.net_info, self.external = mapping, text, external
                self.events.put({"type": "net_info", "text": text, "external": external})
                return
        if mapping:
            mapping.close()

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
    return SESSION.call(text)
