'use strict';
// Reading what was typed or pasted into the join box. Apart from app.js, so
// that the website can use it while the rest is still loading.

// "192.168.1.20", "192.168.1.20 port 50777" or a whole link, as { ip, port }.
function readAddress(text) {
  const m = /^(?:https?:\/\/)?(\[[0-9a-f:.]+\]|[^\s:\/?#@\[\]]+)(?:(?::| +port +)(\d{1,5}))?(?:[\/?#]\S*)?$/i.exec(text.trim());
  return m && !(m[2] && (+m[2] < 1 || +m[2] > 65535)) ? { ip: m[1], port: m[2] ? +m[2] : null } : null;
}
const BAD_ADDRESS = "That doesn't look like an address. It should look like 192.168.1.20 or http://192.168.1.20:50777.";

// The host's own page takes over from the website, because browsers don't let a
// secure page connect to a plain address by itself. remote.js reads the rest.
function hostPage({ ip, port }, watch, name) {
  return `http://${ip}:${port || 50777}/#` + new URLSearchParams({
    do: watch ? 'watch' : 'join', name, theme: Theme.dark ? 'dark' : 'light' });
}
