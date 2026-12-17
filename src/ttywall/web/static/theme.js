// issue #9: light/dark. Runs in <head> without defer so the right palette is set before the first paint.
(function () {
  'use strict';
  var KEY = 'ttywall-theme', root = document.documentElement;
  function saved() { try { var v = localStorage.getItem(KEY); return v === 'light' || v === 'dark' ? v : null; } catch (e) { return null; } }
  function effective() { var s = saved(); return s || (window.matchMedia && matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'); }
  function apply() { var s = saved(); if (s) root.setAttribute('data-theme', s); else root.removeAttribute('data-theme'); }
  apply();
  document.addEventListener('DOMContentLoaded', function () {
    var b = document.getElementById('theme-toggle');
    if (!b) return;
    function label() { var e = effective(); b.textContent = e === 'light' ? 'Dark mode' : 'Light mode'; b.setAttribute('aria-label', 'Switch to ' + (e === 'light' ? 'dark' : 'light') + ' mode'); }
    b.addEventListener('click', function () {
      try { localStorage.setItem(KEY, effective() === 'light' ? 'dark' : 'light'); } catch (e) { /* private mode: lasts for this page only */ root.setAttribute('data-theme', effective() === 'light' ? 'dark' : 'light'); }
      apply(); label();
    });
    label();
  });
})();
