/* Page help panel ('?' in the header) and the small info tips next to form labels. */
(function () {
  'use strict';
  var btn = document.getElementById('help-toggle'), panel = document.getElementById('help-panel');
  if (btn && panel) {
    var close = function (back) {
      panel.hidden = true; btn.setAttribute('aria-expanded', 'false');
      if (back) btn.focus();
    };
    btn.addEventListener('click', function () {
      if (panel.hidden) { panel.hidden = false; btn.setAttribute('aria-expanded', 'true'); panel.focus(); } else close(true);
    });
    document.getElementById('help-close').addEventListener('click', function () { close(true); });
    panel.addEventListener('keydown', function (e) { if (e.key === 'Escape') { e.stopPropagation(); close(true); } });
    // Esc also closes the panel when focus has moved back to the page (a dialog that is open takes Esc first)
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !e.defaultPrevented && !panel.hidden && !document.querySelector('.modal-backdrop')) close(true);
    });
  }
  // first-run checklist on the Status page: shown unless dismissed in this browser
  var cl = document.getElementById('checklist');
  if (cl) {
    var gone = false;
    try { gone = localStorage.getItem('ttywall.checklist.dismissed') === '1'; } catch (e) { /* storage blocked: show it */ }
    cl.hidden = gone;
    document.getElementById('checklist-dismiss').addEventListener('click', function () {
      cl.hidden = true;
      try { localStorage.setItem('ttywall.checklist.dismissed', '1'); } catch (e) { /* not kept */ }
    });
  }
  // an info tip: a button with the text in a tooltip; hover and focus show it through CSS, a click or tap toggles it
  document.addEventListener('click', function (e) {
    var b = e.target.closest ? e.target.closest('button.info') : null;
    [].forEach.call(document.querySelectorAll('.info-wrap.open'), function (w) { if (!b || w !== b.parentNode) w.classList.remove('open'); });
    if (b) { e.preventDefault(); b.parentNode.classList.toggle('open'); }
  });
  // Esc hides a shown tip first (open, focused or hovered) and does not reach a dialog around the form
  function shownTips() { return [].filter.call(document.querySelectorAll('.info-wrap'), function (w) { return w.querySelector('.info-tip').offsetParent !== null; }); }
  function dismiss() {
    var t = shownTips();
    t.forEach(function (w) { w.classList.remove('open'); w.classList.add('dismissed'); });
    return t.length > 0;
  }
  window.TTYTips = { dismiss: dismiss };  // modal.js asks it first, so Esc hides a tip before it closes a dialog
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && dismiss()) { e.stopPropagation(); e.preventDefault(); }
  }, true);
  ['mouseenter', 'mouseleave', 'focusout'].forEach(function (ev) {
    document.addEventListener(ev, function (e) { var w = e.target.closest && e.target.closest('.info-wrap'); if (w) w.classList.remove('dismissed'); }, true);
  });
})();
