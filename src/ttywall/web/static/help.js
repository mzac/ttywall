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
  // first-run checklist on the Overview page: shown unless dismissed in this browser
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
  // info tips in the hand-written forms (#560): a label's data-tip or title, or the static field-help span inside it, becomes the
  // same (i) button the generated forms have, placed after the label text (the label keeps naming its control through for=)
  function labelTips() {
    var n = 0;
    function make(text, name) {
      var id = 'stip-' + (++n), body = document.createElement('span'), w = document.createElement('span'), b = document.createElement('button');
      body.className = 'info-tip'; body.setAttribute('role', 'tooltip'); body.id = id; body.textContent = text;
      w.className = 'info-wrap'; b.type = 'button'; b.className = 'info'; b.textContent = 'i';
      b.setAttribute('aria-label', 'About ' + name); b.setAttribute('aria-describedby', id);
      w.appendChild(b); w.appendChild(body); return w;
    }
    [].forEach.call(document.querySelectorAll('label'), function (l) {
      if (l.querySelector('.info-wrap')) return;
      var span = [].filter.call(l.querySelectorAll('span.field-help'), function (x) { return !x.id; })[0];
      var text = l.getAttribute('data-tip') || (span ? span.textContent.trim() : '') || l.getAttribute('title') || '';
      if (!text) return;
      var first = [].filter.call(l.childNodes, function (c) { return c.nodeType === 3 && c.textContent.trim(); })[0];
      if (!first) return;
      var name = first.textContent.trim().replace(/\s+/g, ' ').slice(0, 60);
      // a button is labelable: without for= the label would name the (i) button instead of its own control
      var ctl = l.querySelector('input:not([type=hidden]), select, textarea');
      if (!l.htmlFor && ctl) { if (!ctl.id) ctl.id = 'stip-ctl-' + (n + 1); l.htmlFor = ctl.id; }
      first.parentNode.insertBefore(make(text, name), first.nextSibling);
      if (span) span.remove();
      l.removeAttribute('title'); l.removeAttribute('data-tip');
    });
  }
  labelTips();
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
