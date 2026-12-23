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
        if (!r.ok) { var e = new Error((d.error && d.error.message) || ('HTTP ' + r.status)); e.status = r.status; e.code = d.error && d.error.code; e.field = d.error && d.error.field; throw e; }
        return d;
      });
    });
  }
  // The server names the setting a refusal is about (error.field): mark that input and put the cursor in it. The search
  // stays inside the open dialog (the users dialog and the MQTT form both have a password input on the Settings page).
  // where a refusal's text goes: after the input, or after its label when the label goes on past the input (a checkbox's
  // words, a unit), so the text does not split the label
  function msgAnchor(f) {
    var l = f.parentElement;
    if (!l || l.tagName !== 'LABEL') return f;
    for (var n = f.nextSibling; n; n = n.nextSibling) if (n.nodeType === 1 || /\S/.test(n.textContent)) return l;
    return f;
  }
  function markField(e) {
    var n = e && e.field, M0 = window.TTYModal, t = M0 && M0.isOpen() && M0.top(), root = (t && t.body) || document, f = null;
    if (!n || typeof n !== 'string') return;
    var key = n.split('.')[0].replace(/[^A-Za-z0-9_-]/g, '');
    if (!key) return;
    ['src-', 'f-', 'g-', 'm-', 'nu-', ''].some(function (p) { f = root.querySelector('#' + p + key); return f; });
    if (!f) return;
    if (e.message) { var m = document.createElement('span'); m.className = 'field-msg'; m.setAttribute('data-field-msg', ''); m.textContent = visible(e.message); f._fieldMsg = m; msgAnchor(f).insertAdjacentElement('afterend', m); }
    f.setAttribute('aria-invalid', 'true'); f.setAttribute('data-field-err', '');
    f.addEventListener('input', function un() { f.removeEventListener('input', un); unmark(f); });
    try { f.focus(); } catch (x) { /* hidden */ }
  }
  function unmark(x) { if (x.hasAttribute('data-field-err')) { x.removeAttribute('data-field-err'); x.removeAttribute('aria-invalid'); if (x._fieldMsg) { x._fieldMsg.remove(); x._fieldMsg = null; } } }
  // only the marks set from error.field: a form's own checks keep theirs
  function unmarkFields() { [].forEach.call(document.querySelectorAll('[data-field-err]'), unmark); }
  function showError(e) { var el = $('form-error'); unmarkFields(); if (el) { el.textContent = visible(e.message || e); if (window.TTYModal && window.TTYModal.isOpen()) el.scrollIntoView({ block: 'nearest' }); } markField(e); }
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

  // ---- top bar (#755): the phone menu, the account menu, and which entry is marked ----
  var header = document.querySelector('header.topbar'), navBtn = $('nav-toggle'), account = $('usermenu');
  var phone = window.matchMedia ? window.matchMedia('(max-width:760px)') : null;   // same breakpoint as app.css
  function menuOpen() { return !!header && header.classList.contains('open'); }
  function setMenu(open) {
    if (!navBtn) return;
    header.classList.toggle('open', open);
    navBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    navBtn.textContent = open ? 'Close' : 'Menu';
    if (account) account.open = open;   // on a phone the account entries are part of the one menu
  }
  if (navBtn) {
    navBtn.addEventListener('click', function () { setMenu(!menuOpen()); });
    if (phone && phone.addEventListener) phone.addEventListener('change', function () { setMenu(false); });
  }
  // a link followed, also one that only changes the hash of this page, and a click outside close the menus
  document.addEventListener('click', function (ev) {
    var link = ev.target.closest && ev.target.closest('header.topbar a');
    if (menuOpen()) { if (link || !header.contains(ev.target)) setMenu(false); }
    else if (account && account.open && (link || !account.contains(ev.target))) account.open = false;
  });
  if (account) account.addEventListener('focusout', function (ev) {   // tabbed past the last entry
    if (!menuOpen() && ev.relatedTarget && !account.contains(ev.relatedTarget)) account.open = false;
  });
  document.addEventListener('keydown', function (ev) {
    if (ev.key !== 'Escape' || ev.defaultPrevented || document.querySelector('.modal-backdrop')) return;
    if (menuOpen()) { setMenu(false); navBtn.focus(); }
    else if (account && account.open) { account.open = false; account.querySelector('summary').focus(); }
    else return;
    ev.preventDefault();
  });
  window.addEventListener('pageshow', function (ev) { if (ev.persisted) { setMenu(false); if (account) account.open = false; } });
  // the displays page holds two entries, Displays and Pages: the URL hash says which one this is
  function hashTab() { return (location.hash || '').replace(/^#/, '').split('&')[0]; }
  if (document.body.dataset.page === 'displays') {
    var markEntry = function () {
      var entry = hashTab() === 'pages' || hashTab() === 'dashboards' ? 'Pages' : 'Displays';
      [].forEach.call(document.querySelectorAll('nav.mainnav a'), function (a) {
        var on = a.dataset.entry === entry;
        a.classList.toggle('on', on);
        if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
      });
      [].forEach.call(document.querySelectorAll('nav.sidemenu'), function (n) { n.hidden = n.dataset.menu !== entry; });
      document.querySelector('main > h1').textContent = entry;
      document.title = entry + ' - ttywall';
      [].forEach.call(document.querySelectorAll('[data-help]'), function (h) { h.hidden = h.dataset.help !== entry; });
      if ($('help-title')) $('help-title').textContent = 'Help: ' + entry;
    };
    window.addEventListener('hashchange', markEntry);
    markEntry();
  }

  // ---- side menu (#756): a long one is a select on narrow screens (app.css shows one or the other) ----
  [].forEach.call(document.querySelectorAll('select.sidenav-select'), function (sel) {
    var menu = document.querySelector('nav.sidemenu[data-menu="' + sel.dataset.menu + '"]');
    var sync = function () {   // the section of the URL hash, else the page we are on, else the first section
      var on = menu.querySelector('a[aria-current=page]'), want = '#' + hashTab();
      var has = [].some.call(sel.options, function (o) { return o.value === want; });
      sel.value = on ? on.getAttribute('href') : has ? want : sel.options[0].value;
    };
    sel.addEventListener('change', function () {
      if (sel.value.charAt(0) === '#') location.hash = sel.value; else location.href = sel.value;
    });
    window.addEventListener('hashchange', sync);
    window.addEventListener('pageshow', sync);   // back from another page: not the entry that was chosen to leave
    sync();
    sel.hidden = false; menu.classList.add('has-select');
  });

  // phones: a menu that is one row scrolls sideways; a page of its own (Walls, Themes) keeps its item in view
  [].forEach.call(document.querySelectorAll('nav.sidemenu a[aria-current]'), function (a) {
    var menu = a.closest('nav'), r = a.getBoundingClientRect(), b = menu.getBoundingClientRect();
    if (menu.scrollWidth > menu.clientWidth && r.right > b.right) menu.scrollLeft += r.right - b.right + 8;
  });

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
  var reqSort = null;
  function renderPairing(d) {
    var st = $('window-state');
    if (st) st.textContent = d.window.open ? 'open until ' + ts(d.window.until) : 'closed';
    var tb = document.querySelector('#requests tbody');
    if (tb) {
      var typing = tb.querySelector('input:focus');  // do not rebuild the row somebody is typing in
      if (!typing) fill(tb, d.requests, 6, function (r) {
        var tr = document.createElement('tr');
        tr.dataset.id = r.code; tr.dataset.host = r.hostname || ''; tr.dataset.address = r.address || ''; tr.dataset.size = r.cols ? r.cols * 1000 + r.rows : 0;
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
      if (window.TTYSort && !typing) {  // #361: sortable and filterable; rows are rebuilt every 3 s
        if (reqSort) reqSort.apply();
        else reqSort = window.TTYSort.attach({ table: $('requests'), key: 'requests', tab: 'add', filter: true, num: { size: 1 }, visible: rowText });
      }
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
    setInterval(function () { if (!/^#(dashboards|pages)(&|$)/.test(location.hash)) refreshPairing(); }, 3000);  // not while the dashboards or pages tab is open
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
      b = ev.target.closest && ev.target.closest('button[data-update-client]');
      if (b) {   // #279: only a hint to the device; it answers on the Displays page
        b.disabled = true;
        api('POST', 'displays/' + encodeURIComponent(b.getAttribute('data-update-client')) + '/client-update', {}).then(reload, showError);
        return;
      }
      b = ev.target.closest && ev.target.closest('#displays button.act');
      if (!b) return;
      var id2 = encodeURIComponent(b.closest('tr').dataset.id), act = b.dataset.act, p;
      if (act === 'identify' || act === 'reconnect') p = api('POST', 'displays/' + id2 + '/command', { command: act });
      else if (act === 'update-client') p = api('POST', 'displays/' + id2 + '/client-update', {});
      else if (act === 'reset-radar') p = api('POST', 'displays/' + id2 + '/command', { command: 'reset_radar_view' });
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

  // ---- Overview (#758): changed in place, so a live update never takes the focus or moves the page ----
  function setText(el, text) { if (el && el.textContent !== text) el.textContent = text; }
  function setCls(el, cls) { if (el && el.className !== cls) el.className = cls; }
  function part(cls, text, sr) {
    var s = document.createElement('span'); s.className = cls; s.textContent = visible(text);
    if (sr) { var e = document.createElement('span'); e.className = 'sr'; e.textContent = sr; s.appendChild(e); }
    return s;
  }
  function setParts(el, parts) {   // the big number of a tile: rebuilt only when it says something else
    if (!el) return;
    var key = parts.map(function (p) { return p.className + ':' + p.textContent; }).join(' ');
    var now = Array.prototype.map.call(el.children, function (p) { return p.className + ':' + p.textContent; }).join(' ');
    if (key === now) return;
    el.textContent = '';
    parts.forEach(function (p, i) { if (i) el.appendChild(document.createTextNode(' ')); el.appendChild(p); });
  }
  // the rows of a table by their key: kept, changed, added or removed one by one (never the whole body)
  function syncRows(tbody, items, attr, make, update, cols, empty) {
    if (!tbody) return;
    var have = new Map(), want = new Set(items.map(function (x) { return visible(x.id); }));
    Array.prototype.slice.call(tbody.children).forEach(function (tr) {
      var k = tr.getAttribute(attr);
      if (k !== null && want.has(k)) have.set(k, tr);
      else if (k !== null || items.length) tbody.removeChild(tr);
    });
    if (!items.length) {
      if (!tbody.firstElementChild) { var none = document.createElement('tr'); none.className = 'none'; cell(none, empty, 'empty').colSpan = cols; tbody.appendChild(none); }
      return;
    }
    var at = tbody.firstElementChild;
    items.forEach(function (x) {
      var tr = have.get(visible(x.id));
      if (!tr) { tr = make(x); tr.setAttribute(attr, visible(x.id)); }
      update(tr, x);
      if (tr === at) at = at.nextElementSibling; else tbody.insertBefore(tr, at);
    });
  }
  function renderOverview(state) {
    var c = state.counts, n = c.crit + c.warn + c.unknown;
    setParts($('counts'), n ? [part(c.crit ? 'sev-crit' : 'dim', c.crit, ' critical,'), part(c.warn ? 'sev-warn' : 'dim', c.warn, ' warning,'),
                               part(c.unknown ? 'sev-unknown' : 'dim', c.unknown, ' unknown')] : [part('st-fresh', 0)]);
    setText($('t-problems'), n ? 'problems: critical, warning, unknown \u00b7 ' + c.unacked + ' not acknowledged' : 'no open problems');

    var bad = state.sources.filter(function (s) { return s.state !== 'fresh'; }), total = state.sources.length;
    setParts($('t-sources'), total ? [part('', total - bad.length), part(bad.length ? 'sev-warn' : '', '/ ' + total)] : [part('dim', 0)]);
    var note = 'no sources yet';
    if (total) note = 'sources fresh';
    if (bad.length === 1) note += ' \u00b7 ' + bad[0].id + ' is ' + bad[0].state.replace('_', ' ');
    else if (bad.length) note += ' \u00b7 ' + bad.length + ' are not: ' + bad.slice(0, 3).map(function (s) { return s.id; }).join(', ') + (bad.length > 3 ? ', ...' : '');
    setText($('t-srcnote'), visible(note));

    var shown = state.displays.filter(function (d) { return d.enabled; });
    var up = shown.filter(function (d) { return d.connected; }).length;
    setParts($('t-displays'), shown.length ? [part('', up), part(up < shown.length ? 'sev-warn' : '', '/ ' + shown.length)] : [part('dim', 0)]);
    setText($('t-dispnote'), shown.length ? 'displays connected' : state.displays.length ? 'no enabled displays' : 'no displays yet');

    var mq = $('t-mqtt');
    setText(mq, state.mqtt);
    setCls(mq, 'big ' + (state.mqtt === 'connected' ? 'st-fresh' : state.mqtt === 'disconnected' ? 'st-failed' : 'dim'));

    syncRows(document.querySelector('#sources tbody'), state.sources, 'data-source', function (x) {
      var tr = document.createElement('tr'), b = document.createElement('button');
      b.type = 'button'; b.className = 'link srcopen'; b.dataset.source = x.id; b.setAttribute('aria-haspopup', 'dialog');
      b.title = 'Show what this source publishes'; b.textContent = visible(x.id);
      cell(tr, '').appendChild(b); cell(tr, ''); cell(tr, ''); cell(tr, ''); return tr;
    }, function (tr, x) {
      var td = tr.children;
      setText(td[1], x.state); setCls(td[1], 'st-' + x.state); setText(td[2], age(x.age)); setText(td[3], String(x.items));
    }, 4, 'no sources');

    syncRows(document.querySelector('#displays tbody'), state.displays, 'data-id', function (x) {
      var tr = document.createElement('tr');
      cell(tr, '', 'who-cell').dataset.label = 'Display';
      var st = cell(tr, ''); st.dataset.label = 'State'; st.appendChild(document.createElement('span'));
      cell(tr, '').dataset.label = 'Showing'; cell(tr, '').dataset.label = 'Screen';
      var a = document.createElement('a'); a.className = 'button'; a.href = 'view?display=' + encodeURIComponent(x.id);
      a.target = '_blank'; a.rel = 'noopener'; a.title = 'open what this display shows right now in a new tab, live'; a.textContent = 'Open';
      cell(tr, '', 'acts-cell').appendChild(a); return tr;
    }, function (tr, x) {
      var td = tr.children, badge = td[1].firstElementChild, showing = [];
      if (x.dashboard) showing.push('dashboard ' + x.dashboard);
      if (x.page) showing.push('page ' + x.page);
      if (x.size) showing.push(x.size[0] + 'x' + x.size[1]);
      setText(td[0], visible(x.name));
      setText(badge, !x.enabled ? 'disabled' : x.connected ? 'connected' : 'offline');
      setCls(badge, 'badge ' + (!x.enabled ? 'off' : x.connected ? 'ok' : 'bad'));
      setText(td[2], visible(showing.join(' \u00b7 ') || '-'));
      setText(td[3], x.screen_on ? 'on' : 'off');
      td[4].firstElementChild.setAttribute('aria-label', 'Open ' + visible(x.name));
      var ctl = td[4].querySelector('button.ctl');   // Control (#759): administrators, paired displays
      if (x.paired && document.body.dataset.role === 'admin') {
        if (!ctl) {
          ctl = document.createElement('button'); ctl.type = 'button'; ctl.className = 'ctl'; ctl.dataset.control = x.id;
          ctl.setAttribute('aria-haspopup', 'dialog'); ctl.textContent = 'Control';
          td[4].appendChild(document.createTextNode(' ')); td[4].appendChild(ctl);
        }
        ctl.setAttribute('aria-label', 'Control ' + visible(x.name));
      } else if (ctl) ctl.remove();
    }, 5, 'no displays');
  }

  // ---- live update from the event stream ----
  function render(state) {
    var open = state.counts.crit + state.counts.warn + state.counts.unknown;
    [].forEach.call(document.querySelectorAll('.navcount'), function (e) {
      e.hidden = !open;
      e.className = 'navcount ' + (state.counts.crit ? 'crit' : state.counts.warn ? 'warn' : 'none');
      e.title = state.counts.crit + ' critical, ' + state.counts.warn + ' warning, ' + state.counts.unknown + ' unknown';
      e.querySelector('.n').textContent = open;
    });
    var m = $('muted');
    if (m) m.textContent = state.muted_until ? 'muted until ' + ts(state.muted_until) : '';
    if (document.body.dataset.page === 'overview') renderOverview(state);
    var p = document.querySelector('#problems tbody');
    if (p) fill(p, state.problems, 6, function (x) {
      var tr = document.createElement('tr'); tr.className = 'sev-' + x.severity;
      cell(tr, x.severity); cell(tr, x.title); cell(tr, x.detail); cell(tr, ts(x.since)); cell(tr, x.acked ? 'acknowledged' : 'open');
      var td = document.createElement('td');
      if (!x.acked) { var b = document.createElement('button'); b.type = 'button'; b.className = 'ack'; b.dataset.key = x.key; b.textContent = 'Acknowledge'; td.appendChild(b); }
      tr.appendChild(td); return tr;
    });
  }

  // issues #199 and #229: one helper for sortable, filterable tables (Sources, Pages, Dashboards, Themes, Schedules ...).
  // Header cells with data-sort="<column>" become buttons (aria-sort, keyboard); a row carries its sort values as data-<column>
  // attributes (and data-id); names sort naturally and without case (node2 before node10); a "Sort by" select shows on phones.
  // The view is kept in localStorage and in the URL hash (a page whose hash already names a tab keeps that name first:
  // #pages&sort=title&dir=descending). TTYSort.attach(opts) returns { apply, view }; call apply() after the rows were rebuilt.
  //   table, key (storage name), sort (default column, default 'id'), dir ('descending' for newest first; default ascending), tab (hash prefix), num {col:1}, cmp {col:fn(x,y)},
  //   hash (false: never read or write the URL hash, for a table that shares its tab with another), params {name:{def, values}} (extra remembered choices), visible(tr, view, q), select (an existing select) | filter (true: add a
  //   filter field), input (an existing filter field), onApply(rows, shown, q, view).
  function hashParts() {
    var segs = (location.hash || '').replace(/^#/, '').split('&'), prefix = segs[0].indexOf('=') < 0 ? segs.shift() : '';
    return { prefix: prefix, params: new URLSearchParams(segs.join('&')) };
  }
  function attachSort(o) {
    var tbl = o.table; if (!tbl) return null;
    var KEY = 'ttywall.' + o.key + '.view', DEF = o.sort || 'id', tab = o.tab || '', NUM = o.num || {}, CMP = o.cmp || {}, P = o.params || {};
    var DIR = o.dir === 'descending' ? 'descending' : 'ascending', view = { sort: DEF, dir: DIR, filter: '' };
    Object.keys(P).forEach(function (k) { view[k] = P[k].def; });
    var ths = Array.prototype.slice.call(tbl.querySelectorAll('th[data-sort]'));
    ths.forEach(function (t) {
      if (t.querySelector('button.sortbtn')) return;
      var b = document.createElement('button'); b.type = 'button'; b.className = 'sortbtn'; b.textContent = t.textContent; t.textContent = ''; t.appendChild(b);
      t.setAttribute('aria-sort', 'none');
    });
    function take(sv) {
      if (!sv || typeof sv !== 'object') return;
      if (typeof sv.sort === 'string' && ths.some(function (t) { return t.dataset.sort === sv.sort; })) view.sort = sv.sort;
      view.dir = sv.dir === 'descending' ? 'descending' : 'ascending';
      if (typeof sv.filter === 'string') view.filter = sv.filter;
      Object.keys(P).forEach(function (k) { view[k] = typeof sv[k] === 'string' && P[k].values.indexOf(sv[k]) >= 0 ? sv[k] : P[k].def; });
    }
    try { take(JSON.parse(localStorage.getItem(KEY) || 'null')); } catch (e) { /* private mode */ }
    function active() { return o.hash !== false && hashParts().prefix === tab; }
    // a link such as sources#sort=state&q=failed wins over the remembered view
    function fromHash() {
      if (!active()) return false;
      var hp = hashParts().params, any = hp.has('sort') || hp.has('q') || Object.keys(P).some(function (k) { return hp.has(k); });
      if (!any) return false;
      var sv = { sort: hp.get('sort') || DEF, dir: hp.get('dir') || DIR, filter: hp.get('q') || '' };
      Object.keys(P).forEach(function (k) { sv[k] = hp.get(k) || P[k].def; });
      take(sv); return true;
    }
    fromHash();
    var bar = null, inp = o.input || null, sel = o.select || null, count = null;
    if (!sel || (o.filter && !inp)) {
      bar = document.createElement('p'); bar.className = 'actions';
      if (o.filter && !inp) {
        var fl = document.createElement('label'); fl.appendChild(document.createTextNode('Filter ')); inp = document.createElement('input');
        inp.type = 'search'; inp.autocomplete = 'off'; inp.setAttribute('aria-label', 'filter the list'); if (tbl.id) inp.setAttribute('aria-controls', tbl.id);
        fl.appendChild(inp); bar.appendChild(fl); count = document.createElement('span'); count.className = 'dim'; count.setAttribute('role', 'status'); bar.appendChild(document.createTextNode(' ')); bar.appendChild(count);
      }
      if (!sel) {
        var sl = document.createElement('label'); sl.className = 'sortsel'; sl.appendChild(document.createTextNode('Sort by '));
        sel = document.createElement('select'); sel.setAttribute('aria-label', 'sort by');
        ths.forEach(function (t) {
          [['ascending', 'up'], ['descending', 'down']].forEach(function (d) {
            var op = document.createElement('option'); op.value = t.dataset.sort + ':' + d[0]; op.textContent = t.textContent.replace(/\s+/g, ' ').trim() + ' (' + d[1] + ')'; sel.appendChild(op);
          });
        });
        sl.appendChild(sel); bar.appendChild(sl);
      }
      if (!inp) bar.className = 'actions sortonly';  // only the phone's Sort by: no empty row on a wide screen
      tbl.parentNode.insertBefore(bar, tbl);
    }
    function rows() { return Array.prototype.slice.call((tbl.tBodies[0] || tbl).querySelectorAll('tr[data-id]')); }
    function val(tr, k) { return k === 'id' ? (tr.dataset.id || '') : (tr.dataset[k] || ''); }
    // one compare function per column, fixed when the helper is attached: a column name from the URL only picks from this map
    function natural(x, y) { return x.localeCompare(y, undefined, { numeric: true, sensitivity: 'base' }); }
    function numeric(x, y) { return Number(x) - Number(y); }
    var own = Object.prototype.hasOwnProperty;
    var cols = ths.map(function (t) { return t.dataset.sort; }).concat([DEF, 'id']).map(function (c) {
      return { name: c, f: own.call(CMP, c) && typeof CMP[c] === 'function' ? CMP[c] : own.call(NUM, c) && NUM[c] ? numeric : natural };
    });
    function cmp(k, x, y) { var c = cols.filter(function (e) { return e.name === k; })[0]; return (c ? c.f : natural)(x, y); }
    function visible(tr, q) {
      if (o.visible) return o.visible(tr, view, q);
      return !q || ths.some(function (t) { return val(tr, t.dataset.sort).toLowerCase().indexOf(q) >= 0; });
    }
    function apply() {
      var body = tbl.tBodies[0] || tbl, rs = rows(), k = view.sort, sgn = view.dir === 'ascending' ? 1 : -1;
      if (!ths.some(function (t) { return t.dataset.sort === k; })) k = view.sort = DEF;
      rs.slice().sort(function (a, b) {
        var c = cmp(k, val(a, k), val(b, k));
        return c ? c * sgn : cmp(DEF, val(a, DEF), val(b, DEF)) || cmp('id', val(a, 'id'), val(b, 'id'));
      }).forEach(function (tr) { body.appendChild(tr); });
      var q = view.filter.trim().toLowerCase(), n = 0;
      rs.forEach(function (tr) { var hit = visible(tr, q); tr.hidden = !hit; if (hit) n++; });
      ths.forEach(function (t) { t.setAttribute('aria-sort', t.dataset.sort === k ? view.dir : 'none'); });
      if (sel) sel.value = k + ':' + view.dir;
      if (inp && inp.value !== view.filter) inp.value = view.filter;
      if (count) count.textContent = rs.length ? (q ? n + ' of ' + rs.length : rs.length + ' in all') : '';
      if (o.onApply) o.onApply(rs, n, q, view);
      try { localStorage.setItem(KEY, JSON.stringify(view)); } catch (e) { /* private mode */ }
      if (active()) {
        var h = new URLSearchParams({ sort: view.sort, dir: view.dir }); if (view.filter) h.set('q', view.filter);
        var plain = view.sort === DEF && view.dir === DIR && !view.filter;
        Object.keys(P).forEach(function (kk) { if (view[kk] !== P[kk].def) { h.set(kk, view[kk]); plain = false; } });
        history.replaceState(null, '', location.pathname + location.search + (plain ? (tab ? '#' + tab : '') : '#' + (tab ? tab + '&' : '') + h.toString()));
      }
    }
    ths.forEach(function (t) {
      t.querySelector('button.sortbtn').addEventListener('click', function () {
        if (view.sort === t.dataset.sort) view.dir = view.dir === 'ascending' ? 'descending' : 'ascending'; else { view.sort = t.dataset.sort; view.dir = 'ascending'; }
        apply();
      });
    });
    window.addEventListener('hashchange', function () { if (fromHash() || active()) apply(); });  // back on this tab: its sort shows in the URL again
    if (inp) inp.addEventListener('input', function () { view.filter = inp.value; apply(); });
    sel.addEventListener('change', function () { var v = this.value.split(':'); view.sort = v[0]; view.dir = v[1] === 'descending' ? 'descending' : 'ascending'; apply(); });
    apply();
    return { apply: apply, view: view };
  }
  // a filter that looks at the row's text, not at its buttons, menus, selects or install commands (else "delete" matches every row)
  function rowText(tr, view, q) {
    if (!q) return true;
    var c = tr.cloneNode(true);
    Array.prototype.forEach.call(c.querySelectorAll('button, select, details.menu, details.upgrade, pre, .acts-cell, .row-acts'), function (e) { e.remove(); });
    return c.textContent.toLowerCase().indexOf(q) >= 0;
  }
  window.TTYSort = { attach: attachSort, rowText: rowText };
  // issue #199: the server-rendered tables sort and filter in the browser
  (function () {
    var pg = document.body.dataset.page;
    if (pg === 'displays' && document.getElementById('displays')) {
      window.TTYSort.attach({ table: document.getElementById('displays'), key: 'displays', sort: 'name', tab: 'displays', filter: true, num: { health: 1 }, visible: rowText });
    } else if (pg === 'history') {
      // newest first, as the server sends them; the audit log keeps its own view (its link: history#audit&sort=who)
      window.TTYSort.attach({ table: document.getElementById('revisions'), key: 'revisions', sort: 'id', dir: 'descending', num: { id: 1, when: 1 }, filter: true, visible: rowText });
      window.TTYSort.attach({ table: document.getElementById('audit'), key: 'audit', sort: 'when', dir: 'descending', tab: 'audit', num: { when: 1, id: 1 }, filter: true, visible: rowText });
    }
  })();

  var page = document.body.dataset.page;
  if ((page === 'overview' || page === 'problems') && window.EventSource) {
    var es = new EventSource('api/v1/events');
    es.addEventListener('state', function (ev) { try { render(JSON.parse(ev.data)); } catch (e) { /* ignore a bad frame */ } });
  }
})();
