"""Run the phone interface in a desktop browser:  python dev/preview.py [port]

For working on the interface without a phone. It serves the shared interface
and the app's bridge, with a stand-in for the few functions Android provides.
"""
import pathlib
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

ROOT = pathlib.Path(__file__).resolve().parents[1]
WEB = ROOT.parent / "modifier-chess/modifier_chess/web"
sys.path[:0] = [str(ROOT / "app/src/main/python"), str(ROOT.parent / "modifier-chess")]
import mobile  # noqa: E402

SHIM = """<script>window.Native = {
  call(t) { const x = new XMLHttpRequest(); x.open('POST', '/call', false); x.send(t); return x.responseText; },
  setPlaying() {}, share(t) { console.log('share: ' + t); },
  saveFile(name, text) { const a = document.createElement('a'); a.download = name;
    a.href = URL.createObjectURL(new Blob([text])); a.click(); },
  openFile() { const i = document.createElement('input'); i.type = 'file';
    i.onchange = () => fetch('/open?' + encodeURIComponent(i.files[0].name), { method: 'POST', body: i.files[0] });
    i.click(); } };</script><script src="pieces.js">"""


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a):
        super().__init__(*a, directory=str(WEB))

    def log_message(self, *a):
        pass

    def reply(self, body, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            html = (WEB / "index.html").read_text("utf-8")
            html = html.split("<meta http-equiv", 1)[0] + html.split("connect-src 'self'\">", 1)[1]
            self.reply(html.replace('<script src="pieces.js">', SHIM).encode(), "text/html; charset=utf-8")
        else:
            super().do_GET()

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.startswith("/open?"):
            with mobile.SESSION.lock:
                mobile.SESSION.opened(data, unquote(self.path[6:]))
            return self.reply(b"", "text/plain")
        text = data.decode()
        self.reply(mobile.call(text).encode(), "application/json")


port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
print(f"http://127.0.0.1:{port}/")
ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
