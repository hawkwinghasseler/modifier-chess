# Modifier Chess

Serverless two-player chess over LAN or direct IP, with optional rule
modifiers chosen by the host. Pure Python standard library (tkinter GUI),
no dependencies to install.

## Run

Requires Python 3.9+ with tkinter (included with the python.org Windows and
macOS installers).

    python run.py

(or `python -m modifier_chess`)

## Playing

* **Host:** pick modifiers and your colour, then press *Host game*. The app
  listens on TCP port 50777 (changeable) and advertises itself on the LAN.
* **Join:** double-click the host's game in the LAN list, or type the host's
  IP and port and press *Join*. A pasted link works too.
* **Join from a browser:** friends without the app open the link the host shares
  (*Copy link*), such as `http://192.168.1.20:50777`. See Playing in a browser below.
* **Against the computer:** choose *Computer* as the opponent and a level (Easy,
  Medium or Hard), then press *Play*. Nothing is opened to the network unless
  you also allow spectators.
* **Watch:** if the host ticked *Allow spectators*, up to four others can press
  *Watch* instead of *Join*, before or during the game. See Spectators below.
* Over the internet: with *Open the port on my router automatically (UPnP)*
  ticked (the default), the host's app asks the router to forward the port
  and shows the public IP to share. The rule is removed when you leave. If
  the router has UPnP off, or your provider uses carrier-grade NAT, the app
  says so: then use Tailscale/ZeroTier (both install it; join the host's
  100.x address) or forward TCP port 50777 manually.
* Windows will ask whether to allow Python through the firewall the first
  time you host: allow it on private networks. LAN discovery uses UDP port
  50778.

Light and dark mode: press *Dark mode* / *Light mode* at the top right of the
menu. It applies to every screen, and the app remembers your choice.

Moving: click a piece then a square, or drag it. Pawns promote to the piece
chosen in the *Promote pawns to* box.

## Playing in a browser

The host's app also serves the game as a web page, on the same port. Whoever opens
its address can join, or watch if spectators are allowed, on a computer or phone.
Every modifier works, and so do replays.

* It works wherever joining with the app would: on the same network, over the
  internet if the port is open, or through Tailscale.
* The connection isn't encrypted, just like between apps. Browsers may say "Not
  secure", and Chrome asks before opening a page like this from the internet. Choose
  *Continue to site*.
* If a browser player's connection drops, for example because their phone locked
  the screen, the game waits up to three minutes for them. The page reconnects by
  itself, also after a reload. *Leave* ends the game at once, as in the apps.
* Hosting needs the app. The [website](../site/) offers games against the computer
  without it.

## Modifiers

| Modifier | Effect |
|---|---|
| Can't see opponent's pieces | Opponent pieces all look like pawns (with a `?`). There is no check or checkmate: capturing the enemy king wins. |
| Can't see your own pieces | Your own pieces all look like pawns. There is no check or checkmate: capturing the enemy king wins. |
| Guess markers *(needs a hiding modifier)* | Drag a marker from the palette onto a hidden piece to note your guess. Markers follow the piece, are visible only to you until the replay, and right-click clears them. |
| Auto-reveal *(needs a hiding modifier)* | A hidden piece is shown as the weakest piece type (P < N < B < R < K < Q) that could have made **every** move it has made so far. `?` means still uncertain; no `?` means certain. |
| Custom starting pieces | The host chooses which pieces the game starts with and where they stand, anywhere on the board. See Custom starting pieces below. |
| Last king standing *(needs custom starting pieces)* | With several kings, only the last one can be put in check or lose the game by being captured. Without this, losing any king loses. |
| Free rearrangement | Before the match, each player moves/swaps their pieces anywhere on their own half (4 ranks), then presses Ready. The opponent's setup stays secret until both are ready. |
| Random arrangement (White / Black) | That side's pieces are shuffled over its two home ranks (or more, if it has over 16 pieces). Takes priority over the positions in Custom starting pieces, but keeps its pieces. |
| Fog of war | You only see squares next to (touching) your own pieces; enemy pieces, their moves and log entries in the fog are never sent to you. There is no check or checkmate: kings can walk into danger and capturing the enemy king wins. |
| Secret King | In the setup phase each player picks one of their own pieces as their real king (gold crown, visible only to them; there is no default, so you must pick before pressing Ready). Only that piece counts for check, checkmate and capture; the ordinary king becomes a normal capturable piece. |
| Delayed reveal | On your turn you see the board from before your opponent's last move. Once you move, their move appears. If their move blocked your queen, rook or bishop, it captures the blocking piece. A two-square pawn move stops after one square if the second is blocked (with Charge!, it captures a piece blocking the first). Any other move their move spoiled (a blocked pawn, a target that left, a piece that was just captured) is refused and you choose again, still without seeing their move. There is no check or checkmate, and nothing warns you that your king is under attack: capturing the enemy king wins. |
| Knightmare | Every piece, kings and pawns included, can also jump like a knight (pawns jumping to the last rank promote). |
| Saddles | A non-knight piece may move onto a friendly knight's square (using its own move) to ride it. The pair then moves as one piece with both move sets (brown knight badge). Riding is permanent, a rider can't take a second knight, capturing the rider captures both, a mounted pawn still promotes, and if either half is your Secret King the pair is. Mounting is visible to the opponent even with hidden pieces, since one of your pieces disappears. |
| Energetic | Any pawn may move two squares forward at any time, as long as the square it passes over is empty (en passant applies as usual). |
| Charge! | Pawns may also capture the piece straight ahead of them. A two-square move (first move, or any move with Energetic) may capture on its landing square if the square passed over is empty. Normal diagonal captures still work. |
| Skinwalker | A piece that captures becomes the type of the piece it captured, going by what that piece **started the game as**. If a pawn captures a queen it becomes a queen, but whatever then captures it becomes a pawn. A king that captures changes too, and is still the king: losing it loses the game. Every visible king wears a gold crown, and hidden ones stay hidden. A pawn capturing on its last rank becomes what it captured instead of promoting, and any piece that becomes a pawn on its last rank promotes at once. A captured promoted piece counts as a pawn. |
| Three strikes *(needs hidden pieces, fog or delayed reveal)* | The third impossible move in a turn costs you the turn. Moves that no piece could make don't count. Without this, impossible moves are refused as often as you like. |

All pieces are revealed when the game ends.

### Custom starting pieces

Ticking the modifier opens an editor (*Edit...* opens it again). Pick a piece and
click squares to place it, drag to move or swap, right-click to remove, or start
from a ready-made army. Pieces can stand anywhere on the board, and the only
limits are its 64 squares and that each side has at least one piece.

* **Mirror** gives both sides the same pieces. Untick it to design each side by
  itself. The position is shared, even with different rules for White and Black.
* **Several kings:** losing any one of them loses the game, so each can be put in
  check. With *Last king standing*, a side's kings can be captured like other
  pieces, without any check, until only one is left.
* **No king:** that side is never in check, and loses when all its pieces are
  captured.
* With *Secret King*, only the piece each player picks counts, however many
  ordinary kings there are.
* A pawn placed on its last rank can't move and doesn't promote.
* Both players can look the starting position up during the game, even when pieces
  are hidden, just as everyone knows how a standard game starts. The computer
  opponent knows it too.
* With a random arrangement the same pieces are used, but their places are random.
* With free rearrangement, players begin arranging from the custom position. They
  can only move pieces that stand on their own half.
* Castling works if the king and rook start on their usual squares.

### Different rules for White and Black

Both sides normally play by the same modifiers. Tick *Different rules for White
and Black* to give each side its own set. A side's modifiers say what that
player can see and do, and how that side's pieces move:

* **Seeing** (hidden pieces, markers, auto-reveal, fog, delayed reveal): only
  that player's view is limited.
* **Moving** (Knightmare, Saddles, Energetic, Charge!, Skinwalker): only that side's pieces.
* **Setting up** (free rearrangement, random arrangement, Secret King): only
  that side. A player with nothing to set up is ready at once.
* **Three strikes:** only that player loses turns.
* **Check:** a player with hidden pieces, fog or delayed reveal isn't told about
  check, and their king is lost by being captured. If the other player sees
  everything, ordinary check and checkmate still protect that player's king.

Both players can see both sets of rules. They belong to the colour, so a rematch,
which swaps colours, also swaps the rules.

## Spectators

* Off unless the host allows it. Spectators see everything, hidden pieces and
  secret kings included, so only allow it if you trust whoever is watching.
* The *Show the board as seen by* switch changes between the full board and
  exactly what White or Black sees, fog, hidden pieces and move log included.
  Guess markers stay private to each player until the replay.
* Both players see who is watching. Spectators can't affect the game.

## Computer opponent

* It works with every modifier and doesn't cheat: it joins like any other
  player, so the host sends it only what a person in its seat would see. It
  remembers where pieces started, draws conclusions from moves, and guesses
  the rest.
* Easy looks one move ahead and is careless, Medium looks two moves ahead, and
  Hard thinks for up to four seconds.
* It always accepts a rematch.

## Replay

When a game ends, *Watch replay* appears for everyone. Drag the slider, use the
arrow keys, or click a move in the list to go to any step, and use *As seen by*
to switch between the players, or to the spectator's view with everything visible.
Spectators get the replay too. Each step shows exactly what that player saw at
that moment: hidden pieces, fog, delayed moves, their secret king and their
guess markers. The last step is the board with everything revealed. The replay
stays available until a rematch starts or you leave the game, unless you save it.

## Saving and loading

* **Rulesets:** *Save ruleset...* on the menu keeps everything chosen under
  Modifiers in a `.mcrules` file: the modifiers, separate rules for White and
  Black, and the custom starting position. *Load ruleset...* puts them back.
* **Replays:** *Save replay...* appears when a game ends and keeps the whole
  replay, with every player's view, in a `.mcreplay` file. *Open replay...* on the
  menu shows it again, without a connection to anyone.
* Files work on both the PC and the Android version, so you can send them to
  friends. A replay includes the names both players used in that game.

### Rules notes

* The host's app is authoritative: it holds the real game state and sends
  each player only what they are allowed to see, so hidden identities can't
  be read off the network.
* With hiding on, legal-move highlights are turned off (they would leak
  information), and you aren't told about check, because that would point at
  the king. Delayed reveal has no check either, because a warning would give
  away the move you haven't seen.
* With non-standard setups: an unmoved pawn may double-step from its first
  or second rank; castling works when an unmoved king is on the e-file and an
  unmoved rook on the a/h-file of the back rank. A king may start under attack,
  and White may capture it on the first move. Random setups are only shuffled
  again if the game would be over before the first move.
* Unseen pieces don't spoil castling. A piece you couldn't see between king and
  rook is captured, and if delayed reveal hid that your rook was just captured,
  your king makes its two steps alone.
* Game ends by checkmate, king capture, losing the last piece (for a side without a king), stalemate, fifty-move rule, insufficient material
  (bare kings / single minor piece), resignation, or disconnect. *Rematch*
  swaps colours.

## Tests

    python -m unittest discover tests

## Layout

    modifier_chess/engine.py   rules, move generation, auto-reveal tracking
    modifier_chess/server.py   host-authoritative game server, per-player and spectator views
    modifier_chess/bot.py      computer opponent
    modifier_chess/position.py editing custom starting positions
    modifier_chess/replay.py   end-of-game replay format
    modifier_chess/saves.py    ruleset and replay files
    modifier_chess/net.py      JSON-over-TCP connections, LAN discovery
    modifier_chess/gui.py      tkinter lobby and board
    modifier_chess/webhost.py  serves the game to browsers
    modifier_chess/bridge.py   what the touch interface can ask of the game code
    modifier_chess/browser.py  games against the computer on the website
    modifier_chess/web/        touch interface: Android, browsers and the website
