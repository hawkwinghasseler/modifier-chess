'use strict';
// Connects app.js to the host's app when a browser opens the host's address.
// The rules stay with the host; this only passes messages, and unpacks the
// replay, which replay.py describes. host.js, made by webhost.py, sets HOST.
(() => {
  const RETRY_FOR = 200000;  // a little longer than the host keeps the seat
  let ws = null, events = [], wanted = null, welcomed = false, lostAt = 0, wait = 0, timer = 0, hiddenAt = 0;
  let phase = '', replay = null;

  // The seat survives a reload of the page, but not closing the tab.
  const stored = (k, v) => {
    try {
      if (v === undefined) return sessionStorage.getItem(k);
      if (v === null) sessionStorage.removeItem(k); else sessionStorage.setItem(k, v);
    } catch (e) { /* storage off */ }
    return null;
  };
  let seat = stored('seat');
  const forget = () => { seat = null; stored('seat', null); stored('watching', null); };

  function open() {
    clearTimeout(timer);
    const old = ws, s = ws = new WebSocket(`ws://${location.host}/play`);
    if (old) old.onopen = old.onmessage = old.onclose = null;
    s.onopen = () => {
      if (old) old.close();
      s.send(JSON.stringify(wanted.watch ? { type: 'spectate', name: wanted.name }
        : { type: 'hello', name: wanted.name, resume: seat || undefined }));
      if (!welcomed) events.push({ type: 'connected' });
    };
    s.onmessage = e => receive(JSON.parse(e.data));
    s.onclose = e => closed(e.code);
  }

  function receive(m) {
    if (m.type === 'welcome') {
      if (welcomed) events.push({ type: 'connected' });  // back again
      welcomed = true;
      lostAt = wait = 0;
      if (m.resume) stored('seat', seat = m.resume);
      if (m.spectator) stored('watching', '1');
    } else if (m.type === 'state') {
      phase = m.phase;
      if (phase !== 'over') replay = null;
    } else if (m.type === 'replay') return void unpack(m.data);
    events.push(m);
  }

  function closed(code) {
    ws = null;
    const now = Date.now();
    if (code === 4000 || !welcomed || (lostAt && now - lostAt > RETRY_FOR)) {
      // The host said goodbye, or there never was a game, or it's no use.
      events.push(welcomed || code === 4000 ? { type: 'disconnected' }
        : { type: 'connect_failed', msg: "Could not connect. The host may have closed the game." });
      forget();
      wanted = null;
      return;
    }
    if (!lostAt) { lostAt = now; events.push({ type: 'reconnecting' }); }
    timer = setTimeout(open, wait = Math.min(5000, wait * 2 || 500));
  }

  // Phones silently cut a sleeping page off, so don't trust an old connection.
  function wake() {
    if (!wanted || !welcomed) return;
    if (ws && ws.readyState === 1 && Date.now() - hiddenAt < 15000) return;
    if (lostAt) lostAt = Date.now();
    wait = 0;
    open();
  }
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) hiddenAt = Date.now(); else if (hiddenAt) wake();
  });
  window.addEventListener('online', () => { hiddenAt = 0; wake(); });

  async function unpack(data) {
    try {
      const bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
      const plain = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate'));
      const r = JSON.parse(await new Response(plain).text());
      if (phase !== 'over') return;  // a rematch has already begun
      replay = { ...r, packed: data };
      const texts = {};
      for (const v of r.viewers) texts[v] = r.steps.map(s => s[v].text);
      events.push({ type: 'replay', viewers: r.viewers, names: r.names, texts });
    } catch (e) { console.warn('No replay:', e); }  // e.g. a browser from before 2023
  }

  const two = n => String(n).padStart(2, '0');
  const commands = {
    info: () => HOST,
    lobby: () => ({ games: [], error: '', addresses: [] }),
    resume: () => ({ active: false }),
    mods: ({ mods }) => ({ on: mods, can: {} }),  // the host's lobby isn't shown here
    position: ({ position }) => ({ position, ...(HOST.described[position] || { white: '?', black: '?' }), mirrored: true }),
    join({ watch, name }) {
      wanted = { watch, name };
      welcomed = false;
      lostAt = wait = 0;
      open();
      return {};
    },
    send({ msg }) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(msg)); return {}; },
    markers: () => ({}),  // the host keeps them, and sends them back after a drop
    poll() { const out = events; events = []; return { events: out }; },
    replay_step({ step, viewer }) {
      const s = replay.steps[step][viewer], { names, modifiers, result } = replay;
      return { ...s, type: 'state', you: viewer === 'all' ? null : viewer, names, modifiers, result, legal: [] };
    },
    save_replay({ viewer }) {
      const d = new Date(), { names } = replay;
      const when = `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}.${two(d.getMinutes())}`;
      return {
        name: `${names.w || 'White'} vs ${names.b || 'Black'} ${when}`.replace(/[<>:"/\\|?*\x00-\x1f]/g, '_') + '.mcreplay',
        text: JSON.stringify({ app: 'Modifier Chess', file: 'replay', version: 1, viewer, data: replay.packed }, null, 1) + '\n',
      };
    },
    leave() {
      clearTimeout(timer);
      forget();
      wanted = replay = null;
      events = [];
      if (ws) {
        ws.onopen = ws.onmessage = ws.onclose = null;
        if (ws.readyState === 1) ws.send('{"type":"leave"}');
        ws.close();
        ws = null;
      }
      return {};
    },
  };

  // The website's join box passes these along; app.js reads the name from storage.
  const given = new URLSearchParams(location.hash.slice(1));
  const keep = (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* storage off */ } };
  if (given.get('name')) keep('name', given.get('name').slice(0, 24));
  if (given.get('theme')) {
    Theme.set(given.get('theme') !== 'light');
    keep('theme', Theme.dark ? 'dark' : 'light');
  }
  if (location.hash) history.replaceState(null, '', location.pathname);

  window.Native = {
    call(text) { const m = JSON.parse(text); return JSON.stringify(commands[m.cmd](m)); },
    setPlaying() {},
    auto() {
      if (seat) return 'join';
      if (stored('watching')) return 'watch';
      return ['join', 'watch'].includes(given.get('do')) ? given.get('do') : null;
    },
  };
})();
