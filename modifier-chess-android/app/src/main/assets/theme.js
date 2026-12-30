'use strict';
// Loaded in <head>, so the page is never drawn in the wrong colours first.
// Dark unless the player chose light. style.css holds both sets of colours.
const Theme = {
  dark: true,
  set(dark) {
    this.dark = dark;
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    // Android colours its own bars, and remembers the choice for the next start.
    if (window.Native && Native.setDark) Native.setDark(dark);
  },
};
try { Theme.dark = localStorage.getItem('theme') !== 'light'; } catch (e) { /* storage off */ }
Theme.set(Theme.dark);
