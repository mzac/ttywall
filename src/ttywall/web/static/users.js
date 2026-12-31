// Users page: users, sessions, API tokens, SSH viewer keys. No framework; text goes through textContent only.
(function () {
  'use strict';
  if (!document.getElementById('users-table')) return;  // the Users tab of Settings
  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';
  function $(id) { return document.getElementById(id); }
  function ts(v) { return v == null ? '-' : new Date(v * 1000).toISOString().slice(0, 16).replace('T', ' ') + ' UTC'; }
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
  function el(tag, text, cls) { var e = document.createElement(tag); if (text != null) e.textContent = String(text); if (cls) e.className = cls; return e; }
  function td(tr, text) { var c = el('td', text); tr.appendChild(c); return c; }
  function btn(label, fn, cls) { var b = el('button', label, cls); b.type = 'button'; b.addEventListener('click', fn); return b; }
  function rows(id, list, build, cols, none, add, label) {
    var tb = document.querySelector('#' + id + ' tbody');
    tb.textContent = '';
    if (!list.length) window.TTYForms.empty(tb, cols, none, add, label);
    list.forEach(function (x) { tb.appendChild(build(x)); });
  }
  function fail(e) { return window.TTYModal.confirm({ title: 'Error', message: e.message, confirmText: 'OK', cancelText: 'Close' }); }
  function field(label, input) { var l = el('label', label + ' '); l.appendChild(input); return l; }
  function input(type, v) { var i = el('input'); i.type = type; if (v != null) i.value = v; return i; }
  function select(opts, v) { var s = el('select'); opts.forEach(function (o) { var op = el('option', o); if (o === v) op.selected = true; s.appendChild(op); }); return s; }
  // a small dialog: fields in a form, a primary action; the callback returns a promise and the dialog closes on success
  function form(title, fields, action, okText, then) {
    var f = el('form'), err = el('p', '', 'error'), foot = el('p', null, 'modal-actions');
    err.setAttribute('role', 'alert');
    fields.forEach(function (x) { f.appendChild(x); });
    f.appendChild(err);
    var ok = el('button', okText, 'primary'); ok.type = 'submit';
    var cancel = btn('Cancel', function () { window.TTYModal.close(m, true); });
    foot.appendChild(cancel); foot.appendChild(document.createTextNode(' ')); foot.appendChild(ok); f.appendChild(foot);
    var m = window.TTYModal.open({ title: title, body: f });
    f.addEventListener('submit', function (ev) {
      ev.preventDefault();
      action().then(function (d) { window.TTYModal.close(m, true); if (then) then(d); load(); }, function (e) { err.textContent = e.message; });
    });
    return m;
  }

  var me = null, usersSort = null, tableSorts = {};
  // #361: the small tables sort by header and filter; call after each rebuild. tab: the table's view goes into the URL
  // on that tab; none (sessions share the Users tab with the users table): the view is kept in localStorage only
  function sortTable(id, key, num, tab) {
    if (!window.TTYSort) return;
    if (tableSorts[key]) tableSorts[key].apply();
    else tableSorts[key] = window.TTYSort.attach({ table: $(id), key: key, tab: tab || '', hash: !!tab, filter: true, num: num, visible: window.TTYSort.rowText });
  }
  function load() {
    api('GET', 'auth/me').then(function (d) { me = d.user && d.user.name; }, function () {}).then(function () {
      return Promise.all([api('GET', 'users'), api('GET', 'sessions'), api('GET', 'tokens'), api('GET', 'viewer-keys')]);
    }).then(function (r) {
      var sessions = r[1].sessions;
      rows('users-table', r[0].users, function (u) {
        var tr = el('tr'), self = u.name === me;
        tr.dataset.id = u.name; tr.dataset.role = u.role; tr.dataset.status = (u.disabled ? 'disabled' : 'active') + (u.must_change ? ', must change password' : ''); tr.dataset.login = u.last_login == null ? 0 : u.last_login;
        td(tr, u.name + (self ? ' (you)' : ''));
        td(tr, u.role);
        td(tr, (u.disabled ? 'disabled' : 'active') + (u.must_change ? ', must change password' : ''));
        td(tr, ts(u.last_login));
        var a = td(tr, ''), n = sessions.filter(function (s) { return s.user_id === u.id; }).length;
        a.appendChild(btn('Edit', function () { editUser(u, self); }));
        a.appendChild(document.createTextNode(' '));
        a.appendChild(btn('Reset password', function () { resetPw(u); }));
        if (n) { a.appendChild(document.createTextNode(' ')); a.appendChild(btn('End sessions (' + n + ')', function () { api('DELETE', 'users/' + u.id + '/sessions').then(load, fail); })); }
        if (!self) { a.appendChild(document.createTextNode(' ')); a.appendChild(btn('Delete', function () { delUser(u); }, 'danger')); }
        return tr;
      }, 5, 'no users yet', '#user-add', 'Add a local user');
      if (window.TTYSort) {
        if (usersSort) usersSort.apply();
        else usersSort = window.TTYSort.attach({ table: $('users-table'), key: 'users', tab: 'users', filter: true, num: { login: 1 },
          visible: window.TTYSort.rowText });
      }
      rows('sessions-table', sessions, function (s) {
        var tr = el('tr'); tr.dataset.id = s.user; tr.dataset.address = s.address || ''; tr.dataset.started = s.created == null ? 0 : s.created; tr.dataset.sid = s.id;
        td(tr, s.user); td(tr, s.address || '-'); td(tr, ts(s.created));
        var a = td(tr, s.current ? 'this session' : '');
        if (!s.current) a.appendChild(btn('Revoke', function () { api('DELETE', 'sessions/' + s.id).then(load, fail); }));
        return tr;
      }, 4, 'no active sessions');
      sortTable('sessions-table', 'sessions', { started: 1 });
      rows('tokens-table', r[2].tokens, function (t) {
        var tr = el('tr'); tr.dataset.id = t.name; tr.dataset.prefix = t.prefix; tr.dataset.scope = t.scope; tr.dataset.created = t.created == null ? 0 : t.created;
        tr.dataset.used = t.last_used == null ? 0 : t.last_used; tr.dataset.expires = t.expires == null ? 1e15 : t.expires; tr.dataset.tid = t.id;
        td(tr, t.name); td(tr, t.prefix + '...'); td(tr, t.scope); td(tr, ts(t.created)); td(tr, ts(t.last_used));
        td(tr, t.expires == null ? 'never' : ts(t.expires) + (t.expired ? ' (expired)' : ''));
        td(tr, '').appendChild(btn('Revoke', function () {
          window.TTYModal.confirm({ title: 'Revoke token', message: 'Revoke "' + t.name + '"? Anything using it stops working.', confirmText: 'Revoke', danger: true })
            .then(function (y) { if (y) api('DELETE', 'tokens/' + t.id).then(load, fail); });
        }, 'danger'));
        return tr;
      }, 7, 'no API tokens yet: scripts and other systems sign in with one', '#token-add', 'Create a token');
      sortTable('tokens-table', 'tokens', { created: 1, used: 1, expires: 1 }, 'tokens');
      $('vk-note').dataset.enabled = r[3].ssh_enabled ? '1' : '0';
      rows('vk-table', r[3].viewer_keys, function (k) {
        var tr = el('tr'); tr.dataset.id = k.name; tr.dataset.type = k.type; tr.dataset.fp = k.fingerprint || ''; tr.dataset.added = k.created == null ? 0 : k.created; tr.dataset.keyboard = k.keyboard;
        td(tr, k.name); td(tr, k.type); td(tr, k.fingerprint || 'unusable key').className = 'vk-fp'; td(tr, ts(k.created));
        var km = select(['off', 'navigate', 'operate'], k.keyboard); km.setAttribute('aria-label', 'Keyboard mode of ' + k.name);
        km.title = 'off = view only, navigate = change page, operate = also acknowledge';
        km.addEventListener('change', function () { api('PATCH', 'viewer-keys/' + k.id, { keyboard: km.value }).then(load, fail); });
        var kc = td(tr, ''); kc.className = 'vk-mode'; kc.appendChild(km);
        td(tr, '').appendChild(btn('Remove', function () { api('DELETE', 'viewer-keys/' + k.id).then(load, fail); }, 'danger'));
        return tr;
      }, 6, 'no viewer keys yet: a key lets somebody watch the wall over SSH', '#vk-add', 'Add a viewer key');
      sortTable('vk-table', 'viewerkeys', { added: 1 }, 'viewer-keys');
    }, fail);
  }

  function editUser(u, self) {
    var role = select(['viewer', 'admin'], u.role), dis = input('checkbox'); dis.checked = u.disabled;
    role.disabled = dis.disabled = self;
    form('Edit ' + u.name, [field('Role', role), field('Disabled', dis)], function () {
      return api('PATCH', 'users/' + u.id, { role: role.value, disabled: dis.checked });
    }, 'Save');
  }
  function resetPw(u) {
    var pw = input('password'); pw.autocomplete = 'new-password'; pw.minLength = 10;
    form('Reset password of ' + u.name, [field('New password (at least 10 characters)', pw),
      el('p', 'The user must choose another password at the next sign-in; its sessions end.', 'muted')], function () {
      return api('PUT', 'users/' + u.id + '/password', { password: pw.value });
    }, 'Reset');
  }
  function delUser(u) {
    window.TTYModal.confirm({ title: 'Delete user', message: 'Delete "' + u.name + '", its sessions and tokens?', confirmText: 'Delete', danger: true })
      .then(function (y) { if (y) api('DELETE', 'users/' + u.id).then(load, fail); });
  }

  $('token-add').addEventListener('click', function () {
    var name = input('text'), scope = select(['read', 'control', 'admin'], 'read'), days = input('number');
    name.maxLength = 64; days.min = 1; days.max = 3650; days.placeholder = 'never';
    form('Create an API token', [field('Name', name), field('Scope', scope), field('Expires after (days, empty = never)', days)], function () {
      var b = { name: name.value, scope: scope.value };
      if (days.value) b.expires_days = Number(days.value);
      return api('POST', 'tokens', b);
    }, 'Create', function (d) {
      var box = el('div'), code = el('pre', d.token, 'doc'); code.id = 'token-value';
      box.appendChild(el('p', 'Copy the token now. It is not shown again.'));
      box.appendChild(code);
      var m2, foot = el('p', null, 'modal-actions');
      foot.appendChild(btn('Done', function () { window.TTYModal.close(m2, true); }, 'primary'));
      m2 = window.TTYModal.open({ title: 'Token created', body: box, footer: foot });
    });
  });
  $('vk-add').addEventListener('click', function () {
    var name = input('text'), key = el('textarea'), mode = select(['off', 'navigate', 'operate'], 'off'); name.maxLength = 40; key.rows = 4; key.placeholder = 'ssh-ed25519 AAAA... comment';
    form('Add a viewer key', [field('Name', name), field('Public key', key), field('Keyboard (off = view only)', mode)], function () {
      return api('POST', 'viewer-keys', { name: name.value, public_key: key.value, keyboard: mode.value });
    }, 'Add');
  });
  load();
})();
