// Messages page (#130): list, post, delete. Text goes through textContent only (posted text is untrusted).
(function () {
  'use strict';
  var data = document.getElementById('messages-data');
  if (!data) return;
  data = JSON.parse(data.textContent);
  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';
  function $(id) { return document.getElementById(id); }
  function visible(s) {
    return String(s).replace(/[\u0000-\u0008\u000a-\u001f\u007f]/g, function (c) {
      return c === '\u007f' ? '\u2421' : String.fromCharCode(0x2400 + c.charCodeAt(0));
    }).replace(/[\u0080-\u009f]/g, '\ufffd');
  }
  function api(method, path, body) {
    var h = { 'Accept': 'application/json' }, o = { method: method, headers: h, credentials: 'same-origin' };
    if (body !== undefined) { h['Content-Type'] = 'application/json'; o.body = JSON.stringify(body); }
    if (method !== 'GET') h['X-CSRF-Token'] = csrf;
    return fetch('api/v1/' + path, o).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error((d.error && d.error.message) || ('HTTP ' + r.status));
        return d;
      });
    });
  }
  function err(e) { var el = $('form-error'); if (el) el.textContent = e ? visible(e.message || e) : ''; }
  function when(v) { return new Date(v * 1000).toISOString().slice(0, 16).replace('T', ' ') + ' UTC'; }
  function left(v, now) {
    var s = Math.max(0, Math.round(v - now));
    if (s >= 86400) return Math.floor(s / 86400) + ' d';
    if (s >= 3600) return Math.floor(s / 3600) + ' h ' + Math.floor(s % 3600 / 60) + ' min';
    if (s >= 60) return Math.floor(s / 60) + ' min';
    return s + ' s';
  }
  function targetText(t) { return t.kind === 'all' ? 'all displays' : t.kind + ' ' + t.name; }

  function render(list) {
    var tb = document.querySelector('#msg-table tbody'), now = Date.now() / 1000;
    tb.textContent = '';
    if (!list.length) {
      var tr = document.createElement('tr'), td = document.createElement('td');
      td.colSpan = 7; td.className = 'empty'; td.textContent = 'no messages'; tr.className = 'none'; tr.appendChild(td); tb.appendChild(tr);
    }
    list.forEach(function (m) {
      var tr = document.createElement('tr');
      tr.className = 'sev-' + (m.severity === 'info' ? 'ok' : m.severity);
      function c(t, label) { var td = document.createElement('td'); td.textContent = visible(t); td.dataset.label = label; tr.appendChild(td); return td; }
      c(m.severity, 'Severity');
      c((m.title ? m.title + ': ' : '') + m.text, 'Message');
      c(targetText(m.target), 'For');
      c(when(m.created), 'Posted');
      c('in ' + left(m.expires, now), 'Ends');
      c(m.by || m.origin, 'By');
      var td = document.createElement('td'); td.className = 'acts-cell';
      if (data.can_post) {
        var b = document.createElement('button'); b.type = 'button'; b.className = 'cfg'; b.textContent = 'Delete';
        b.addEventListener('click', function () { api('DELETE', 'messages/' + encodeURIComponent(m.id)).then(load, err); });
        td.appendChild(b);
      }
      tr.appendChild(td);
      tb.appendChild(tr);
    });
  }
  function load() { err(null); return api('GET', 'messages').then(function (d) { render(d.messages); }, err); }

  var sel = $('msg-target');
  if (sel) {
    data.displays.forEach(function (d) { var o = document.createElement('option'); o.value = 'display:' + d; o.textContent = 'display ' + d; sel.appendChild(o); });
    data.dashboards.forEach(function (d) { var o = document.createElement('option'); o.value = 'dashboard:' + d; o.textContent = 'dashboard ' + d; sel.appendChild(o); });
    $('msg-ttl').addEventListener('change', function () { $('msg-until-wrap').hidden = this.value !== 'until'; });
    $('msg-form').addEventListener('submit', function (ev) {
      ev.preventDefault();
      var body = { text: $('msg-text').value, severity: $('msg-severity').value, target: $('msg-target').value };
      if ($('msg-title').value) body.title = $('msg-title').value;
      if ($('msg-ttl').value === 'until') {
        if (!$('msg-until').value) { err(new Error('pick the time it ends')); return; }
        body.until = $('msg-until').value;       // no zone: the server's time zone
      } else body.ttl = Number($('msg-ttl').value);
      if ($('msg-flash').value) body.flash = $('msg-flash').value === 'true';
      if ($('msg-bell').value) body.bell = true;
      api('POST', 'messages', body).then(function () { $('msg-text').value = ''; $('msg-title').value = ''; load(); }, err);
    });
    $('msg-clear').addEventListener('click', function () { api('DELETE', 'messages').then(load, err); });
  }
  render(data.messages);
  setInterval(load, 15000);
})();
