"""Build the website into site/dist:  npm ci --prefix site && python site/build.py

To try it:  python -m http.server -d site/dist 8080
"""
import hashlib
import io
import json
import pathlib
import shutil
import zipfile

SITE = pathlib.Path(__file__).resolve().parent
GAME = SITE.parent / "modifier-chess" / "modifier_chess"
PYODIDE = SITE / "node_modules" / "pyodide"
OUT = SITE / "dist"

# On the PC only, or for hosting.
LEFT_OUT = {"gui.py", "theme.py", "__main__.py", "upnp.py"}
SHARED = ("style.css", "theme.js", "pieces.js", "join.js", "app.js", "icon.svg")
RUNTIME = ("pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip",
           "pyodide-lock.json")
SCRIPTS = '<script src="join.js"></script>\n<script src="app.js"></script>'
# Pyodide compiles WebAssembly, and nothing here comes from another website.
POLICY = ("default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
          "script-src 'self' 'wasm-unsafe-eval'")


def game_zip() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(GAME.glob("*.py")):
            if f.name not in LEFT_OUT:
                # A fixed date, so that the same code gives the same file.
                z.writestr(zipfile.ZipInfo(f"modifier_chess/{f.name}"), f.read_bytes(),
                           zipfile.ZIP_DEFLATED)
    return out.getvalue()


def replace(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise SystemExit(f"index.html should contain this once: {old}")
    return text.replace(old, new)


def main() -> None:
    shutil.rmtree(OUT, ignore_errors=True)
    release = json.loads((PYODIDE / "package.json").read_text())["version"]
    python = f"pyodide-{release}"
    (OUT / python).mkdir(parents=True)
    for name in RUNTIME:
        shutil.copyfile(PYODIDE / name, OUT / python / name)

    files = {name: (GAME / "web" / name).read_bytes() for name in SHARED}
    files["game.zip"] = game_zip()
    for name in ("site.js", "worker.js"):
        files[name] = (SITE / name).read_bytes()
    # In every address, so that a browser never mixes files of two versions.
    version = hashlib.sha256(b"".join(files.values()) + python.encode()).hexdigest()[:10]
    files["config.js"] = ("window.SITE = " + json.dumps(
        {"version": version, "python": f"./{python}"}) + ";\n").encode()

    html = (GAME / "web" / "index.html").read_text("utf-8")
    html = replace(html, 'data-app="android"', 'data-app="site"')
    start = html.index('content="default-src')
    html = html[:start] + f'content="{POLICY}"' + html[html.index('">', start) + 1:]
    html = replace(html, "<title>", '<meta name="description" content="Chess with rules you can '
                                    'change. Play the computer, or join a friend\'s game.">\n<title>')
    html = replace(html, SCRIPTS, "\n".join(
        f'<script src="{s}"></script>' for s in ("join.js", "config.js", "site.js")))
    for name in files:
        html = html.replace(f'="{name}"', f'="{name}?{version}"')
    files["index.html"] = html.encode()
    for name, data in files.items():
        (OUT / name).write_bytes(data)
    print(f"Built version {version} in {OUT}")


if __name__ == "__main__":
    main()
