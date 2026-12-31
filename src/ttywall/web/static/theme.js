// issue #9: light/dark. Runs in <head> without defer so the right palette is set before the first paint.
// Three choices, kept in localStorage: auto (follow prefers-color-scheme; nothing stored), light, dark.
// The header button cycles auto -> light -> dark -> auto.
(function () {
  'use strict';
  // #761: pages and dashboards moved from /displays to /pages; the server never sees the hash of an old link, so it is
  // forwarded here, before anything draws
  function moved() {
    if (/\/displays$/.test(location.pathname) && /^#(pages|dashboards)(&|$)/.test(location.hash)) location.replace('pages' + location.search + location.hash);
  }
  moved();
  window.addEventListener('hashchange', moved);
  var KEY = 'ttywall-theme', root = document.documentElement, NEXT = { auto: 'light', light: 'dark', dark: 'auto' };
  var mem = null;  // used when localStorage is not available (private mode): lasts for this page only
  function saved() {
    var v = mem;
    try { v = localStorage.getItem(KEY); } catch (e) { /* keep mem */ }
    return v === 'light' || v === 'dark' ? v : 'auto';
  }
  function store(v) {
    mem = v === 'auto' ? null : v;
    try { if (v === 'auto') localStorage.removeItem(KEY); else localStorage.setItem(KEY, v); } catch (e) { /* mem only */ }
  }
  function system() { return window.matchMedia && matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'; }
  function apply() { var s = saved(); if (s === 'auto') root.removeAttribute('data-theme'); else root.setAttribute('data-theme', s); }
  apply();
  document.addEventListener('DOMContentLoaded', function () {
    var b = document.getElementById('theme-toggle');
    if (!b) return;
    function label() {
      var s = saved();
      b.textContent = 'Theme: ' + s;
      b.dataset.mode = s;
      b.title = s === 'auto' ? 'following the system (' + system() + '); click for light' : 'click for ' + (NEXT[s] === 'auto' ? 'auto (follow the system)' : NEXT[s]);
      b.setAttribute('aria-label', 'Colour theme: ' + s + (s === 'auto' ? ', following the system (' + system() + ')' : '') + '. Click to change.');
    }
    b.addEventListener('click', function () { store(NEXT[saved()]); apply(); label(); });
    if (window.matchMedia) {
      var mq = matchMedia('(prefers-color-scheme: light)');
      if (mq.addEventListener) mq.addEventListener('change', label);
    }
    label();
  });
})();
