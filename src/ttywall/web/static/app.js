// ttywall web shell: no framework, no build step. All links are relative so a path prefix just works.
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrf = csrfMeta ? csrfMeta.content : '';

  // Untrusted text: control characters (ESC included) become visible symbols; textContent does the escaping.
  function visible(s) {
    return String(s).replace(/[\u0000-\u0008\u000a-\u001f\u007f]/g, function (c) {
      return c === '\u007f' ? '\u2421' : String.fromCharCode(0x2400 + c.charCodeAt(0));
    }).replace(/[\u0080-\u009f]/g, '\ufffd').replace(/[\u202a-\u202e\u2066-\u2069\u200e\u200f]/g, '\u00b7');
  }
  function ts(v) { return v == null ? '-' : new Date(v * 1000).toISOString().slice(0, 19).replace('T', ' ') + ' UTC'; }
  function age(v) {
    if (v == null) return '-';
    v = Math.max(0, Math.floor(v));
    var u = [['d', 86400], ['h', 3600], ['m', 60]];
    for (var i = 0; i < u.length; i++) if (v >= u[i][1]) return Math.floor(v / u[i][1]) + u[i][0];
    return v + 's';
  }

  // multi-line text (diffs, commands): each line made visible, the line breaks kept
  function visibleLines(s) { return String(s).split('\n').map(visible).join('\n'); }
  function api(method, path, body) {
    var h = { 'Accept': 'application/json' };
    var o = { method: method, headers: h, credentials: 'same-origin' };
    if (body !== undefined) { h['Content-Type'] = 'application/json'; o.body = JSON.stringify(body); }
    if (method !== 'GET') h['X-CSRF-Token'] = csrf;
    return fetch('api/v1/' + path, o).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) { var e = new Error((d.error && d.error.message) || ('HTTP ' + r.status)); e.status = r.status; e.code = d.error && d.error.code; throw e; }
        return d;
      });
    });
  }
  function showError(e) { var el = $('form-error'); if (el) { el.textContent = visible(e.message || e); if (window.TTYModal && window.TTYModal.isOpen()) el.scrollIntoView({ block: 'nearest' }); } }
  function cell(tr, text, cls) { var td = document.createElement('td'); td.textContent = visible(text); if (cls) td.className = cls; tr.appendChild(td); return td; }
  function fill(tbody, rows, cols, build) {
    tbody.textContent = '';
    if (!rows.length) { var tr = document.createElement('tr'); var td = cell(tr, 'nothing here', 'empty'); td.colSpan = cols; tbody.appendChild(tr); return; }
    rows.forEach(function (r) { tbody.appendChild(build(r)); });
  }

  // ---- sign-in and password ----
  var login = $('login-form');
  if (login) {
    var fillBtn = $('fill-default');
    if (fillBtn) fillBtn.addEventListener('click', function () { $('username').value = 'admin'; $('password').value = 'admin'; });
    login.addEventListener('submit', function (ev) {
      ev.preventDefault();
      api('POST', 'auth/login', { username: $('username').value, password: $('password').value }).then(function (d) {
        location.href = d.must_change ? 'password' : './';
      }, showError);
    });
  }
  var pw = $('password-form');
  if (pw) pw.addEventListener('submit', function (ev) {
    ev.preventDefault();
    if ($('new').value !== $('again').value) { showError(new Error('the two new passwords differ')); return; }
    api('POST', 'auth/password', { current_password: $('current').value, new_password: $('new').value }).then(function () {
      location.href = './';
    }, showError);
  });
  var uf = $('user-form');
  if (uf) {
    $('user-add').addEventListener('click', function () { window.TTYModal.openBox($('user-box'), { title: 'Add a local user' }); });
    $('user-cancel').addEventListener('click', function () { window.TTYModal.close($('user-box')); });
  }
  if (uf) uf.addEventListener('submit', function (ev) {
    ev.preventDefault();
    api('POST', 'users', { name: $('nu-name').value, password: $('nu-password').value, role: $('nu-role').value }).then(
      function () { location.reload(); }, showError);
  });
  var out = $('logout');
  if (out) out.addEventListener('click', function () { api('POST', 'auth/logout', {}).then(function () { location.href = 'login'; }, function () { location.href = 'login'; }); });

  // ---- problems: acknowledge, mute ----
  function reload() { location.reload(); }
  var ackAll = $('ack-all');
  if (ackAll) ackAll.addEventListener('click', function () { api('POST', 'problems/ack', { all: true }).then(reload, showError); });
  var mute = $('mute');
  if (mute) mute.addEventListener('click', function () { api('POST', 'mute', { minutes: Number($('mute-minutes').value) }).then(reload, showError); });
  var unmute = $('unmute');
  if (unmute) unmute.addEventListener('click', function () { api('DELETE', 'mute').then(reload, showError); });
  document.addEventListener('click', function (ev) {
    var b = ev.target.closest && ev.target.closest('button.ack');
    if (b) api('POST', 'problems/ack', { keys: [b.dataset.key] }).then(function () { b.disabled = true; }, showError);
  });

  // ---- displays: pairing window, requests, installer commands, per-display actions ----
  function renderPairing(d) {
    var st = $('window-state');
    if (st) st.textContent = d.window.open ? 'open until ' + ts(d.window.until) : 'closed';
    var tb = document.querySelector('#requests tbody');
    if (tb) {
      var typing = tb.querySelector('input:focus');  // do not rebuild the row somebody is typing in
      if (!typing) fill(tb, d.requests, 6, function (r) {
        var tr = document.createElement('tr');
        cell(tr, r.code, 'code').dataset.label = 'Code'; cell(tr, r.hostname || '-').dataset.label = 'Host name'; cell(tr, r.address).dataset.label = 'Address';
        cell(tr, r.cols ? r.cols + 'x' + r.rows : '-').dataset.label = 'Size';
        var td = document.createElement('td'), inp = document.createElement('input');
        inp.type = 'text'; inp.maxLength = 40; inp.size = 16; inp.className = 'req-name';
        inp.value = (r.hostname || 'display').replace(/[^A-Za-z0-9_.-]/g, '-').replace(/^[^A-Za-z0-9]+/, '').slice(0, 40) || 'display';
        td.dataset.label = 'Name for the display'; td.appendChild(inp); tr.appendChild(td);
        var ta = document.createElement('td');
        [['Approve', 'approve'], ['Deny', 'deny']].forEach(function (a) {
          var b = document.createElement('button'); b.type = 'button'; b.className = 'req'; b.dataset.id = r.id;
          b.dataset.act = a[1]; b.textContent = a[0]; ta.appendChild(b);
        });
        tr.appendChild(ta); return tr;
      });
    }
    var pre = $('install-cmds');
    if (pre) {
      var sv = d.server;
      if (!sv.https_url) pre.textContent = 'The TLS listener is off on this server: displays can only connect through a proxy that terminates TLS.';
      else pre.textContent = visibleLines(
        'curl -fsSLk -o ttywall-client-install.sh ' + sv.https_url + '/client/install.sh\n' +
        (sv.installer_sha256 ? 'echo "' + sv.installer_sha256 + '  ttywall-client-install.sh" | sha256sum -c\n' : '') +
        'sudo sh ttywall-client-install.sh --server ' + sv.https_url + (sv.pin ? ' --pin ' + sv.pin : '') +
        (sv.fingerprint ? '\n\n# certificate fingerprint (SHA-256): ' + sv.fingerprint : ''));
    }
  }
  if (document.body.dataset.page === 'displays') {
    var refreshPairing = function () { api('GET', 'pairing/requests').then(renderPairing, showError); };
    refreshPairing();
    var fresh = null;
    try { fresh = sessionStorage.getItem('ttw-new-display'); sessionStorage.removeItem('ttw-new-display'); } catch (e) { fresh = null; }
    if (fresh) {
      var rows = document.querySelectorAll('#displays tbody tr[data-id]');
      for (var i = 0; i < rows.length; i++) if (rows[i].dataset.id === fresh) {
        rows[i].classList.add('fresh'); rows[i].scrollIntoView({ block: 'nearest' }); break;
      }
    }
    setInterval(function () { if (!/^#(dashboards|pages)$/.test(location.hash)) refreshPairing(); }, 3000);  // not while the dashboards or pages tab is open
    $('window-open').addEventListener('click', function () { api('POST', 'pairing/window', { open: true }).then(renderPairing, showError); });
    $('window-close').addEventListener('click', function () { api('POST', 'pairing/window', { open: false }).then(renderPairing, showError); });
    $('create-key').addEventListener('click', function () {
      api('POST', 'displays', { name: $('new-name').value }).then(function (d) {
        var pre = $('new-key'); pre.hidden = false;
        pre.textContent = visibleLines('Display ' + d.display.name + ' - API key (shown once, store it in a file and give it to the installer with --key-file):\n' + d.api_key);
      }, showError);
    });
    document.addEventListener('click', function (ev) {
      var b = ev.target.closest && ev.target.closest('button.req');
      if (b) {
        var tr = b.closest('tr'), id = b.dataset.id;
        if (b.dataset.act === 'approve') api('POST', 'pairing/requests/' + id + '/approve', { name: tr.querySelector('.req-name').value }).then(function (r) {
          try { sessionStorage.setItem('ttw-new-display', r.display.id); } catch (e) { /* private mode */ }
          if (location.hash !== '#displays') location.hash = 'displays';
          reload();
        }, showError);
        else api('POST', 'pairing/requests/' + id + '/deny', {}).then(function () { tr.remove(); }, showError);
        return;
      }
      b = ev.target.closest && ev.target.closest('#displays button.act');
      if (!b) return;
      var id2 = encodeURIComponent(b.closest('tr').dataset.id), act = b.dataset.act, p;
      if (act === 'identify' || act === 'reconnect') p = api('POST', 'displays/' + id2 + '/command', { command: act });
      else if (act === 'rotate') p = api('POST', 'displays/' + id2 + '/key', {});
      else if (act === 'enable' || act === 'disable') p = api('PATCH', 'displays/' + id2, { enabled: act === 'enable' });
      else {
        window.TTYModal.confirm({ title: act === 'revoke' ? 'Revoke key' : 'Delete display',
          message: act === 'revoke' ? 'Revoke the key? The device returns to pairing.' : 'Delete this display?',
          confirmText: act === 'revoke' ? 'Revoke key' : 'Delete display', danger: true }).then(function (yes) {
          if (yes) api('DELETE', act === 'revoke' ? 'displays/' + id2 + '/key' : 'displays/' + id2).then(reload, showError);
        });
        return;
      }
      p.then(reload, showError);
    });
  }

  // ---- live update from the event stream ----
  function render(state) {
    var c = $('counts');
    if (c) {
      var spans = c.querySelectorAll('span');
      if (spans.length >= 4) {
        spans[0].textContent = state.counts.crit + ' critical';
        spans[1].textContent = state.counts.warn + ' warning';
        spans[2].textContent = state.counts.unknown + ' unknown';
        spans[3].textContent = state.counts.unacked + ' unacknowledged';
      }
    }
    var m = $('muted');
    if (m) m.textContent = state.muted_until ? 'muted until ' + ts(state.muted_until) : '';
    var s = document.querySelector('#sources tbody');
    if (s) fill(s, state.sources, 4, function (x) {
      var tr = document.createElement('tr');
      cell(tr, x.id); cell(tr, x.state, 'st-' + x.state); cell(tr, age(x.age)); cell(tr, x.items); return tr;
    });
    var d = document.querySelector('#displays tbody');
    if (d) fill(d, state.displays, 5, function (x) {
      var tr = document.createElement('tr');
      cell(tr, x.id); cell(tr, x.connected ? 'yes' : 'no'); cell(tr, x.size ? x.size[0] + 'x' + x.size[1] : '-');
      cell(tr, x.page || '-'); cell(tr, x.screen_on ? 'on' : 'off'); return tr;
    });
    var p = document.querySelector('#problems tbody');
    if (p) fill(p, state.problems, 6, function (x) {
      var tr = document.createElement('tr'); tr.className = 'sev-' + x.severity;
      cell(tr, x.severity); cell(tr, x.title); cell(tr, x.detail); cell(tr, ts(x.since)); cell(tr, x.acked ? 'acknowledged' : 'open');
      var td = document.createElement('td');
      if (!x.acked) { var b = document.createElement('button'); b.type = 'button'; b.className = 'ack'; b.dataset.key = x.key; b.textContent = 'Acknowledge'; td.appendChild(b); }
      tr.appendChild(td); return tr;
    });
  }
  var page = document.body.dataset.page;
  if ((page === 'status' || page === 'problems') && window.EventSource) {
    var es = new EventSource('api/v1/events');
    es.addEventListener('state', function (ev) { try { render(JSON.parse(ev.data)); } catch (e) { /* ignore a bad frame */ } });
  }
})();
