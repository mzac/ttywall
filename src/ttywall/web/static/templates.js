// "New from template" on Pages and in a display's settings (#144): pick a built-in template, say which source fills each role, and the
// server creates normal, editable pages and a dashboard (POST /api/v1/templates/{id}/instantiate). Text through textContent only.
(function () {
  'use strict';
  if (!window.TTYModal) return;
  var meta = document.querySelector('meta[name="csrf-token"]');
  var csrf = meta ? meta.content : '';

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = String(text); return e; }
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

  function dialog(templates, readonly, done) {
    var body = el('div', 'tpl-form'), err = el('p', 'error'), foot = el('div', 'actions');
    err.setAttribute('role', 'alert');
    var tsel = el('select'); tsel.id = 'tpl-pick'; tsel.setAttribute('aria-label', 'template');
    templates.forEach(function (t, i) { var o = el('option', null, t.title); o.value = String(i); tsel.appendChild(o); });
    var desc = el('p', 'dim'), name = el('input'), roles = el('div', 'tpl-roles'), result = el('p', 'note');
    name.id = 'tpl-name'; name.type = 'text'; name.maxLength = 64; name.setAttribute('aria-label', 'name of the pages and dashboard');
    result.setAttribute('role', 'status');
    var tl = el('label', null, 'Template '); tl.appendChild(tsel);
    var nl = el('label', null, 'Name '); nl.appendChild(name);
    nl.appendChild(el('span', 'field-help', 'The pages are called <name>-<page>, the dashboard <name>.'));
    body.appendChild(tl); body.appendChild(desc); body.appendChild(nl); body.appendChild(roles); body.appendChild(err); body.appendChild(result);
    var go = el('button', 'primary', 'Create pages'); go.type = 'button'; go.id = 'tpl-go';
    var cancel = el('button', null, 'Cancel'); cancel.type = 'button'; cancel.id = 'tpl-cancel';
    foot.appendChild(go); foot.appendChild(cancel);

    function cur() { return templates[Number(tsel.value)]; }
    function fill() {
      var t = cur();
      desc.textContent = t.description; name.value = t.prefix; err.textContent = '';
      roles.textContent = '';
      t.roles.forEach(function (r) {
        var l = el('label', null, r.label + ' '), s = el('select');
        s.dataset.role = r.role; s.setAttribute('aria-label', r.label);
        var missing = r.kind === 'entity' ? 'no such sensor seen yet' : 'no such source yet';
        var none = el('option', null, (r.candidates.length ? 'none' : missing) + ': leave these boxes out'); none.value = '';
        s.appendChild(none);
        r.candidates.forEach(function (c) { var o = el('option', null, (c.label || c.id) + (c.enabled ? '' : ' (disabled)')); o.value = c.id; s.appendChild(o); });
        if (r.candidates.length && r.kind !== 'entity') s.value = r.candidates[0].id;   // which sensor is indoors is not guessed
        l.appendChild(s);
        if (r.help) l.appendChild(el('span', 'field-help', r.help));
        roles.appendChild(l);
      });
    }
    tsel.addEventListener('change', fill);
    fill();
    if (readonly) { go.disabled = true; go.title = 'read-only: TTYWALL_CONFIG_READONLY'; result.textContent = 'The configuration is read-only (TTYWALL_CONFIG_READONLY): no pages can be created here.'; }
    var m = TTYModal.open({ title: 'New pages from a template', body: body, footer: foot, wide: false });
    cancel.addEventListener('click', function () { TTYModal.close(m, true); });
    go.addEventListener('click', function () {
      var chosen = {};
      roles.querySelectorAll('select').forEach(function (s) { if (s.value) chosen[s.dataset.role] = s.value; });
      err.textContent = ''; go.disabled = true;
      api('POST', 'templates/' + encodeURIComponent(cur().id) + '/instantiate', { roles: chosen, name: name.value.trim() }).then(function (d) {
        TTYModal.close(m, true);
        done(d);
        return d;
      }).catch(function (e) { err.textContent = e.message; go.disabled = false; });
    });
  }

  // done(answer) is called after the pages and the dashboard were created
  function open(done) {
    api('GET', 'templates').then(function (d) { dialog(d.templates || [], !!d.readonly, done); }).catch(function (e) { window.alert(e.message); });
  }
  window.TTYTemplates = { open: open };

  var btn = document.getElementById('page-newtpl');
  if (btn) btn.addEventListener('click', function () { open(function () { location.hash = '#pages'; location.reload(); }); });
})();
