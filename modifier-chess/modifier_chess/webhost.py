"""Lets browsers join a game: the host's app serves the page itself.

A browser that opens http://<host>:<port>/ gets the touch interface from web/,
and then plays over a WebSocket on the same port, using the same messages as
the apps. Only the files listed here are ever served, and only for reading.
"""

from __future__ import annotations

import base64
import hashlib
import json
import pkgutil
import queue
import socket
import struct
import threading
from typing import Callable, Optional, Tuple

HTTP_STARTS = (b"G", b"H", b"P", b"O", b"D")  # GET, HEAD, POST, PUT, OPTIONS, DELETE
TLS_START = b"\x16"

MAX_HEAD = 16_384
MAX_MESSAGE = 1_000_000
MAX_WAITING = 400  # messages to a browser that has stopped reading
KEEP_ALIVE = 25  # seconds; some routers forget connections that stay silent

TYPES = {"html": "text/html", "js": "text/javascript", "css": "text/css", "svg": "image/svg+xml"}
FILES = ("style.css", "theme.js", "pieces.js", "join.js", "app.js", "remote.js", "icon.svg")
SCRIPTS = '<script src="join.js"></script>'
POLICY = ("default-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self' ws:; "
          "img-src 'self' data:; frame-ancestors 'none'")


def _file(name: str) -> bytes:
    return pkgutil.get_data(__package__, "web/" + name) or b""


def _page() -> bytes:
    html = _file("index.html").decode()
    start = html.index("<meta http-equiv")  # the app's own policy; ours is in a header
    html = html[:start] + html[html.index("\n", start) + 1:]
    html = html.replace('data-app="android"', 'data-app="host"')
    return html.replace(SCRIPTS, SCRIPTS + '\n<script src="host.js"></script>'
                                           '\n<script src="remote.js"></script>').encode()


def _host_info(server) -> bytes:
    """What the page has to know before it connects. Nothing secret: anyone
    who can reach the port can read it."""
    from . import position
    from .bridge import game_info
    from .engine import BLACK, STANDARD_POSITION, WHITE
    with server.lock:
        info = {**game_info(), "app": "host", "host": server.names[server.host_color],
                "watch": server.allow_spectators, "full": all(server.players.values())
                or server.phase != "waiting"}
        start = server.position or STANDARD_POSITION
    info["described"] = {p: {"white": position.describe(p, WHITE),
                             "black": position.describe(p, BLACK)}
                         for p in {start, STANDARD_POSITION}}
    return f"window.HOST = {json.dumps(info)};\n".encode()


def _read_head(sock: socket.socket) -> Tuple[str, str, dict, bytes]:
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk or len(buf) > MAX_HEAD:
            raise ValueError("bad request")
        buf += chunk
    head, rest = buf.split(b"\r\n\r\n", 1)
    lines = head.decode("latin-1").split("\r\n")
    method, target, _ = lines[0].split(" ", 2)
    headers = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:])}
    return method, target.split("?", 1)[0], headers, rest


def _reply(sock: socket.socket, status: str, body: bytes, kind: str, head_only: bool) -> None:
    head = (f"HTTP/1.1 {status}\r\nContent-Type: {kind}; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
            f"Content-Security-Policy: {POLICY}\r\nX-Content-Type-Options: nosniff\r\n"
            "Referrer-Policy: no-referrer\r\nConnection: close\r\n\r\n")
    sock.sendall(head.encode() + (b"" if head_only else body))


def answer(sock: socket.socket, server) -> None:
    """Handle one connection from a browser, in a thread of its own."""
    try:
        sock.settimeout(15)
        method, path, headers, rest = _read_head(sock)
        if path == "/play" and headers.get("upgrade", "").lower() == "websocket":
            if _upgrade(sock, headers):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                server.attach(lambda got, gone: WebConnection(sock, got, gone, rest),
                              web=True).start()
                return
        elif method not in ("GET", "HEAD"):
            _reply(sock, "405 Method Not Allowed", b"", "text/plain", False)
        else:
            name = path.lstrip("/") or "index.html"
            if name == "index.html":
                body: Optional[bytes] = _page()
            elif name == "host.js":
                body = _host_info(server)
            else:
                body = _file(name) if name in FILES else None
            if body is None:
                _reply(sock, "404 Not Found", b"Not found", "text/plain", method == "HEAD")
            else:
                _reply(sock, "200 OK", body, TYPES[name.rsplit(".", 1)[-1]], method == "HEAD")
        sock.shutdown(socket.SHUT_WR)
    except (OSError, ValueError):
        pass
    sock.close()


def _upgrade(sock: socket.socket, headers: dict) -> bool:
    key = headers.get("sec-websocket-key", "")
    # Another website mustn't be able to take a seat behind a visitor's back.
    if not key or headers.get("origin") != "http://" + headers.get("host", ""):
        _reply(sock, "403 Forbidden", b"", "text/plain", False)
        return False
    digest = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
    sock.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                  "Connection: Upgrade\r\nSec-WebSocket-Accept: "
                  f"{base64.b64encode(digest).decode()}\r\n\r\n").encode())
    return True


TEXT, BINARY, CLOSE, PING, PONG = 1, 2, 8, 9, 10
GOODBYE = 4000  # close code: we mean it, so the page shouldn't reconnect


def _frame(kind: int, data: bytes) -> bytes:
    n = len(data)
    if n < 126:
        size = bytes([n])
    elif n < 65536:
        size = b"\x7e" + struct.pack(">H", n)
    else:
        size = b"\x7f" + struct.pack(">Q", n)
    return bytes([0x80 | kind]) + size + data


class WebConnection:
    """A browser's WebSocket, used just like net.Connection. It sends from its
    own thread, because a phone that has put the page to sleep stops reading,
    and that must not hold up the game."""

    def __init__(self, sock: socket.socket, on_message: Callable[[dict], None],
                 on_close: Callable[[], None], received: bytes = b"") -> None:
        self.sock = sock
        self.sock.settimeout(KEEP_ALIVE)
        self.on_message = on_message
        self.on_close = on_close
        self._buf = received
        self._out: "queue.Queue[Optional[bytes]]" = queue.Queue()
        self._closed = False

    def start(self) -> None:
        for loop in (self._read_loop, self._send_loop):
            threading.Thread(target=loop, daemon=True).start()

    def send(self, msg: dict) -> None:
        if self._out.qsize() > MAX_WAITING:
            self._drop()
        elif not self._closed:
            self._out.put(_frame(TEXT, json.dumps(msg).encode()))

    def close(self) -> None:
        """Say goodbye, after everything that is still on its way."""
        if not self._closed:
            self._closed = True
            self._out.put(_frame(CLOSE, struct.pack(">H", GOODBYE)))
            self._out.put(None)

    def _drop(self) -> None:
        self._closed = True
        self._out.put(None)
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _send_loop(self) -> None:
        try:
            while True:
                data = self._out.get()
                if data is None:
                    break
                self.sock.sendall(data)
        except OSError:  # includes a send that got nowhere for KEEP_ALIVE seconds
            pass
        self._drop()

    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                self._out.put(_frame(PING, b""))
                continue
            if not chunk:
                raise OSError("closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _read_loop(self) -> None:
        message = b""
        try:
            while True:
                first, second = self._read(2)
                kind, n = first & 15, second & 127
                if n == 126:
                    n, = struct.unpack(">H", self._read(2))
                elif n == 127:
                    n, = struct.unpack(">Q", self._read(8))
                if not second & 128 or n + len(message) > MAX_MESSAGE:
                    break  # browsers always mask what they send
                mask = self._read(4)
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(self._read(n)))
                if kind == CLOSE:
                    break
                if kind == PING:
                    self._out.put(_frame(PONG, data))
                if kind > BINARY:
                    continue
                message += data
                if first & 128:
                    whole, message = message, b""
                    try:
                        msg = json.loads(whole)
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(msg, dict):
                        self.on_message(msg)
        except OSError:
            pass
        finally:
            self._drop()
            self.on_close()
            self.sock.close()
