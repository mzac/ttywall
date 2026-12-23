// Live view and regex tester of a syslog source (docs/plugins/syslog.md). Lines are only ever set as text.
(function () {
  'use strict';
  var node = document.getElementById('syslog-data');
  if (!node) return;
  var $ = function (id) { return document.getElementById(id); };
  var source = JSON.parse(node.textContent).source;
  var meta = document.querySelector('meta[name="csrf-token"]');
  var csrf = meta ? meta.content : '';
  var KEEP = 500, after = 0, paused = false, busy = false;

  function api(path, body) {
    var o = { method: body === undefined ? 'GET' : 'POST', headers: { 'Accept': 'application/json' }, credentials: 'same-origin', cache: 'no-store' };
    if (body !== undefined) { o.headers['Content-Type'] = 'application/json'; o.headers['X-CSRF-Token'] = csrf; o.body = JSON.stringify(body); }
    return fetch('api/v1/syslog/' + encodeURIComponent(source) + '/' + path, o).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error((d.error && d.error.message) || ('HTTP ' + r.status));
        return d;
      });
    });
  }
  function line(x) {
    var t = new Date(x.time * 1000).toTimeString().slice(0, 8);
    return t + ' ' + x.severity + ' ' + x.host + (x.app ? ' ' + x.app : '') + ': ' + x.message;
  }
  function senders(rows, now) {
    var body = $('syslog-senders').tBodies[0];
    body.textContent = '';
    rows.forEach(function (s) {
      var tr = document.createElement('tr');
      [s.address, s.allowed ? 'yes' : 'no', s.accepted, s.dropped, Math.max(0, Math.round(now - s.last)) + ' s ago'].forEach(function (v) {
        var td = document.createElement('td'); td.textContent = String(v); tr.appendChild(td);
      });
      body.appendChild(tr);
    });
  }
  function poll() {
    if (busy || document.hidden) return;
    busy = true;
    api('lines?after=' + after).then(function (d) {
      $('form-error').textContent = '';
      senders(d.senders, d.now);
      if (paused) return;
      var box = $('syslog-lines');
      var bottom = box.scrollHeight - box.scrollTop - box.clientHeight < 30;
      if (d.seq < after) box.textContent = '';   // the source restarted
      d.lines.forEach(function (x) {
        var div = document.createElement('div'); div.textContent = line(x); box.appendChild(div);
      });
      while (box.childElementCount > KEEP) box.removeChild(box.firstChild);
      after = d.seq;
      $('syslog-count').textContent = 'Lines in memory: ' + d.buffered;
      if (bottom) box.scrollTop = box.scrollHeight;
    }).catch(function (e) { $('form-error').textContent = e.message; }).then(function () { busy = false; });
  }
  $('syslog-pause').addEventListener('click', function () {
    paused = !paused;
    this.setAttribute('aria-pressed', String(paused));
    this.textContent = paused ? 'Resume' : 'Pause';
    poll();
  });
  $('syslog-regex').addEventListener('submit', function (ev) {
    ev.preventDefault();
    var out = $('syslog-regex-result'), found = $('syslog-regex-lines');
    found.hidden = true;
    api('regex', { pattern: $('syslog-pattern').value }).then(function (d) {
      out.textContent = d.matched + ' of ' + d.checked + ' messages match' + (d.too_slow ? '; the expression is too slow and would be switched off' : '') + '.';
      found.textContent = d.lines.map(line).join('\n');
      found.hidden = !d.lines.length;
    }).catch(function (e) { out.textContent = e.message; });
  });
  setInterval(poll, 1000);
  poll();
})();
