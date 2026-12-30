'use strict';
// The website: runs the game's own Python code in the browser (Pyodide) for
// games against the computer, then starts app.js. Joining a host doesn't need
// any of that, so the join box works while Python is still loading.
(() => {
  const $ = id => document.getElementById(id);
  const { version, python } = window.SITE;
  const seed = k => { try { return localStorage.getItem(k) || ''; } catch (e) { return ''; } };

  // ------------------------------------------------------- the waiting screen
  const waiting = document.createElement('p');
  waiting.id = 'loading';
  waiting.setAttribute('role', 'status');
  waiting.textContent = 'Loading the game. The first visit downloads about 7 MB.';
  const show = which => {
    $('join').hidden = which !== 'join';
    waiting.hidden = which === 'join';
    $('tab-join').classList.toggle('on', which === 'join');
    $('tab-host').classList.toggle('on', which !== 'join');
  };
  $('tab-host').textContent = 'Play the computer';
  $('tab-host').parentNode.prepend($('tab-host'));
  $('host').before(waiting);
  $('tab-join').onclick = () => show('join');
  $('tab-host').onclick = () => show('host');
  $('load-replay').disabled = true;
  $('name').value = seed('name') || 'Player';
  $('ip').value = seed('ip');
  // app.js takes these two over once it has loaded.
  const visit = watch => () => {
    const box = $('ip'), at = readAddress(box.value);
    box.setCustomValidity(at ? '' : BAD_ADDRESS);
    box.oninput = () => box.setCustomValidity('');
    if (at) location.assign(hostPage(at, watch, $('name').value.trim() || 'Player')); else box.reportValidity();
  };
  $('do-join').onclick = visit(false);
  $('do-watch').onclick = visit(true);
  show('host');

  // ---------------------------------------------------- the computer opponent
  let session = null, worker = null, level = null;
  // Loading takes a moment, so one is always kept ready for the next game.
  function prepare() {
    const w = worker = new Worker(`worker.js?${version}`, { type: 'module' });
    w.postMessage({ python, version });
    w.onmessage = e => { if (w === worker && level) session.from_bot(e.data); };
    w.onerror = e => {
      console.error(e);
      if (w === worker && level) $('error').textContent = "The computer opponent couldn't start. Leave the game and try again.";
    };
  }
  const startBot = l => { level = l; worker.postMessage({ level }); };
  const tellBot = text => worker.postMessage({ text });
  const stopBot = () => { level = null; worker.terminate(); prepare(); };

  // -------------------------------------------------------------------- files
  function openFile() {
    const pick = document.createElement('input');
    pick.type = 'file';
    pick.onchange = async () => {
      const f = pick.files[0];
      if (f) session.open_file(new Uint8Array(await f.arrayBuffer()), f.name);
    };
    pick.click();
  }

  async function start() {
    const [{ loadPyodide }, game] = await Promise.all([
      import(`${python}/pyodide.mjs`),
      fetch(`game.zip?${version}`).then(r => { if (!r.ok) throw Error(`game.zip: ${r.status}`); return r.arrayBuffer(); }),
    ]);
    const py = await loadPyodide({ indexURL: python + '/' });
    py.FS.writeFile('/game.zip', new Uint8Array(game));
    py.runPython("import sys; sys.path.insert(0, '/game.zip')");
    const browser = py.pyimport('modifier_chess.browser');
    session = browser.BrowserSession(startBot, tellBot, stopBot);
    window.Native = { call: text => session.call(text), setPlaying() {}, openFile };
    prepare();
    const app = document.createElement('script');
    app.src = `app.js?${version}`;
    app.onload = () => { waiting.remove(); $('load-replay').disabled = false; };
    // Stay where the visitor is, and keep what they typed.
    const joining = !$('join').hidden, typed = [$('name').value, $('ip').value];
    document.body.append(app);
    await new Promise((ok, bad) => { app.addEventListener('load', ok); app.onerror = bad; });
    [$('name').value, $('ip').value] = typed;
    if (joining) $('tab-join').click();
  }
  start().catch(e => {
    console.error(e);
    waiting.textContent = "The game couldn't be loaded. Check your connection and reload the page. "
      + 'It needs a browser from 2023 or later.';
  });
})();
