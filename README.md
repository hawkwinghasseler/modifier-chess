# Modifier Chess

Serverless two-player chess over LAN or direct IP, with optional rule
modifiers chosen by the host. It also has a computer opponent, spectators
and replays. The PC and Android versions can play each other.

![A game in progress on PC](screenshots/2-standard-game.png)

## What's here

| Folder | Contents |
|---|---|
| [`modifier-chess/`](modifier-chess/) | The PC app, in Python with no dependencies. Its [README](modifier-chess/README.md) covers how to play and every modifier. |
| [`modifier-chess-android/`](modifier-chess-android/) | The Android app. Its [README](modifier-chess-android/README.md) covers how to build it. |
| [`screenshots/`](screenshots/) | Pictures of both versions. |

Keep the two app folders side by side: the Android build copies the rules and
networking code from the PC app.

## Run on PC

Requires Python 3.9+ with tkinter.

    cd modifier-chess
    python run.py

## Run the tests

    cd modifier-chess
    python -m unittest discover tests

## Android signing key

The key that signs the Android app is stored separately, outside this project.
The [Android README](modifier-chess-android/README.md) explains how the build
finds it.
