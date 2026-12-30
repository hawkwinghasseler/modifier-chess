'use strict';
// Touch interface, for three places: the Android app, the page that a host's app
// serves to browsers, and the website. This file draws the state the host sends
// and passes taps back. What it needs from outside goes through `Native`, which is
// the Android app and mobile.py, remote.js, or site.js and browser.py.
// Names and log lines come from the other player, so they are only ever
// inserted as text, never as HTML.

const $ = id => document.getElementById(id);
const call = (cmd, args) => JSON.parse(Native.call(JSON.stringify({ ...args, cmd })));
const send = msg => call('send', { msg });

const LIGHT = '#eed8b5', DARK = '#b48963', SELECTED = '#f6f669', LAST = '#cdd26a', CHECK = '#e35b5b';
const FOG = ['#4a525d', '#5b6470'], AWAY = ['#6f6f6f', '#8d8d8d'];
const KIND_NAMES = { K: 'King', Q: 'Queen', R: 'Rook', B: 'Bishop', N: 'Knight', P: 'Pawn' };

// Lobby wording. A modifier missing here falls back to the server's own label.
const MOD_TEXT = {
  hide_opponent: ["Hide the opponent's pieces", 'Their pieces all look like pawns. No check; capture the king to win.'],
  hide_own: ['Hide your own pieces', 'Your pieces all look like pawns too. No check; capture the king to win.'],
  markers: ['Guess markers', 'Put a private marker on a hidden piece. Needs hidden pieces.'],
  auto_reveal: ['Auto-reveal', 'Hidden pieces show the weakest piece that could have made every move so far. Needs hidden pieces.'],
  custom_start: ['Custom starting pieces', 'Choose the pieces and where they start. A random arrangement shuffles these pieces instead.'],
  last_king: ['Last king standing', 'With several kings, only the last one can be put in check or lose the game. Without this, losing any king loses. Needs custom starting pieces.'],
  rearrange: ['Free rearrangement', 'Arrange your pieces anywhere on your half before the match.'],
  random_white: ["Shuffle White's pieces", "White's pieces start in random places on the first two ranks."],
  random_black: ["Shuffle Black's pieces", "Black's pieces start in random places on the first two ranks."],
  fog_of_war: ['Fog of war', 'You only see squares touching your own pieces. No check; capture the king to win.'],
  secret_king: ['Secret King', 'Each player secretly picks one of their pieces as their real king. Only losing that piece loses the game.'],
  delayed_reveal: ['Delayed reveal', "You only see your opponent's move after making your own. A queen, rook or bishop they just blocked captures the blocker. Any other move that has become impossible is refused, without showing you why. No check; capture the king to win."],
  knightmare: ['Knightmare', 'Every piece can also jump like a knight.'],
  saddles: ['Saddles', 'Any piece may move onto a friendly knight to ride it and gain its moves.'],
  energetic: ['Energetic', 'Pawns can always move two squares forward. The square they pass over must be empty.'],
  charge: ['Charge!', 'Pawns can also capture straight ahead, including at the end of a two-square move.'],
  skinwalker: ['Skinwalker', 'A piece that captures becomes whatever the captured piece started the game as. A king changes too, but is still the king and wears a gold crown.'],
  three_strikes: ['Three strikes', 'The third impossible move in a turn costs you the turn. Needs hidden pieces, fog or delayed reveal.'],
};

// Different wording when White and Black each have their own ruleset.
const UNWARNED = "This player isn't told about check, and their king can be captured.";
const SPLIT_TEXT = {
  hide_opponent: ["Hide the opponent's pieces", 'The other side\'s pieces all look like pawns. ' + UNWARNED],
  hide_own: ['Hide their own pieces', "This player's own pieces all look like pawns. " + UNWARNED],
  rearrange: ['Free rearrangement', 'This player arranges their pieces anywhere on their half before the match.'],
  random_white: ['Shuffled pieces', "This side's pieces start in random places on its first two ranks."],
  random_black: ['Shuffled pieces', "This side's pieces start in random places on its first two ranks."],
  fog_of_war: ['Fog of war', 'This player only sees squares touching their own pieces. ' + UNWARNED],
  secret_king: ['Secret King', 'This player secretly picks one of their pieces as their real king. Only losing that piece loses the game.'],
  delayed_reveal: ['Delayed reveal', "This player only sees the opponent's move after making their own. A queen, rook or bishop that was just blocked captures the blocker. Any other move that has become impossible is refused, without showing why. " + UNWARNED],
};

// Which of the three this is: 'android', 'host' or 'site'.
const APP = document.documentElement.dataset.app;

let info, state = null, color = 'w', mods = {}, connected = false, hosting = false;
let netInfo = '', external = '', addresses = [], markers = {}, armed = null, picking = false, selected = null, drag = null;
// A replay swaps `state`, `color` and `markers` for a recorded step; `live` keeps the host's latest state.
let live = null, replay = null, replaying = false, step = 0, viewer = 'w';
// Spectators: `full` is the host's message holding all three views, `viewFrom` picks one of them.
// `saved` means the replay came from a file, so there is no game behind it.
// `reconnecting` is only for browsers, which get their seat back after a drop.
let reconnecting = false, saved = false, spectating = false, full = null, viewFrom = 'all';
let opponent = APP === 'site' ? 'computer' : 'person', level = 'medium';
let hostColor = 'w', promo = 'Q', busy = false, lobbyTimer = 0;

// ------------------------------------------------------------ small helpers
// Phones with an old WebView (before version 86) lack replaceChildren.
if (!Element.prototype.replaceChildren) Element.prototype.replaceChildren = function (...nodes) {
  while (this.firstChild) this.firstChild.remove();
  this.append(...nodes);
};
function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text != null) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}
function svg(tag, attrs, parent) {
  const e = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}
const remember = (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* storage off */ } };
const recall = (k, d) => { try { return localStorage.getItem(k) || d; } catch (e) { return d; } };

let dialogDone = null;
function ask(text, yes, no = 'Cancel') {
  if (dialogDone) dialogDone(false);
  $('dialog-text').textContent = text;
  $('dialog-yes').textContent = yes;
  $('dialog-no').textContent = no;
  $('dialog-no').hidden = no === null;
  $('dialog').hidden = false;
  return new Promise(res => {
    dialogDone = ok => { dialogDone = null; $('dialog').hidden = true; res(ok); };
  });
}
$('dialog-yes').onclick = () => dialogDone && dialogDone(true);
$('dialog-no').onclick = () => dialogDone && dialogDone(false);
const tell = text => ask(text, 'OK', null);

function segments(id, get, set) {
  const paint = () => { for (const b of $(id).children) b.classList.toggle('on', b.dataset.v === get()); };
  for (const b of $(id).children) b.onclick = () => { set(b.dataset.v); paint(); };
  paint();
  return paint;
}

// -------------------------------------------------------------------- lobby
function showTab(which) {
  $('join').hidden = which !== 'join';
  $('host').hidden = which !== 'host';
  $('tab-join').classList.toggle('on', which === 'join');
  $('tab-host').classList.toggle('on', which === 'host');
}

function modText(k, split) {
  const t = (split && SPLIT_TEXT[k]) || MOD_TEXT[k];
  return t || [info.labels[k] || k, ''];
}

// One ruleset per colour. While both sides play by the same rules, only
// White's is shown and it counts for both.
const rulesets = { w: {}, b: {} };
let split = false;

function modBox(c, k) {
  const box = el('input');
  box.type = 'checkbox';
  box.dataset.c = c;
  box.dataset.k = k;
  box.onchange = () => {
    // There is one starting position, so it is on or off for both sides.
    for (const s of k === 'custom_start' ? ['w', 'b'] : [c]) rulesets[s][k] = box.checked;
    refreshMods();
  };
  return box;
}

function buildMods() {
  const rows = info.keys.filter(k => !(split && k === 'random_black')).map(k => {
    const text = el('span'), [name, about] = modText(k, split);
    text.append(el('b', name));
    if (about) text.append(el('small', about));
    if (!split) {
      const row = el('label', null, 'check');
      row.append(modBox('w', k), text);
      return row;
    }
    const row = el('div', null, 'duo');
    if (k === 'custom_start') {
      const cell = el('label', null, 'both');
      cell.append(modBox('w', k));
      row.append(cell);
    } else for (const c of ['w', 'b']) {
      const cell = el('label'), box = modBox(c, c === 'b' && k === 'random_white' ? 'random_black' : k);
      box.setAttribute('aria-label', `${name}, ${sideName(c)}`);
      cell.append(box);
      row.append(cell);
    }
    row.append(text);
    return row;
  });
  if (split) {
    const head = el('div', null, 'sides');
    head.append(el('span', 'White'), el('span', 'Black'));
    rows.unshift(head);
  }
  $('mods').replaceChildren(...rows);
  refreshMods();
}

const chosenMods = () => ({ ...(split ? rulesets : rulesets.w), position });

// Custom starting pieces. The position is the text described in engine.py:
// 64 characters from a1 to h8, small letters for Black, "." for an empty square.
let position = null, startSide = 'w', startKind = null, mirror = true;

const askPosition = args => call('position', { position, side: startSide, mirror, mods: chosenMods(), ...args });
function editPosition(args) {
  position = askPosition(args).position;
  remember('position', position);
  drawStartEditor();
}

// The board as seen by `view`. `held` is a piece being dragged: { from, x, y }.
const startCorner = (i, view) => [100 * (view === 'w' ? i % 8 : 7 - i % 8), 100 * (view === 'w' ? 7 - (i >> 3) : i >> 3)];
function drawPosition(board, start, view, held) {
  board.replaceChildren();
  const draw = (ch, x, y, scale) => drawPiece(board, { color: ch === ch.toUpperCase() ? 'w' : 'b', kind: ch.toUpperCase() }, x, y, scale);
  for (let i = 0; i < 64; i++) {
    const [x, y] = startCorner(i, view);
    svg('rect', { x, y, width: 100, height: 100, fill: (i % 8 + (i >> 3)) % 2 ? LIGHT : DARK }, board);
  }
  [...start].forEach((ch, i) => { if (ch !== '.' && !(held && held.from === i)) draw(ch, ...startCorner(i, view)); });
  if (held) draw(start[held.from], held.x - 65, held.y - 110, 1.3);
}

function drawStartEditor() {
  let box = $('start-editor');
  if (!rulesets.w.custom_start) { if (box) box.remove(); return; }
  if (!box) {
    box = el('div');
    box.id = 'start-editor';
    $('mods').querySelector('input[data-k=custom_start]').closest('.check, .duo').after(box);
  }
  const now = askPosition({});
  const board = svg('svg', { viewBox: '0 0 800 800', class: 'smallboard' });
  drawPosition(board, position, 'w');
  startTouch(board);
  const pick = el('div', null, 'segments');
  for (const c of ['w', 'b']) {
    const b = el('button', sideName(c), startSide === c ? 'on' : '');
    b.onclick = () => { startSide = c; drawStartEditor(); };
    pick.append(b);
  }
  const both = el('label', null, 'check'), tick = el('input'), text = el('span');
  tick.type = 'checkbox';
  tick.id = 'start-mirror';
  tick.checked = mirror;
  tick.onchange = () => { mirror = tick.checked; if (mirror) editPosition({ op: 'mirror' }); else drawStartEditor(); };
  text.append(el('b', 'Mirror'), el('small', 'Both sides get the same pieces.'));
  both.append(tick, text);
  const kinds = el('div');
  kinds.id = 'start-kinds';
  for (const k of ['Q', 'R', 'B', 'N', 'K', 'P', 'erase']) {
    const b = el('button', k === 'erase' ? 'Clear' : null, (k === 'erase' ? 'erase' : '') + (k === startKind ? ' on' : ''));
    b.setAttribute('aria-label', k === 'erase' ? 'Clear a square' : 'Place a ' + KIND_NAMES[k].toLowerCase());
    if (k !== 'erase') svg('path', { d: PIECES.filled[k], fill: '#fff' }, svg('svg', { viewBox: '8 12 84 78' }, b));
    b.onclick = () => { startKind = startKind === k ? null : k; drawStartEditor(); };
    kinds.append(b);
  }
  const hint = el('p', !startKind ? 'Pick a piece, then tap squares to place it. Drag pieces to move them.'
    : startKind === 'erase' ? 'Tap a piece to remove it.'
    : `Tap a square to place a ${startSide === 'w' ? 'white' : 'black'} ${KIND_NAMES[startKind].toLowerCase()}.`);
  const presets = el('div');
  presets.id = 'start-presets';
  for (const name of info.presets) {
    const b = el('button', name);
    b.onclick = () => editPosition({ op: 'preset', name });
    presets.append(b);
  }
  box.replaceChildren(board, pick, kinds, hint, presets, both, el('p', `White: ${now.white}.`), el('p', `Black: ${now.black}.`));
  if (now.remark) box.append(el('p', now.remark, 'remark'));
}

function startTouch(board) {
  let held = null;
  const at = e => {
    const r = board.getBoundingClientRect();
    return [(e.clientX - r.left) / r.width * 800, (e.clientY - r.top) / r.height * 800];
  };
  const index = ([x, y]) => x < 0 || y < 0 || x >= 800 || y >= 800 ? -1 : (7 - Math.floor(y / 100)) * 8 + Math.floor(x / 100);
  board.onpointerdown = e => {
    if (held) return;
    const p = at(e);
    held = { id: e.pointerId, from: index(p), start: p, moving: false };
    board.setPointerCapture(e.pointerId);
  };
  board.onpointermove = e => {
    if (!held || held.id !== e.pointerId || held.from < 0 || position[held.from] === '.') return;
    [held.x, held.y] = at(e);
    if (Math.hypot(held.x - held.start[0], held.y - held.start[1]) > 25) held.moving = true;
    if (held.moving) drawPosition(board, position, 'w', held);
  };
  board.onpointerup = e => {
    if (!held || held.id !== e.pointerId) return;
    const h = held, to = index(at(e));
    held = null;
    if (h.moving) {
      if (to >= 0 && to !== h.from) editPosition({ op: 'move', at: h.from, to });
      else drawPosition(board, position, 'w');
    } else if (h.from >= 0 && to === h.from && startKind) editPosition({ op: 'place', at: to, kind: startKind });
  };
  board.onpointercancel = () => { held = null; drawPosition(board, position, 'w'); };
}

function refreshMods() {
  const r = {};
  for (const c of ['w', 'b']) {
    r[c] = call('mods', { mods: rulesets[c] });
    rulesets[c] = r[c].on;
  }
  for (const b of $('mods').querySelectorAll('input[data-k]')) {
    const { c, k } = b.dataset;
    b.checked = r[c].on[k];
    b.disabled = !r[c].can[k];
    b.parentNode.classList.toggle('off', b.disabled);
  }
  drawStartEditor();
}

function setSplit(on) {
  if (on === split) return;
  split = on;
  if (split) rulesets.b = { ...rulesets.w };  // start from what both sides had
  else rulesets.w.random_black = rulesets.b.random_black;  // keep each side's own shuffle
  buildMods();
}

let shownGames = null;
function refreshLobby() {
  Native.networks && call('networks', { list: JSON.parse(Native.networks()) });
  const r = call('lobby');
  addresses = r.addresses;
  const key = JSON.stringify([r.games, r.error, busy]);
  if (key === shownGames) return;
  shownGames = key;
  if (!r.games.length) {
    $('games').replaceChildren(el('p', r.error || 'Searching. Both devices need to be on the same Wi-Fi.'));
    return;
  }
  $('games').replaceChildren(...r.games.map(([ip, port, name, canPlay, canWatch]) => {
    const row = el('div', null, 'game'), b = el('button', name);
    b.append(el('small', `${ip} port ${port}` + (canPlay ? '' : '. Full, watch only.')));
    b.onclick = () => join(ip, port, !canPlay);
    row.append(b);
    if (canPlay && canWatch) {
      const w = el('button', 'Watch');
      w.onclick = () => join(ip, port, true);
      row.append(w);
    }
    for (const x of row.children) x.disabled = busy;
    return row;
  }));
}

function setBusy(on) {
  busy = on;
  $('load-replay').disabled = $('load-ruleset').disabled = on;
  $('do-join').disabled = $('do-watch').disabled = $('do-host').disabled = on;
  $('do-join').textContent = on ? 'Connecting…' : 'Join';
}

function showLobby() {
  clearInterval(lobbyTimer);
  Native.setPlaying(false);
  state = live = replay = null; replaying = false; connected = hosting = false; netInfo = external = ''; markers = {}; armed = selected = drag = null; picking = false; mods = {};
  spectating = saved = reconnecting = false; full = null; viewFrom = 'all';
  $('game').hidden = true;
  $('lobby').hidden = false;
  shownGames = null;
  setBusy(false);
  refreshLobby();
  lobbyTimer = setInterval(refreshLobby, 1000);
}

function readPort(id) {
  const p = Number($(id).value);
  if (Number.isInteger(p) && p > 0 && p < 65536) return p;
  tell('The port must be a number between 1 and 65535.');
  return null;
}
const playerName = () => $('name').value.trim() || 'Player';

function join(ip, port, watch) {
  clearInterval(lobbyTimer);
  setBusy(true);
  spectating = watch;
  call('join', { ip, port, watch, name: playerName() });
}
function joinByAddress(watch) {
  if (APP === 'host') return void join('', 0, watch);
  const text = $('ip').value.trim();
  if (!text) return void tell(APP === 'site' ? "Enter the link or IP address the host shared."
    : "Enter the host's IP address, or tap a game in the list.");
  const at = readAddress(text);
  if (!at) return void tell(BAD_ADDRESS);
  if (APP === 'site') {
    remember('ip', text);
    return void location.assign(hostPage(at, watch, playerName()));
  }
  const { ip } = at, port = at.port || readPort('join-port');
  if (port === null) return;
  remember('ip', text);
  join(ip, port, watch);
}
$('do-join').onclick = () => joinByAddress(false);
$('do-watch').onclick = () => joinByAddress(true);
// Against the computer nobody connects from outside, unless spectators may.
const playsAlone = () => opponent === 'computer' && !$('spectators').checked;
function refreshOpponent() {
  $('level-row').hidden = opponent !== 'computer';
  $('connection').hidden = playsAlone();
  $('do-host').textContent = opponent === 'computer' ? 'Play' : 'Host game';
}
$('spectators').onchange = refreshOpponent;
function positionOk() {
  const ok = !rulesets.w.custom_start || askPosition({}).ok;
  if (!ok) tell('Each side needs at least one piece in the starting position.');
  return ok;
}
$('do-host').onclick = () => {
  if (!positionOk()) return;
  const alone = playsAlone(), port = alone ? 0 : readPort('host-port');
  if (port === null) return;
  const r = call('host', { name: playerName(), port, color: hostColor, mods: chosenMods(),
    upnp: $('upnp').checked, spectators: $('spectators').checked,
    computer: opponent === 'computer' ? level : null });
  if (r.error) return void tell(r.error);
  clearInterval(lobbyTimer);
  hosting = true;
  setBusy(true);
};

// -------------------------------------------------------------------- files
// Android asks where to save or what to open. An opened file comes back as an event.
const saveFile = r => r.error ? void tell(r.error) : Native.saveFile ? Native.saveFile(r.name, r.text) : download(r.name, r.text);
function download(name, text) {
  const a = el('a');
  a.download = name;
  a.href = URL.createObjectURL(new Blob([text], { type: 'application/octet-stream' }));
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 60000);
}
$('save-ruleset').onclick = () => {
  if (positionOk()) saveFile(call('save_ruleset', { mods: chosenMods() }));
};
$('save-replay').onclick = () => saveFile(call('save_replay', { viewer: saved ? viewer : live.you }));
$('load-ruleset').onclick = $('load-replay').onclick = () => Native.openFile();

function opened(m) {
  if ($('lobby').hidden || busy) return;  // a game began in the meantime
  if (m.error) return void tell(m.error);
  if (m.kind === 'ruleset') {
    split = m.split;
    for (const c of ['w', 'b']) rulesets[c] = m.rules[c];
    if (m.position) {
      position = m.position;
      remember('position', position);
      mirror = askPosition({}).mirrored;
    }
    paintSplit();
    buildMods();
    showTab('host');
    $('ruleset-note').textContent = `Loaded: ${m.name}`;
    $('ruleset-note').hidden = false;
    if (m.unknown.length)
      tell("This version of the app doesn't have these modifiers, so they were left out: " + m.unknown.join(', '));
    return;
  }
  saved = spectating = true;
  replay = m;
  live = full = m.state;
  mods = live.modifiers;
  $('error').textContent = '';
  viewFrom = m.viewer;  // where the replay starts from
  openReplay();
  showGame();
}

// -------------------------------------------------------------- game events
// Spectators: put the whole truth, or exactly what one player sees, on screen.
function applyView() {
  state = viewFrom === 'all' ? full : full.views[viewFrom];
  color = viewFrom === 'all' ? 'w' : viewFrom;
  mods = state.modifiers;
}

function showGame() {
  clearInterval(lobbyTimer);
  setBusy(false);
  $('lobby').hidden = true;
  $('game').hidden = false;
  window.scrollTo(0, 0);
  Native.setPlaying(!saved);
  paintView();
  render();
}

function handle(m) {
  if (m.type === 'connect_failed') {
    call('leave');
    showLobby();
    tell(m.msg);
  } else if (m.type === 'opened') {
    opened(m);
  } else if (m.type === 'connected') {
    connected = true;
    reconnecting = false;
    $('error').textContent = '';
    showGame();
  } else if (m.type === 'welcome') {
    color = m.color || 'w';
    mods = m.modifiers;
  } else if (m.type === 'state' && m.spectator) {
    if (live && live.phase === 'over' && m.phase !== 'over') { closeReplay(); replay = null; }
    live = full = m;
    $('error').textContent = '';
    if (replaying) return void drawPanel();  // e.g. another spectator came or went
    applyView();
    render();
  } else if (m.type === 'state') {
    if (live && live.phase === 'over' && m.phase !== 'over') {
      replaying = false;
      replay = null;
      setMarkers({});
    }
    live = m;
    if (replaying) return void drawPanel();  // e.g. the opponent asked for a rematch
    state = m;
    color = m.you;
    mods = m.modifiers;
    $('error').textContent = '';
    if (m.phase !== 'setup') {
      picking = false;
      const live = new Set(m.pieces.map(p => String(p.id)));
      if (Object.keys(markers).some(id => !live.has(id)))
        setMarkers(Object.fromEntries(Object.entries(markers).filter(([id]) => live.has(id))));
    }
    if (selected && !myPieceAt(selected)) selected = null;
    render();
  } else if (m.type === 'replay') {
    replay = m;
    render();
  } else if (m.type === 'markers') {  // our own, after coming back
    markers = m.markers;
    render();
  } else if (m.type === 'reconnecting') {
    connected = false;
    reconnecting = true;
    drag = selected = null;
    render();
  } else if (m.type === 'net_info') {
    netInfo = m.text;
    external = m.external;
    render();
  } else if (m.type === 'error') {
    $('error').textContent = m.msg || 'Error';
  } else if (m.type === 'disconnected') {
    connected = reconnecting = false;
    const why = $('error').textContent;
    if (!state) {
      call('leave');
      showLobby();
      tell(why || 'The host closed the connection.');
      return;
    }
    $('error').textContent = 'Disconnected.';
    render();
  }
}

function poll() {
  try {
    for (const m of call('poll').events) handle(m);
  } finally {
    setTimeout(poll, 60);
  }
}

// ----------------------------------------------------------------- the board
const same = (a, b) => a && b && a[0] === b[0] && a[1] === b[1];
const has = (list, sq) => list.some(s => same(s, sq));
const pieceAt = sq => state && state.pieces.find(p => same(p.sq, sq));
const myPieceAt = sq => { const p = pieceAt(sq); return p && p.color === color ? p : null; };
const toScreen = ([f, r]) => color === 'w' ? [f * 100, (7 - r) * 100] : [(7 - f) * 100, r * 100];

function boardPoint(e) {
  const b = $('board').getBoundingClientRect();
  return [(e.clientX - b.left) / b.width * 800, (e.clientY - b.top) / b.height * 800];
}
function squareAt([x, y]) {
  if (x < 0 || y < 0 || x >= 800 || y >= 800) return null;
  const c = Math.floor(x / 100), r = Math.floor(y / 100);
  return color === 'w' ? [c, 7 - r] : [7 - c, r];
}

function drawPiece(parent, p, x, y, scale = 1) {
  const g = svg('g', { transform: `translate(${x} ${y}) scale(${scale})` }, parent);
  let kind = p.kind, badge = false;
  if (!kind) { kind = p.hint || 'P'; badge = !(p.hint && p.certain); }
  if (p.color === 'w') {
    svg('path', { d: PIECES.filled[kind], fill: '#fbfbfb' }, g);
    svg('path', { d: PIECES.hollow[kind], fill: '#111' }, g);
  } else {
    svg('path', { d: PIECES.filled[kind], fill: '#151515' }, g);
  }
  if (badge) {
    svg('circle', { cx: 83, cy: 17, r: 14, fill: p.hint && p.hint !== 'P' ? '#7a2bb8' : '#555', stroke: '#fff', 'stroke-width': 2 }, g);
    svg('text', { x: 83, y: 24, 'text-anchor': 'middle', 'font-size': 20, 'font-weight': 700, fill: '#fff' }, g).textContent = '?';
  }
  if (markers[p.id] && !p.kind) {
    svg('circle', { cx: 20, cy: 80, r: 19, fill: '#2f6fd6', stroke: '#fff', 'stroke-width': 2 }, g);
    svg('path', { d: PIECES.filled[markers[p.id]], fill: '#fff', transform: 'translate(3 62) scale(.34)' }, g);
  }
  if (p.mounted) {
    svg('circle', { cx: 80, cy: 80, r: 19, fill: '#8a4b14', stroke: '#fff', 'stroke-width': 2 }, g);
    svg('path', { d: PIECES.filled.N, fill: '#fff', transform: 'translate(63 62) scale(.34)' }, g);
  }
  if (p.royal) svg('path', { d: 'M4 34 L4 8 L15 20 L23 4 L31 20 L42 8 L42 34 Z', fill: '#ffc927', stroke: '#5a3d00', 'stroke-width': 3, 'stroke-linejoin': 'round' }, g);
  return g;
}

function drawBoard() {
  const board = $('board'), s = state;
  board.replaceChildren();
  const targets = s && selected && s.legal ? s.legal.filter(([f]) => same(f, selected)).map(([, t]) => t) : [];
  const last = s && s.last_move ? Object.values(s.last_move) : [];
  // Older hosts don't say which king is under attack.
  const attacked = s ? s.pieces.filter(p => p.checked) : [];
  const kings = attacked.length ? attacked : s && s.in_check ? s.pieces.filter(p => p.color === (s.you || s.turn) && ('royal' in p ? p.royal : p.kind === 'K')) : [];
  for (let f = 0; f < 8; f++) for (let r = 0; r < 8; r++) {
    const sq = [f, r], light = (f + r) % 2, [x, y] = toScreen(sq);
    let fill = light ? LIGHT : DARK;
    if (has(last, sq)) fill = LAST;
    if (s && s.phase === 'setup' && s.you && (color === 'w' ? r > 3 : r < 4)) fill = AWAY[light];
    if (s && s.fog && !has(s.fog, sq)) fill = FOG[light];
    if (same(selected, sq)) fill = SELECTED;
    if (kings.some(k => same(k.sq, sq))) fill = CHECK;
    svg('rect', { x, y, width: 100, height: 100, fill }, board);
    const ink = { 'font-size': 17, 'font-weight': 600, fill: '#000', opacity: .55 };
    if (x === 0) svg('text', { ...ink, x: 4, y: y + 18 }, board).textContent = r + 1;
    if (y === 700) svg('text', { ...ink, x: x + 95, y: 795, 'text-anchor': 'end' }, board).textContent = 'abcdefgh'[f];
  }
  if (!s) return;
  for (const p of s.pieces) if (!(drag && drag.moving && drag.piece === p.id)) drawPiece(board, p, ...toScreen(p.sq));
  for (const t of targets) {
    const [x, y] = toScreen(t);
    if (pieceAt(t)) svg('circle', { cx: x + 50, cy: y + 50, r: 45, fill: 'none', stroke: '#3a6b35', 'stroke-width': 7 }, board);
    else svg('circle', { cx: x + 50, cy: y + 50, r: 14, fill: '#3a6b35' }, board);
  }
  if (drag && drag.moving && drag.piece) {
    const p = s.pieces.find(q => q.id === drag.piece);
    const over = squareAt(drag.at);
    if (over) { const [x, y] = toScreen(over); svg('rect', { x: x + 3, y: y + 3, width: 94, height: 94, fill: 'none', stroke: '#fff', 'stroke-width': 6 }, board); }
    if (p) drawPiece(board, p, drag.at[0] - 80, drag.at[1] - 150, 1.6);  // lifted clear of the finger
  }
}

// ---------------------------------------------------------------- the panel
const RESULTS = {
  checkmate: 'Checkmate.', stalemate: 'Draw by stalemate.', fifty_move: 'Draw by the fifty-move rule.',
  insufficient: 'Draw by insufficient material.', disconnect: 'Your opponent disconnected.',
  king_captured: 'The king was captured.', wiped_out: 'All pieces captured.',
};
function resultText() {
  const r = state.result || {}, won = r.winner === color;
  let text = RESULTS[r.reason] || 'Game over.';
  if (r.reason === 'resignation') text = won ? 'Your opponent resigned.' : 'You resigned.';
  return text + (r.winner ? (won ? ' You win!' : ' You lose.') : '');
}

// Does this side have something to do before the match?
const hasSetup = () => !!(mods.rearrange || mods.secret_king);

const playerLabel = c => {
  const side = c === 'w' ? 'White' : 'Black', name = state.names[c];
  return name && name !== side ? `${name} (${side})` : side;
};

function spectatorText() {
  const s = state;
  if (s.phase === 'over') {
    const r = s.result || {}, loser = r.winner === 'w' ? 'b' : 'w';
    let text = RESULTS[r.reason] || 'Game over.';
    if (r.reason === 'resignation') text = playerLabel(loser) + ' resigned.';
    if (r.reason === 'disconnect') text = playerLabel(loser) + ' disconnected.';
    return text + (r.winner ? ` ${playerLabel(r.winner)} wins!` : '');
  }
  if (reconnecting) return 'The connection was lost. Reconnecting…';
  if (!connected) return 'The connection to the host was lost.';
  if (s.phase === 'waiting') return 'Waiting for both players to join.';
  if (s.phase === 'setup')
    return `Setup: waiting for ${['w', 'b'].filter(c => !s.ready[c]).map(playerLabel).join(' and ')}.`;
  return `${playerLabel(s.turn)} to move.`
    + (s.delayed ? " They can't see their opponent's last move yet." : '')
    + (s.in_check ? ` ${playerLabel(s.you || s.turn)} is in check!` : '');
}

function statusText() {
  const s = state;
  if (!s) return 'Connecting…' + (spectating ? ' If nothing happens, the host may need the newer version of the app.' : '');
  if (replaying) return replayText();
  if (spectating) return spectatorText();
  if (s.phase === 'over') return resultText();
  if (reconnecting) return 'The connection was lost. Reconnecting…';
  if (!connected) return 'The connection to the host was lost.';
  if (s.phase === 'waiting') return APP === 'site' ? 'The computer is setting up…' : 'Waiting for an opponent to join.';
  if ((s.away || []).some(c => c !== color)) return 'Your opponent lost the connection. The game is waiting for them to come back.';
  if (s.phase === 'setup') {
    if (!hasSetup()) return 'You have nothing to set up. Waiting for your opponent.';
    if (s.ready[color]) return 'You are ready. Waiting for your opponent.';
    if (pickingKing()) return 'Tap the piece that will secretly be your king. It gets a gold crown only you can see.'
      + (mods.rearrange ? '' : ' Then press Ready.');
    return 'Tap or drag your pieces to move or swap them on your half, '
      + (mods.secret_king ? 'pick your secret king, ' : '') + 'then press Ready.';
  }
  const n = s.tries_left;  // only sent with Three strikes
  const tries = n != null && n < 3 ? ` ${n} impossible ${n === 1 ? 'try' : 'tries'} left before you lose your turn.` : '';
  if (s.delayed) return "Your move. Your opponent's last move is not shown yet." + tries + (mods.saddles ? ' To mount a knight, drag a piece onto it.' : '');
  let text = (s.turn === color ? 'Your move.' : "Opponent's move.") + (s.in_check ? ' You are in check!' : '') + tries;
  // Without move highlights a tap on your own knight can only mean "select it".
  if (mods.saddles && s.turn === color && !s.legal.length) text += ' To mount a knight, drag a piece onto it.';
  return text;
}

function drawPlayer(id, c) {
  const e = $(id), s = state, turn = s && s.phase === 'playing' && s.turn === c;
  const name = (s && s.names[c]) || (id === 'opp' || spectating ? 'Waiting…' : 'You');
  e.className = 'player' + (c === 'b' ? ' black' : '') + (turn ? ' turn' : '');
  e.replaceChildren(el('span', name));
  if (turn) e.append(el('span', spectating || replaying ? 'To move' : id === 'me' ? 'Your move' : 'Thinking', 'tag'));
  else if (s && !replaying && s.phase === 'setup' && s.ready[c]) e.append(el('span', 'Ready', 'tag'));
}

function inviteLines() {
  const port = live.port;
  return addresses.length ? addresses.map(a => `${a} port ${port}`).join(' or ') : `port ${port}`;
}
// Opens the game in a browser. The apps' join box takes these too.
const browserHint = () => addresses.length ? `Without the app, they can open ${inviteLinks()} in a browser. ` : '';
const inviteLinks = () => addresses.map(a => `http://${a}:${live.port}`).join(' or ');

function drawTray() {
  const on = !!mods.markers && !spectating && !replaying && state && state.phase !== 'over' && state.phase !== 'waiting';
  $('tray').hidden = $('tray-hint').hidden = !on;
  if (!on) { armed = null; return; }
  if (!$('tray').children.length) {
    for (const k of ['Q', 'R', 'B', 'N', 'K', 'P', 'erase']) {
      const b = el('button', k === 'erase' ? 'Clear' : null, k === 'erase' ? 'erase' : '');
      b.dataset.k = k;
      b.setAttribute('aria-label', k === 'erase' ? 'Clear a marker' : KIND_NAMES[k] + ' marker');
      if (k !== 'erase') svg('path', { d: PIECES.filled[k], fill: '#fff' }, svg('svg', { viewBox: '8 12 84 78' }, b));
      b.onpointerdown = e => trayDown(e, k);
      $('tray').append(b);
    }
  }
  for (const b of $('tray').children) b.classList.toggle('on', b.dataset.k === armed);
  $('tray-hint').textContent = armed === 'erase' ? 'Tap a piece to clear its marker.'
    : armed ? `Tap a hidden piece to mark it as a ${KIND_NAMES[armed].toLowerCase()}.`
    : 'Tap or drag a marker onto a hidden piece. Only you can see markers until the replay.';
}

// Who is watching, and for the host how others can come and watch.
function drawAudience() {
  const s = live, names = (s && s.spectators) || [];
  $('audience').hidden = !(s && s.allow_spectators);
  $('audience-title').textContent = names.length ? `Watching: ${names.length}` : 'Nobody is watching';
  $('audience-names').textContent = names.join(', ');
  $('audience-names').hidden = !names.length;
  $('audience-invite').hidden = !hosting || !s || s.phase === 'waiting';
  if (!$('audience-invite').hidden)
    $('audience-text').textContent = `To watch on your network, pick this game from the list or watch ${inviteLines()}. ${browserHint()}${netInfo}`;
}

function drawPanel() {
  const s = live, phase = s && s.phase, playing = connected && !spectating;
  $('watching').hidden = !spectating || replaying || !s;
  $('promo-row').hidden = spectating || phase === 'over';
  drawAudience();
  drawPlayer('opp', color === 'w' ? 'b' : 'w');
  drawPlayer('me', color);
  $('status').textContent = statusText();
  drawTray();
  $('invite').hidden = phase !== 'waiting' || !hosting;
  if (!$('invite').hidden)
    $('invite-text').textContent = `On your network, they can pick your game from the list or join ${inviteLines()}. ${browserHint()}${netInfo}`;
  $('ready').hidden = !(playing && phase === 'setup' && hasSetup());
  if (phase === 'setup') $('ready').textContent = s.ready[s.you] ? 'Not ready' : 'Ready';
  $('pick').hidden = !(playing && phase === 'setup' && mods.secret_king && mods.rearrange && !s.ready[s.you]);
  $('pick').textContent = picking ? 'Back to arranging' : 'Pick secret king';
  $('resign').hidden = !(playing && (phase === 'setup' || phase === 'playing'));
  const gone = s && s.result && s.result.reason === 'disconnect';
  $('rematch').hidden = !(playing && phase === 'over' && !gone);
  const asked = !!(s && s.rematch && s.rematch[s.you]);
  $('rematch').disabled = asked;
  $('rematch').textContent = asked ? 'Rematch asked' : 'Rematch';
  $('save-replay').hidden = !(replay && phase === 'over');
  $('open-replay').hidden = saved || $('save-replay').hidden;
  $('buttons').classList.toggle('over', phase === 'over');
  $('leave').textContent = saved ? 'Back to menu' : 'Leave';
  $('open-replay').textContent = replaying ? 'Close replay' : 'Watch replay';
  $('replay').hidden = !replaying;
  if (replaying) {
    $('scrub').max = replay.texts[viewer].length - 1;
    $('scrub').value = step;
  }
  drawRules();
  $('log').classList.toggle('jump', replaying);
  if (replaying) $('log').replaceChildren(...replay.texts[viewer].map((t, i) => {
    const li = el('li', t, i === step ? 'on' : '');
    li.onclick = () => showStep(i);
    return li;
  }));
  else $('log').replaceChildren(...(s ? s.log.slice().reverse().map(t => el('li', t)) : []));
}

function drawRules() {
  // A host with an older app sends only one ruleset, for both sides.
  const rules = (live && live.rulesets) || { w: mods, b: mods };
  const differ = info.keys.some(k => !!rules.w[k] !== !!rules.b[k]);
  const you = live && live.you, order = you === 'b' ? ['b', 'w'] : ['w', 'b'];
  const list = (r, c) => {
    const picture = () => {
      const d = el('div'), start = (live && live.position) || info.standard;
      const said = call('position', { position: start, mods: rules }), board = svg('svg', { viewBox: '0 0 800 800', class: 'smallboard' });
      drawPosition(board, start, color);
      d.append(board, el('div', `White: ${said.white}. Black: ${said.black}.`));
      return d;
    };
    const on = info.keys.filter(k => r[k] && !(differ && k === (c === 'w' ? 'random_black' : 'random_white')));
    return on.length ? on.map(k => {
      const [name, about] = modText(k, differ);
      const d = el('div', about ? `${name}. ${about}` : name + '.');
      if (k === 'custom_start' && c !== order[1]) d.append(picture());  // once is enough
      return d;
    }) : [el('div', differ ? 'Standard chess.' : 'None. Standard chess.')];
  };
  $('active-mods').replaceChildren(...(!differ ? list(rules.w) : order.flatMap(c => [
    el('h3', !you ? `${sideName(c)}'s rules` : c === you ? `Your rules (${sideName(c)})` : `Opponent's rules (${sideName(c)})`),
    ...list(rules[c], c)])));
}

function render() { drawBoard(); drawPanel(); }

// ------------------------------------------------------------------- replay
const sideName = c => c === 'w' ? 'White' : 'Black';
const viewerName = v => v === 'all' ? 'Spectator' : replay.names[v] || sideName(v);

function showStep(to) {
  step = Math.max(0, Math.min(replay.texts[viewer].length - 1, to));
  state = call('replay_step', { step, viewer });
  color = state.you || 'w';
  markers = state.markers;
  render();
}
function openReplay() {
  replaying = true;
  drag = selected = armed = null;
  viewer = live.you || viewFrom;
  $('viewer').replaceChildren(...replay.viewers.map(v => {
    const b = el('button', viewerName(v));
    b.dataset.v = v;
    return b;
  }));
  segments('viewer', () => viewer, v => { viewer = v; showStep(step); });
  showStep(0);
}
function closeReplay() {
  if (!replaying) return;
  replaying = false;
  markers = {};
  if (spectating) applyView();
  else { state = live; color = live.you; }
  render();
}
$('open-replay').onclick = () => replaying ? closeReplay() : openReplay();
$('scrub').oninput = () => showStep(Number($('scrub').value));
$('step-first').onclick = () => showStep(0);
$('step-back').onclick = () => showStep(step - 1);
$('step-next').onclick = () => showStep(step + 1);
$('step-last').onclick = () => showStep(Infinity);

function replayText() {
  const asking = ['w', 'b'].filter(c => c !== live.you && live.rematch[c]).map(c => ` ${live.names[c]} wants a rematch.`);
  return `Step ${step + 1} of ${replay.texts[viewer].length}: ${state.text}` + (state.in_check ? ' In check!' : '')
    + (state.phase === 'over' ? ' All pieces are revealed.' : '')
    + asking.join('');
}

// -------------------------------------------------------------- interaction
// The host keeps them secret until the replay.
function setMarkers(m) { markers = m; call('markers', { markers }); send({ type: 'markers', markers }); }

function mark(sq, kind) {
  const p = sq && pieceAt(sq);
  if (!p || p.kind) return false;
  const next = { ...markers };
  if (kind === 'erase') delete next[p.id]; else next[p.id] = kind;
  setMarkers(next);
  return true;
}

// During setup, does a tap choose the secret king rather than move a piece?
const pickingKing = () => state && state.phase === 'setup' && mods.secret_king && (picking || !mods.rearrange);

const isLegal = (from, to) => state.legal.some(([f, t]) => same(f, from) && same(t, to));

function canSelect(sq) {
  if (!state || replaying || spectating || !connected || !myPieceAt(sq)) return false;
  if (state.phase === 'setup') return !state.ready[color];
  return state.phase === 'playing' && state.turn === color;
}

function tryMove(from, to) {
  selected = null;
  if (state.phase === 'setup') {
    send({ type: 'setup_move', from, to });
  } else if (state.phase === 'playing' && state.turn === color) {
    if (state.legal.length && !isLegal(from, to))
      $('error').textContent = 'Illegal move.';
    else {
      $('error').textContent = '';
      send({ type: 'move', from, to, promo });
    }
  }
}

$('board').onpointerdown = e => {
  if (!state || replaying || spectating || drag) return;
  const at = boardPoint(e), sq = squareAt(at);
  if (!sq) return;
  if (armed) {
    if (mark(sq, armed)) armed = null;
    return render();
  }
  if (pickingKing()) {
    const p = myPieceAt(sq);
    if (p && connected && !state.ready[color]) { send({ type: 'set_royal', id: p.id }); picking = false; }
    return render();
  }
  if (selected && !same(selected, sq) && (!canSelect(sq) || state.phase === 'setup' || isLegal(selected, sq))) {
    tryMove(selected, sq);
    return render();
  }
  if (!canSelect(sq)) { selected = null; return render(); }
  drag = { id: e.pointerId, from: sq, start: at, at, piece: myPieceAt(sq).id, moving: false, again: same(selected, sq) };
  selected = sq;
  $('board').setPointerCapture(e.pointerId);
  render();
};
$('board').onpointermove = e => {
  if (!drag || drag.id !== e.pointerId || !drag.piece) return;
  drag.at = boardPoint(e);
  if (!drag.moving && Math.hypot(drag.at[0] - drag.start[0], drag.at[1] - drag.start[1]) > 25) drag.moving = true;
  if (drag.moving) drawBoard();
};
$('board').onpointerup = e => {
  if (!drag || drag.id !== e.pointerId) return;
  const d = drag, sq = squareAt(boardPoint(e));
  drag = null;
  if (d.moving) {
    if (sq && !same(sq, d.from) && myPieceAt(d.from)) tryMove(d.from, sq);
  } else if (d.again) selected = null;  // second tap on the same piece lets go of it
  render();
};
$('board').onpointercancel = () => { drag = null; render(); };

function trayDown(e, kind) {
  e.preventDefault();
  const button = e.currentTarget, x0 = e.clientX, y0 = e.clientY;
  let ghost = null;
  button.setPointerCapture(e.pointerId);
  button.onpointermove = m => {
    if (kind === 'erase' || (!ghost && Math.hypot(m.clientX - x0, m.clientY - y0) < 10)) return;
    if (!ghost) {
      ghost = svg('svg', { viewBox: '0 0 100 100', width: 64, height: 64, style: 'position:fixed;pointer-events:none;z-index:5' }, document.body);
      svg('circle', { cx: 50, cy: 50, r: 48, fill: '#2f6fd6', stroke: '#fff', 'stroke-width': 3 }, ghost);
      svg('path', { d: PIECES.filled[kind], fill: '#fff', transform: 'translate(15 13) scale(.7)' }, ghost);
    }
    ghost.style.left = m.clientX - 32 + 'px';
    ghost.style.top = m.clientY - 32 + 'px';
  };
  const done = drop => m => {
    button.onpointermove = button.onpointerup = button.onpointercancel = null;
    if (ghost) {
      ghost.remove();
      if (drop) mark(squareAt(boardPoint(m)), kind);
      armed = null;
    } else if (drop) armed = armed === kind ? null : kind;
    selected = null;
    render();
  };
  button.onpointerup = done(true);
  button.onpointercancel = done(false);
}

$('ready').onclick = () => { selected = null; send({ type: 'ready', ready: !state.ready[color] }); };
$('pick').onclick = () => { picking = !picking; selected = null; render(); };
$('rematch').onclick = () => send({ type: 'rematch' });
$('resign').onclick = async () => { if (await ask('Resign this game?', 'Resign')) send({ type: 'resign' }); };
$('leave').onclick = leave;
$('share').onclick = $('audience-share').onclick = () => Native.share(`${live.phase === 'waiting' ? 'Join' : 'Watch'} my Modifier Chess game in a browser or the app.`
  + (addresses.length ? ` On the same Wi-Fi: ${inviteLinks()}` : ` On the same Wi-Fi: ${inviteLines()}`) + (external ? `\nFrom anywhere else: ${external}` : ''));

async function leave() {
  const running = connected && !spectating && live && (live.phase === 'setup' || live.phase === 'playing');
  if (running && !await ask('Leave the game? This forfeits it.', 'Leave')) return;
  call('leave');
  showLobby();
}

// Called by the Android back button. Returns true when the app should close.
window.onBack = () => {
  if (dialogDone) { dialogDone(false); return false; }
  if (replaying && !saved) { closeReplay(); return false; }
  if (!$('game').hidden) { leave(); return false; }
  if (busy) { call('leave'); showLobby(); return false; }
  return true;
};

// The button shows the mode it switches to: a sun in dark mode, a moon in light mode.
const labelTheme = () => $('theme').setAttribute('aria-label', Theme.dark ? 'Switch to light mode' : 'Switch to dark mode');
const themeIcon = svg('svg', { viewBox: '0 0 24 24', 'aria-hidden': 'true' }, $('theme'));
svg('path', { class: 'sun', d: 'M8 12a4 4 0 1 0 8 0a4 4 0 1 0-8 0M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4' }, themeIcon);
svg('path', { class: 'moon', d: 'M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z' }, themeIcon);
$('theme').onclick = () => {
  Theme.set(!Theme.dark);
  remember('theme', Theme.dark ? 'dark' : 'light');
  labelTheme();
};
labelTheme();

// -------------------------------------------------------------------- start
info = call('info');
if (APP === 'host') {
  $('host-title').textContent = info.host ? `${info.host}'s game` : 'Modifier Chess';
  $('host-note').textContent = !info.full ? 'Enter your name and join.' + (info.watch ? ' You can also just watch.' : '')
    : info.watch ? 'This game already has two players, but you can watch.' : 'This game already has two players.';
  $('do-watch').hidden = !info.watch;
}
$('ip').onkeydown = e => { if (e.key === 'Enter') joinByAddress(false); };
$('name').value = recall('name', 'Player');
$('name').oninput = () => remember('name', $('name').value);
$('ip').value = recall('ip', '');
$('join-port').value = $('host-port').value = info.port;
$('tab-join').onclick = () => showTab('join');
$('tab-host').onclick = () => showTab('host');
segments('opponent', () => opponent, v => { opponent = v; refreshOpponent(); });
segments('level', () => level, v => { level = v; });
segments('color', () => hostColor, v => { hostColor = v; });
const paintSplit = segments('split', () => split ? 'split' : 'same', v => setSplit(v === 'split'));
const paintView = segments('view', () => viewFrom, v => { viewFrom = v; applyView(); render(); });
segments('promo', () => promo, v => { promo = v; });
position = recall('position', '');
if (!/^[PNBRQKpnbrqk.]{64}$/.test(position)) position = info.standard;
mirror = askPosition({}).mirrored;
showTab(APP === 'site' ? 'host' : 'join');
refreshOpponent();
buildMods();
const old = call('resume');
if (old.active) {
  connected = true;
  hosting = old.hosting;
  netInfo = old.net_info;
  external = old.external;
  markers = old.markers;
  addresses = old.addresses;
  replay = old.replay;
  if (old.state && old.state.spectator) { spectating = true; full = live = old.state; applyView(); }
  else if (old.state) { state = live = old.state; color = state.you; mods = state.modifiers; }
  showGame();
} else showLobby();
// Coming from the website's join box, or back after the page was reloaded.
const auto = Native.auto && Native.auto();
if (auto) join('', 0, auto === 'watch');
poll();
