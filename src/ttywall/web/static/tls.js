// About page: planned change of the display TLS certificate (#251, server side #74). Stage a generated or own
// certificate, discard it, activate it. Text goes through textContent only.
(function () {
  'use strict';
  if (document.body.dataset.page !== 'about') return;
  var box = document.getElementById('tls-panel');
  if (!box) return;
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrf = csrfMeta ? csrfMeta.content : '';
  var state = null;
  function el(tag, attrs, kids) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { if (k === 'text') n.textContent = attrs[k]; else if (attrs[k] != null) n.setAttribute(k, attrs[k]); });
    (kids || []).forEach(function (c) { n.appendChild(typeof c === 'string' ? document.createTextNode(c) : c); });
    return n;
  }
  function call(method, path, body) {
    var h = { 'Accept': 'application/json' }, o = { method: method, headers: h, credentials: 'same-origin' };
    if (body !== undefined) { h['Content-Type'] = 'application/json'; o.body = JSON.stringify(body); }
    if (method !== 'GET') h['X-CSRF-Token'] = csrf;
    return fetch('api/v1/tls' + path, o).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error((d.error && d.error.message) || ('HTTP ' + r.status));
        return d;
      });
    });
  }
  var msg = el('p', { 'class': 'note', role: 'status' }), errp = el('p', { 'class': 'error', role: 'alert' });
  function say(t) { errp.textContent = ''; msg.textContent = t || ''; }
  function fail(e) { msg.textContent = ''; errp.textContent = e.message || String(e); }
  function date(t) { return t ? new Date(t * 1000).toISOString().slice(0, 10) : '-'; }
  function btn(label, fn, cls) { var b = el('button', { type: 'button', 'class': cls || '', text: label }); b.addEventListener('click', fn); return b; }
  function short(fp) { return fp ? fp.slice(0, 16) + '...' : '-'; }

  function notTold(n) {
    var ok = {};
    (n.announced_to || []).concat(n.confirmed_by || []).forEach(function (d) { ok[d] = true; });
    return (n.connected || []).filter(function (d) { return !ok[d]; });
  }
  function render() {
    box.textContent = '';
    var cur = state.current, n = state.next;
    if (!cur) { box.appendChild(el('p', { text: 'The TLS listener is off.' })); return; }
    var days = cur.expires_in_days;
    var soon = days != null && days <= 60;
    box.appendChild(el('p', { 'class': soon ? 'warn' : '', text: 'In use: ' + short(cur.fingerprint_sha256) + (cur.self_signed ? ' (self-signed)' : '')
      + ', expires ' + date(cur.not_after) + (days != null ? ' (' + days + ' days)' : '') + '.' }));
    if (n) {
      var conf = n.confirmed_by || [], told = n.announced_to || [], wait = notTold(n);
      box.appendChild(el('p', { text: 'Staged next certificate: ' + short(n.fingerprint_sha256) + (n.self_signed ? ' (self-signed)' : '')
        + ', expires ' + date(n.not_after) + '.' }));
      box.appendChild(el('p', { 'class': 'sub', text: 'Confirmed by the display: ' + (conf.join(', ') || 'none') + '. Announced: ' + (told.join(', ') || 'none')
        + '. Connected but not told: ' + (wait.join(', ') || 'none') + '.' }));
      var acts = el('p', {});
      var go = btn('Activate', activate, 'primary');
      if (cur.managed_by_env) { go.disabled = true; go.title = 'the certificate comes from TTYWALL_TLS_CERT_FILE: install the staged files there and restart'; }
      acts.appendChild(go); acts.appendChild(document.createTextNode(' '));
      acts.appendChild(btn('Discard', discard, 'danger'));
      box.appendChild(acts);
    } else {
      var a = el('p', {});
      a.appendChild(btn('Stage a new self-signed certificate', function () { stage({}); }));
      a.appendChild(document.createTextNode(' '));
      a.appendChild(btn('Stage my own certificate...', own));
      box.appendChild(a);
      box.appendChild(el('p', { 'class': 'sub', text: 'Staging tells every connected display (and each one that connects meanwhile) the new pin; nothing changes until you activate.' }));
    }
    box.appendChild(msg); box.appendChild(errp);
  }
  function load() { return call('GET', '').then(function (d) { state = d; render(); }, function (e) { box.textContent = ''; box.appendChild(el('p', { 'class': 'error', text: e.message })); }); }
  function busy(on) { Array.prototype.forEach.call(box.querySelectorAll('button'), function (b) { if (on) b.disabled = true; }); }
  function staged(d) { state = d; render(); say('Staged; announced to ' + d.announced_now + ' connected display(s).'); }
  function stage(body) {
    say(''); busy(true);
    return call('POST', '/next', body).then(staged, function (e) { render(); fail(e); });
  }
  function discard() {
    TTYModal.confirm({ title: 'Discard the staged certificate', message: 'The announcement ends. Displays keep the pin they stored; it does no harm.', confirmText: 'Discard', danger: true })
      .then(function (ok) { if (ok) { busy(true); call('DELETE', '/next').then(function (d) { state = d; render(); say('Discarded.'); }, function (e) { render(); fail(e); }); } });
  }
  function activate() {
    var wait = notTold(state.next), conf = state.next.confirmed_by || [];
    var m = (wait.length ? 'These connected displays were not told the new pin and will have to be paired again: ' + wait.join(', ') + '. ' : 'Every connected display was told. ')
      + 'Displays that are offline now only learn it when they connect before the switch. Confirmed by: ' + (conf.join(', ') || 'none') + '.';
    TTYModal.confirm({ title: 'Switch to the staged certificate', message: m, confirmText: 'Activate', danger: wait.length > 0 }).then(function (ok) {
      if (!ok) return;
      busy(true);
      call('POST', '/activate', {}).then(function (d) {
        state = d; render();
        say('Switched.' + ((d.not_announced || []).length ? ' Not told before the switch: ' + d.not_announced.join(', ') + '.' : ''));
      }, function (e) { render(); fail(e); });
    });
  }
  function own() {
    var c = el('textarea', { rows: '8', 'aria-label': 'certificate PEM', spellcheck: 'false', autocomplete: 'off', style: 'width:100%;font-family:monospace' });
    var k = el('textarea', { rows: '6', 'aria-label': 'private key PEM', spellcheck: 'false', autocomplete: 'off', style: 'width:100%;font-family:monospace' });
    var body = el('div', {}, [el('label', {}, ['Certificate (PEM, with the chain if any)', c]), el('label', {}, ['Private key (PEM, not stored in the settings, not shown again)', k])]);
    var m, foot = el('p', { 'class': 'modal-actions' });
    foot.appendChild(btn('Cancel', function () { TTYModal.close(m, true); }));
    foot.appendChild(document.createTextNode(' '));
    var derr = el('p', { 'class': 'error', role: 'alert' });
    body.appendChild(derr);
    var go = btn('Stage', function () {
      derr.textContent = ''; go.disabled = true;
      call('POST', '/next', { cert: c.value, key: k.value }).then(function (d) { TTYModal.close(m, true); staged(d); },
        function (e) { go.disabled = false; derr.textContent = e.message || String(e); });
    }, 'primary');
    foot.appendChild(go);
    m = TTYModal.open({ title: 'Stage your own certificate', body: body, footer: foot });
  }
  load();
})();
