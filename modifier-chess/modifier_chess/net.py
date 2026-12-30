"""Networking helpers: newline-delimited JSON over TCP, and LAN discovery
over UDP broadcast. No central server is involved anywhere."""

from __future__ import annotations

import json
import queue
import re
import socket
import threading
import time
from typing import Callable, Dict, Optional, Tuple

DEFAULT_PORT = 50777
DISCOVERY_PORT = 50778
APP_TAG = "modifier-chess/1"


class Connection:
    """A JSON-lines socket wrapper with a background reader thread."""

    def __init__(self, sock: socket.socket, on_message: Callable[[dict], None],
                 on_close: Callable[[], None]) -> None:
        self.sock = sock
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.on_message = on_message
        self.on_close = on_close
        self._send_lock = threading.Lock()
        self._closed = False
        self._thread = threading.Thread(target=self._read_loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def send(self, msg: dict) -> None:
        data = (json.dumps(msg) + "\n").encode()
        with self._send_lock:
            try:
                self.sock.sendall(data)
            except OSError:
                self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

    def _read_loop(self) -> None:
        buf = b""
        try:
            while True:
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > 4_000_000:
                    break  # refuse absurd messages
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.strip():
                        try:
                            msg = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(msg, dict):
                            self.on_message(msg)
        except OSError:
            pass
        finally:
            self._closed = True
            self.on_close()


class NetClient:
    """Client side connection. Incoming messages go onto a queue that the
    GUI polls, so no GUI calls ever happen off the main thread."""

    def __init__(self) -> None:
        self.inbox: "queue.Queue[dict]" = queue.Queue()
        self.conn: Optional[Connection] = None

    def connect(self, host: str, port: int, timeout: float = 8.0) -> None:
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.settimeout(None)
        self.conn = Connection(sock, self.inbox.put,
                               lambda: self.inbox.put({"type": "disconnected"}))
        self.conn.start()

    def send(self, msg: dict) -> None:
        if self.conn:
            self.conn.send(msg)

    def close(self) -> None:
        if self.conn:
            self.conn.close()


def read_address(text: str) -> Optional[Tuple[str, Optional[int]]]:
    """What someone typed or pasted to join: "192.168.1.20", with ":50777" or
    " port 50777", or the link for browsers. Like readAddress in web/join.js."""
    m = re.fullmatch(r"(?:https?://)?(?:\[([0-9a-f:.]+)\]|([^\s:/?#@\[\]]+))"
                     r"(?:(?::| +port +)(\d{1,5}))?(?:[/?#]\S*)?", text.strip(), re.I)
    if not m or (m[3] and not 0 < int(m[3]) < 65536):
        return None
    return m[1] or m[2], int(m[3]) if m[3] else None


def local_ip() -> str:
    """Best guess at this machine's LAN address (no packets are sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def beacon_payload(name: str, port: int, watch: bool = False, full: bool = False) -> bytes:
    """What a host announces. `watch`: spectators allowed; `full`: both seats taken."""
    return json.dumps({"app": APP_TAG, "name": name, "port": port,
                       "watch": watch, "full": full}).encode()


class Beacon:
    """Host side: broadcast 'there is a game here' once a second on the LAN.
    Assign to `payload` to change what is announced."""

    def __init__(self, name: str, port: int, watch: bool = False, full: bool = False) -> None:
        self.payload = beacon_payload(name, port, watch, full)
        self._stop = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            while not self._stop.is_set():
                for addr in ("255.255.255.255", "<broadcast>"):
                    try:
                        s.sendto(self.payload, (addr, DISCOVERY_PORT))
                        break
                    except OSError:
                        continue
                self._stop.wait(1.0)
        finally:
            s.close()

    def stop(self) -> None:
        self._stop.set()


class Discovery:
    """Joiner side: listen for beacons and keep a list of recent games."""

    def __init__(self) -> None:
        self.games: Dict[Tuple[str, int], Tuple[str, bool, bool, float]] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.error: Optional[str] = None
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            s.bind(("", DISCOVERY_PORT))
        except OSError as e:
            self.error = f"LAN discovery unavailable: {e}"
            s.close()
            return
        s.settimeout(0.5)
        try:
            while not self._stop.is_set():
                try:
                    data, (ip, _) = s.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:
                    continue
                try:
                    info = json.loads(data)
                    if info.get("app") != APP_TAG:
                        continue
                    port = int(info["port"])
                    name = str(info.get("name", "?"))[:40]
                except (ValueError, KeyError, TypeError):
                    continue
                with self._lock:
                    self.games[(ip, port)] = (name, not info.get("full"),
                                              bool(info.get("watch")), time.time())
        finally:
            s.close()

    def current(self):
        """Recent games as (ip, port, name, can_play, can_watch)."""
        now = time.time()
        with self._lock:
            return sorted((ip, port, name, play, watch)
                          for (ip, port), (name, play, watch, t) in self.games.items()
                          if now - t < 4)

    def stop(self) -> None:
        self._stop.set()
