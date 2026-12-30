# The website

A static page for GitHub Pages where anyone can play the computer, or join a
game hosted by the PC or Android app. There is no server behind it.

* **Against the computer:** the game's own Python code runs in the browser with
  [Pyodide](https://pyodide.org), so the rules are the same files the apps use.
  The first visit downloads about 7 MB. The computer opponent runs in a web worker.
* **Joining a game:** the join box takes the host's link or IP address and sends
  the browser to the page that the host's app serves (`webhost.py`). A secure
  website can't connect to a plain address by itself, so the game continues there.

The screens are the shared ones in `../modifier-chess/modifier_chess/web`.

    site.js       loads Python, then the shared interface
    worker.js     the computer opponent
    build.py      puts everything together in dist/

## Try it

    npm ci --prefix site
    python site/build.py
    python -m http.server -d site/dist 8080

## Publishing

`.github/workflows/site.yml` tests and builds every pull request, and publishes
`main` once GitHub Pages is turned on (Settings > Pages > Source: GitHub Actions).
A new modifier needs nothing extra here.
