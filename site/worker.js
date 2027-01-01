// The computer opponent, in a copy of Python of its own (see browser.py).
let bot = null, queued = [], waiting = false;
let setUp;
const pythonReady = new Promise(ok => { setUp = ok; });

async function load({ python, version }) {
  const [{ loadPyodide }, game] = await Promise.all([
    import(`${python}/pyodide.mjs`), fetch(`game.zip?${version}`).then(r => r.arrayBuffer())]);
  const py = await loadPyodide({ indexURL: python + '/' });
  py.FS.writeFile('/game.zip', new Uint8Array(game));
  py.runPython("import sys; sys.path.insert(0, '/game.zip')");
  return py.pyimport('modifier_chess.browser');
}

function step() {
  waiting = false;
  bot.step();
}

function receive(text) {
  bot.receive(text);
  // First let everything that was sent together arrive.
  if (!waiting) { waiting = true; setTimeout(step); }
}

onmessage = async ({ data }) => {
  if (data.python) setUp(load(data));
  else if (data.level) {
    const browser = await pythonReady;
    bot = browser.WorkerBot(data.level, text => postMessage(text));
    queued.forEach(receive);
    queued = [];
  } else if (bot) receive(data.text);
  else queued.push(data.text);
};
// Errors inside a promise don't reach the page by themselves.
onunhandledrejection = e => { setTimeout(() => { throw e.reason; }); };
