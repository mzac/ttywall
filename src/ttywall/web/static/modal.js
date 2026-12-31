// ttywall web shell: the one modal component (issue #5). No framework, no build step.
//
//   TTYModal.openBox(box, opts)  show an existing <section> (heading + form) in a dialog; close(box) puts it back
//   TTYModal.open(opts)          build a dialog: {title, body: Node, footer: Node, wide, dirty: fn, onClose: fn,
//                                onEscape: fn(ev) -> true when it handled Esc (the dialog then stays open)}
//   TTYModal.confirm(opts)       Promise<boolean>: {title, message, confirmText, cancelText, danger}
//   TTYModal.prompt(opts)        Promise<string|null>: {title, label, value, confirmText}
//   TTYModal.close(modal, force) closes after the unsaved-changes question unless force
//   TTYModal.rebase(m|box)       the form as it is now counts as unchanged
//   TTYModal.isOpen()            true while a dialog is open
//   TTYModal.dirty()             true while an open dialog has unsaved changes (forms.js asks before leaving)
//   TTYModal.rebaseAll()         every open dialog counts as unchanged (just saved, about to reload)
//
// Behaviour: role=dialog + aria-modal, labelled by its title; the page behind is inert; Tab and Shift+Tab stay inside;
// Esc closes the top dialog (asking first when a form was changed); focus returns to what opened it; a full-screen
// sheet at phone width (CSS). A box keeps its element ids, so the code that fills and reads its form is unchanged.
// Text goes through textContent only.
(function () {
  'use strict';
  var stack = [];
  var FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
  var uid = 0;

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = String(text);
    return e;
  }
  function focusables(root) {
    return Array.prototype.filter.call(root.querySelectorAll(FOCUSABLE), function (n) { return n.offsetParent !== null || n === document.activeElement; });
  }
  // a cheap fingerprint of every control in a node: what the user typed or chose
  function fingerprint(root) {
    var out = [];
    root.querySelectorAll('input, select, textarea').forEach(function (n) {
      if (n.type === 'button' || n.type === 'submit' || n.hasAttribute('data-nodirty')) return;
      out.push(n.type === 'checkbox' || n.type === 'radio' ? (n.checked ? '1' : '0') : n.type === 'file' ? n.files.length : n.value);
    });
    return out.join('\u0001');
  }
  function setInert(on) {
    Array.prototype.forEach.call(document.body.children, function (n) {
      if (n.classList.contains('modal-backdrop') || n.tagName === 'SCRIPT') return;
      if (on) n.setAttribute('inert', ''); else n.removeAttribute('inert');
    });
  }
  function top() { return stack[stack.length - 1]; }
  function refreshInert() {
    // everything outside the dialogs is inert; of the dialogs only the top one is live
    setInert(stack.length > 0);
    stack.forEach(function (m, i) { if (i < stack.length - 1) m.backdrop.setAttribute('inert', ''); else m.backdrop.removeAttribute('inert'); });
    document.body.classList.toggle('modal-open', stack.length > 0);
  }

  function open(opts) {
    opts = opts || {};
    var id = 'modal-' + (++uid);
    var m = { id: id, opts: opts, opener: document.activeElement, dirtyFn: opts.dirty || null, initial: null };
    var backdrop = el('div', 'modal-backdrop');
    var dlg = el('div', 'modal' + (opts.wide ? ' modal-wide' : '') + (opts.small ? ' modal-small' : '') + (opts.cls ? ' ' + opts.cls : ''));
    dlg.setAttribute('role', opts.alert ? 'alertdialog' : 'dialog');
    dlg.setAttribute('aria-modal', 'true');
    dlg.setAttribute('aria-labelledby', id + '-title');
    var head = el('div', 'modal-head');
    var h = el('h2', null, opts.title || ''); h.id = id + '-title';
    var x = el('button', 'modal-x', '\u00d7'); x.type = 'button'; x.setAttribute('aria-label', 'Close');
    x.addEventListener('click', function () { close(m); });
    head.appendChild(h); head.appendChild(x);
    var body = el('div', 'modal-body');
    if (opts.body) body.appendChild(opts.body);
    dlg.appendChild(head); dlg.appendChild(body);
    if (opts.footer) { var f = el('div', 'modal-foot'); f.appendChild(opts.footer); dlg.appendChild(f); }
    backdrop.appendChild(dlg);
    document.body.appendChild(backdrop);
    m.backdrop = backdrop; m.dlg = dlg; m.body = body; m.title = h;
    backdrop.addEventListener('mousedown', function (ev) { m.downOnBackdrop = ev.target === backdrop; });
    backdrop.addEventListener('click', function (ev) { if (ev.target === backdrop && m.downOnBackdrop) close(m); });  // asks first when changed
    stack.push(m);
    refreshInert();
    m.initial = m.dirtyFn ? null : fingerprint(body);
    var first = opts.focus ? (typeof opts.focus === 'function' ? opts.focus(dlg) : opts.focus) : null;
    if (!first) { var fs = focusables(body); first = fs[0] || x; }
    first.focus();
    return m;
  }
  function isDirty(m) { return m.dirtyFn ? !!m.dirtyFn() : (m.initial !== null && m.body && fingerprint(m.body) !== m.initial); }

  function finish(m) {
    var i = stack.indexOf(m); if (i < 0) return;
    if (m.opts.onClose) m.opts.onClose(m);
    if (m.box) {  // the box goes back where it was, hidden
      if (m.errMoved && m.errPlace) { m.errPlace.parentNode.replaceChild(m.errEl, m.errPlace); m.errEl.textContent = ''; }
      m.box.hidden = true;
      m.marker.parentNode.replaceChild(m.box, m.marker);
    }
    stack.splice(i, 1);
    m.backdrop.remove();
    refreshInert();
    var o = m.opener;
    if (o && document.contains(o) && !o.disabled) o.focus(); else if (!stack.length) { var mn = document.querySelector('main'); if (mn) { mn.setAttribute('tabindex', '-1'); mn.focus(); } }
  }
  // closing asks first when the form has unsaved changes; resolves true when it closed
  function close(m, force) {
    if (m && m.dlg === undefined && m.nodeType) m = byBox(m);
    if (!m || stack.indexOf(m) < 0) return Promise.resolve(false);
    if (force || !isDirty(m)) { finish(m); return Promise.resolve(true); }
    if (m.asking) return m.asking;
    m.asking = confirm({ title: 'Discard changes?', message: 'This form has changes that are not saved. Close it and lose them?', confirmText: 'Discard changes', cancelText: 'Keep editing', danger: true })
      .then(function (yes) { m.asking = null; if (yes) { finish(m); return true; } if (m.dlg.isConnected) { var f = focusables(m.body)[0]; if (f) f.focus(); } return false; });
    return m.asking;
  }
  function byBox(box) { for (var i = 0; i < stack.length; i++) if (stack[i].box === box) return stack[i]; return null; }

  function openBox(box, opts) {
    opts = opts || {};
    var ex = byBox(box); if (ex) return ex;
    var h2 = box.querySelector('h2');
    var marker = document.createComment('modal:' + (box.id || ''));
    box.parentNode.insertBefore(marker, box);
    box.hidden = false;
    var m = open({ title: opts.title || (h2 ? h2.textContent : ''), body: box, wide: opts.wide, cls: opts.cls, onClose: opts.onClose, focus: opts.focus, dirty: opts.dirty, onEscape: opts.onEscape });
    m.box = box; m.marker = marker;
    if (h2) { h2.classList.add('modal-hide'); m.heading = h2; m.title.textContent = h2.textContent; }
    // the page's error line moves into the dialog while it is open, so a failed save is seen where the user is
    var er = opts.noError ? null : document.getElementById('form-error');
    if (er && !box.contains(er) && !stack.some(function (s) { return s !== m && s.errMoved; })) {
      m.errEl = er; m.errPlace = document.createComment('form-error'); er.parentNode.insertBefore(m.errPlace, er);
      m.body.insertBefore(er, m.body.firstChild); m.errMoved = true; er.textContent = '';
    }
    m.initial = m.dirtyFn ? null : fingerprint(box);
    return m;
  }
  // the form as it is now counts as unchanged (after the page itself filled a field in)
  function rebase(m) { if (m && m.dlg === undefined && m.nodeType) m = byBox(m); if (m && !m.dirtyFn) m.initial = fingerprint(m.body); }
  // a title that changes after the box was opened (rare)
  function retitle(m, text) { if (m && m.title) m.title.textContent = String(text); }

  function confirm(opts) {
    opts = opts || {};
    return new Promise(function (resolve) {
      var done = false, m;
      function end(v) { if (done) return; done = true; if (m) finish(m); resolve(v); }
      var body = el('div');
      (Array.isArray(opts.message) ? opts.message : [opts.message || '']).forEach(function (p) { body.appendChild(el('p', null, p)); });
      var foot = el('div', 'modal-actions');
      var no = el('button', null, opts.cancelText || 'Cancel'); no.type = 'button';
      var yes = el('button', opts.danger ? 'danger' : 'primary', opts.confirmText || 'OK'); yes.type = 'button';
      no.addEventListener('click', function () { end(false); });
      yes.addEventListener('click', function () { end(true); });
      foot.appendChild(no); foot.appendChild(yes);
      m = open({ title: opts.title || 'Are you sure?', body: body, footer: foot, small: true, alert: !!opts.danger, focus: no, onClose: function () { if (!done) { done = true; resolve(false); } } });
      m.isConfirm = true; m.dirtyFn = function () { return false; };
    });
  }

  function prompt(opts) {
    opts = opts || {};
    return new Promise(function (resolve) {
      var done = false, m;
      var form = el('form'); form.noValidate = true;
      var lab = el('label', null, opts.label || ''); var inp = el('input'); inp.type = 'text'; inp.value = opts.value || ''; if (opts.maxlength) inp.maxLength = opts.maxlength;
      lab.appendChild(inp); form.appendChild(lab);
      var foot = el('p', 'modal-actions');
      var no = el('button', null, 'Cancel'); no.type = 'button';
      var yes = el('button', 'primary', opts.confirmText || 'OK'); yes.type = 'submit';
      foot.appendChild(no); foot.appendChild(yes); form.appendChild(foot);
      function end(v) { if (done) return; done = true; if (m) finish(m); resolve(v); }
      no.addEventListener('click', function () { close(m); });
      form.addEventListener('submit', function (ev) { ev.preventDefault(); end(inp.value); });
      m = open({ title: opts.title || 'Enter a value', body: form, small: true, focus: inp, dirty: function () { return false; }, onClose: function () { if (!done) { done = true; resolve(null); } } });
      inp.select();
    });
  }

  document.addEventListener('keydown', function (ev) {
    var m = top(); if (!m) return;
    if (ev.key === 'Escape' && window.TTYTips && window.TTYTips.dismiss()) { ev.preventDefault(); ev.stopPropagation(); return; }
    if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); if (m.opts.onEscape && m.opts.onEscape(ev) === true) return; if (m.isConfirm) { var b = m.dlg.querySelector('.modal-actions button'); if (b) b.click(); } else close(m); return; }
    if (ev.key !== 'Tab') return;
    var fs = focusables(m.dlg); if (!fs.length) { ev.preventDefault(); return; }
    var a = document.activeElement, first = fs[0], last = fs[fs.length - 1];
    if (!m.dlg.contains(a)) { ev.preventDefault(); first.focus(); }
    else if (ev.shiftKey && a === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && a === last) { ev.preventDefault(); first.focus(); }
  }, true);
  function dirty() { return stack.some(isDirty); }
  function rebaseAll() { stack.forEach(function (m) { rebase(m); }); }
  window.TTYModal = { dirty: dirty, rebaseAll: rebaseAll, open: open, openBox: openBox, close: close, rebase: rebase, confirm: confirm, prompt: prompt, retitle: retitle, isOpen: function () { return stack.length > 0; }, top: top };
})();
