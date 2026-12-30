# Modifier Chess for Android

The phone version of Modifier Chess. It plays against other phones and
against the PC version, with the same modifiers.

The rules, host and networking are the PC version's own Python files, copied
from `../modifier-chess/modifier_chess` at build time. Only the touch
interface is separate.

    app/src/main/assets/        the touch interface (HTML, CSS, JavaScript)
    app/src/main/python/mobile.py   connects the interface to the shared code
    app/src/main/java/          the Android window and keep-alive service
    dev/preview.py              runs the interface in a desktop browser

## Build

Needs JDK 17 or later, the Android SDK (platform 35) and Python 3.13. Keep
this folder next to `modifier-chess`, then:

    MODIFIER_CHESS_SIGNING_DIR=/path/to/signing-key gradle assembleRelease

The result is `app/build/outputs/apk/release/app-release.apk`. Raise
`versionCode` in `app/build.gradle` for each build you hand out.

`MODIFIER_CHESS_SIGNING_DIR` is the folder with the signing key (`release.jks`
and `signing.properties`), which is kept outside this project. Android only
installs an update over the old app if both were signed with the same key, so
back it up and keep it private. Without the variable, the build is unsigned.

## Requirements

Android 7.0 or later on a 64-bit phone.

New modifiers appear on the host screen by themselves, using the names in
`server.py`. Add a description to `MOD_TEXT` in `app.js` (and to `SPLIT_TEXT` if it reads
differently when White and Black have their own rules), and drawing code
there if the modifier needs a new badge or control.

*Save* and *Load* buttons use Android's own file picker, so files can go to the
phone or to a cloud folder. The files are the PC version's (see `saves.py`) and
open on either.

The sun / moon button in the lobby switches between light and dark mode. Both sets of
colours are variables at the top of `style.css`, so use those for new parts of
the interface; `MainActivity.applyTheme` colours the system bars to match.

The piece outlines come from the DejaVu Sans font (free licence).
