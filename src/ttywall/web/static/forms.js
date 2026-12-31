// ttywall web shell: the shared parts of the form pattern (#760; the pattern itself: docs/INTERFACES.md 37). No
// framework. Loaded after modal.js and before the page scripts. Text goes through textContent only.
//
//   TTYForms.track(form, onDiscard)     a page form with its save bar (.savebar): counts changed fields, Discard,
//                                       and asks before the page is left. Returns {changes(), values(), commit(sent),
//                                       show(text)}
//   TTYForms.reload()                   reload after a dialog was saved (its fields no longer count as unsaved)
//   TTYForms.empty(tbody, cols, text, add, label)   the empty row of a list: a sentence and the first step
//   TTYForms.syncEmpty()                the first-step buttons follow their Add button (disabled: say why)
(function () {
  'use strict';
  var guards = [];

  function el(tag, attrs) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { if (k === 'text') e.textContent = String(attrs[k]); else e.setAttribute(k, attrs[k]); });
    return e;
  }

  function track(form, onDiscard) {
    var fields = [].slice.call(form.querySelectorAll('input:not([type=search]):not([type=file]),select,textarea'));
    var state = form.querySelector('.savebar-state'), undo = form.querySelector('.savebar-discard');
    var val = function (f) { return f.type === 'checkbox' || f.type === 'radio' ? f.checked : f.value; };
    var values = function () { return fields.map(val); };
    var saved = values();
    var changes = function () { return fields.filter(function (f, i) { return val(f) !== saved[i]; }).length; };
    var show = function (text) {
      var n = changes();
      state.textContent = text || (n ? n + ' unsaved change' + (n === 1 ? '' : 's') : '');
      undo.hidden = !n;
    };
    // sent = the values the request carried (what was typed since stays unsaved); none = what the form shows now
    var commit = function (sent) {
      saved = (sent || values()).map(function (v, i) {   // a stored secret leaves its input: it is never shown again
        if (fields[i].type !== 'password') return v;
        if (fields[i].value === v) fields[i].value = '';
        return '';
      });
      show();
    };
    form.addEventListener('input', function () { show(); });
    form.addEventListener('change', function () { show(); });
    undo.addEventListener('click', function () {
      fields.forEach(function (f, i) { if (f.type === 'checkbox' || f.type === 'radio') f.checked = saved[i]; else f.value = saved[i]; });
      if (onDiscard) onDiscard();
      show();
    });
    guards.push(function () { return changes() > 0; });
    return { changes: changes, values: values, commit: commit, show: show };
  }

  // one question for the whole page: a changed page form, or an open dialog with changes
  window.addEventListener('beforeunload', function (ev) {
    if (guards.some(function (g) { return g(); }) || (window.TTYModal && window.TTYModal.dirty())) { ev.preventDefault(); ev.returnValue = ''; }
  });

  function reload() {
    if (window.TTYModal) window.TTYModal.rebaseAll();
    location.reload();
  }

  // the first step of an empty list is the list's own Add button: one way to add, one permission
  function syncEmpty() {
    [].forEach.call(document.querySelectorAll('[data-empty-add]'), function (b) {
      var add = document.querySelector(b.getAttribute('data-empty-add')), why = b.nextElementSibling;
      var off = !add || add.disabled || add.hidden;
      b.hidden = off;
      if (why && why.classList.contains('empty-why')) { why.textContent = off && add ? add.title : ''; why.hidden = !why.textContent; }
    });
  }

  function empty(tbody, cols, text, add, label) {
    var tr = el('tr', { 'class': 'none' }), td = el('td', { 'class': 'empty', colspan: cols });
    td.appendChild(el('p', { text: text }));
    if (add) {
      td.appendChild(el('button', { type: 'button', 'data-empty-add': add, text: label }));
      td.appendChild(el('p', { 'class': 'empty-why' })).hidden = true;
      setTimeout(syncEmpty, 0);   // after the caller has set the Add button's own state
    }
    tr.appendChild(td);
    tbody.appendChild(tr);
    return tr;
  }

  document.addEventListener('click', function (ev) {
    var b = ev.target.closest && ev.target.closest('[data-empty-add]');
    if (!b) return;
    var add = document.querySelector(b.getAttribute('data-empty-add'));
    if (add) add.click();
  });
  window.addEventListener('load', function () { setTimeout(syncEmpty, 0); });

  window.TTYForms = { track: track, reload: reload, empty: empty, syncEmpty: syncEmpty };
})();
